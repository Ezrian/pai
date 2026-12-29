import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler
import platform
import signal
import sys
import time

from paradox import VERSION
from paradox.config import config as cfg
from paradox.exceptions import PAICriticalException
from paradox.interfaces.interface_manager import InterfaceManager
from paradox.lib.encodings import register_encodings
from paradox.lib.utils import describe_connection, format_duration
from paradox.paradox import Paradox

logger = logging.getLogger("PAI")

# Seconds after successive connection failures. Repeat the last delay.
RECONNECT_DELAYS = (5, 5, 8, 16, 30)


def get_format(level):
    if level <= logging.DEBUG:
        return (
            "%(asctime)s - %(levelname)-8s - %(threadName)-10s - %(name)s - %(message)s"
        )
    else:
        return "%(asctime)s - %(levelname)-8s - %(name)s - %(message)s"


def configure_logger(logger):
    logger_level = cfg.LOGGING_LEVEL_CONSOLE

    if cfg.LOGGING_FILE:
        logfile_handler = RotatingFileHandler(
            cfg.LOGGING_FILE,
            mode="a",
            maxBytes=cfg.LOGGING_FILE_MAX_SIZE * 1024 * 1024,
            backupCount=cfg.LOGGING_FILE_MAX_FILES,
            encoding=None,
            delay=0,
        )

        logfile_handler.setLevel(cfg.LOGGING_LEVEL_FILE)
        logfile_handler.setFormatter(logging.Formatter(get_format(logger_level)))
        logger.addHandler(logfile_handler)
        logger_level = min(logger_level, cfg.LOGGING_LEVEL_FILE)

    logconsole_handler = logging.StreamHandler()
    logconsole_handler.setLevel(cfg.LOGGING_LEVEL_CONSOLE)
    logconsole_handler.setFormatter(logging.Formatter(get_format(logger_level)))
    logger.addHandler(logconsole_handler)

    logger.setLevel(logger_level)


async def _wait_for_reconnect(stop_requested: asyncio.Event, delay: int):
    try:
        await asyncio.wait_for(stop_requested.wait(), timeout=delay)
    except asyncio.TimeoutError:
        pass


async def _run(alarm: Paradox):
    interface_manager = InterfaceManager(alarm, config=cfg)
    interface_manager.start()

    logger.info("=" * 56)
    logger.info(" PAI %s", VERSION)
    logger.info(" Python %s on %s", platform.python_version(), platform.platform())
    logger.info(" Connection: %s", describe_connection())
    logger.info(
        " Interfaces: %s",
        ", ".join(
            getattr(i, "name", type(i).__name__) for i in interface_manager.interfaces
        )
        or "none",
    )
    logger.info("=" * 56)

    stop_requested = asyncio.Event()
    shutdown_task = None

    async def exit_handler(signame=None):
        nonlocal alarm, interface_manager

        if signame is not None:
            logger.info(f"Captured signal {signame}. Exiting")

        if alarm:
            await alarm.disconnect()
            alarm = None

        if interface_manager:
            interface_manager.stop()
            interface_manager = None

        logger.info("Good bye!")

    def request_exit(signame):
        nonlocal shutdown_task
        if shutdown_task is None:
            stop_requested.set()
            shutdown_task = asyncio.create_task(exit_handler(signame))
        return shutdown_task

    loop = asyncio.get_running_loop()
    for signame in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signame)
        loop.add_signal_handler(
            sig, lambda s=signame: request_exit(s)
        )

    retry = 0
    connected_since = None
    disconnected_at = None

    def mark_connected():
        nonlocal connected_since, disconnected_at
        if disconnected_at is not None:
            logger.warning(
                "Connection recovered after %s down",
                format_duration(time.monotonic() - disconnected_at),
            )
        connected_since = time.monotonic()
        disconnected_at = None

    def mark_disconnected():
        nonlocal connected_since, disconnected_at
        if connected_since is None:
            # Never reached a healthy session, so there is no uptime to report
            # and nothing to "recover" from on the next successful attempt.
            return
        log_end = logger.info if stop_requested.is_set() else logger.warning
        log_end(
            "Panel connection ended after %s up",
            format_duration(time.monotonic() - connected_since),
        )
        connected_since = None
        disconnected_at = time.monotonic()

    while alarm is not None and not stop_requested.is_set():
        logger.info("Starting...")

        try:
            if await alarm.full_connect() and not stop_requested.is_set():
                retry = 0
                mark_connected()
                await alarm.loop()
            elif not stop_requested.is_set():
                logger.error("Unable to connect to alarm via %s", describe_connection())
        except ConnectionError as e:  # Connection to IP Module or MQTT lost
            if stop_requested.is_set():
                # An in-flight poll may notice the port closed by exit_handler.
                break
            logger.error(
                "Connection to panel lost via %s: %s. Restarting",
                describe_connection(),
                e,
            )
        except PAICriticalException:
            logger.exception("PAI Critical exception. Stopping PAI")
            break
        except (KeyboardInterrupt, SystemExit):
            stop_requested.set()
            break  # break exits the retry loop
        except Exception:
            logger.exception("Restarting")
        finally:
            mark_disconnected()

        if not stop_requested.is_set():
            await _wait_for_reconnect(stop_requested, RECONNECT_DELAYS[retry])
            retry = min(retry + 1, len(RECONNECT_DELAYS) - 1)

    if shutdown_task is not None:
        await shutdown_task
    elif alarm:
        await exit_handler()


def main(args):
    time.tzset()
    if "config" in args and args.config is not None:
        config_file = os.path.abspath(args.config)
        cfg.load(config_file)
    else:
        cfg.load()

    configure_logger(logger)

    logger.info(f"Starting Paradox Alarm Interface {VERSION}")
    if os.environ.get("PAI_ENHANCED_VERSION"):
        logger.info("PAI Enhanced %s", os.environ["PAI_ENHANCED_VERSION"])
    logger.info(f"Config loaded from {cfg.CONFIG_FILE_LOCATION}")

    logger.info(f"Console Log level set to {cfg.LOGGING_LEVEL_CONSOLE}")

    # Registering additional encodings
    register_encodings()

    # Start interacting with the alarm
    asyncio.run(_run(Paradox()))

    sys.exit(0)
