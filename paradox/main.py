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

    stopping = False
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
        nonlocal stopping, shutdown_task
        if shutdown_task is None:
            stopping = True
            shutdown_task = asyncio.create_task(exit_handler(signame))
        return shutdown_task

    loop = asyncio.get_running_loop()
    for signame in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signame)
        loop.add_signal_handler(
            sig, lambda s=signame: request_exit(s)
        )

    retry = 1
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
        log_end = logger.info if stopping else logger.warning
        log_end(
            "Panel connection ended after %s up",
            format_duration(time.monotonic() - connected_since),
        )
        connected_since = None
        disconnected_at = time.monotonic()

    while alarm is not None and not stopping:
        logger.info("Starting...")
        retry_time_wait = 2 ^ retry
        retry_time_wait = 30 if retry_time_wait > 30 else retry_time_wait

        try:
            if await alarm.full_connect() and not stopping:
                retry = 1
                mark_connected()
                await alarm.loop()
            elif not stopping:
                logger.error("Unable to connect to alarm via %s", describe_connection())
            mark_disconnected()

            if alarm and not stopping:
                await asyncio.sleep(retry_time_wait)
        except ConnectionError as e:  # Connection to IP Module or MQTT lost
            mark_disconnected()
            if stopping:
                # An in-flight poll may notice the port closed by exit_handler.
                break
            logger.error(
                "Connection to panel lost via %s: %s. Restarting",
                describe_connection(),
                e,
            )
            await asyncio.sleep(retry_time_wait)
        except OSError:  # Connection to IP Module or MQTT lost
            mark_disconnected()
            logger.exception("Restarting")
            await asyncio.sleep(retry_time_wait)
        except PAICriticalException:
            mark_disconnected()
            logger.exception("PAI Critical exception. Stopping PAI")
            break
        except (KeyboardInterrupt, SystemExit):
            stopping = True
            mark_disconnected()
            break  # break exits the retry loop
        except Exception:
            mark_disconnected()
            logger.exception("Restarting")
            await asyncio.sleep(retry_time_wait)

        retry += 1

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
