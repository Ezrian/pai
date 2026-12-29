import asyncio
import logging
import signal
from unittest.mock import MagicMock, patch

import pytest

from paradox import main as pai_main


class FakeAlarm:
    """Drives _run() through a scripted sequence of connect outcomes."""

    def __init__(self, script):
        self._script = list(script)
        self.attempts = 0

    async def full_connect(self):
        self.attempts += 1
        return self._script[self.attempts - 1] != "fail"

    async def loop(self):
        if self._script[self.attempts - 1] == "stop":
            raise KeyboardInterrupt

    async def disconnect(self):
        pass


async def run_scripted(script, caplog):
    alarm = FakeAlarm(script)
    interface_manager = MagicMock()
    interface_manager.interfaces = []

    clock = [1000.0]

    def monotonic():
        clock[0] += 100
        return clock[0]

    with patch.object(
        pai_main, "InterfaceManager", return_value=interface_manager
    ), patch.object(
        asyncio.get_running_loop(), "add_signal_handler"
    ), patch.object(pai_main, "_wait_for_reconnect"), patch.object(
        pai_main.time, "monotonic", monotonic
    ):
        with caplog.at_level(logging.DEBUG, logger="PAI"):
            await pai_main._run(alarm)

    return [r.message for r in caplog.records]


async def test_reconnect_delays_are_capped_and_reset_after_a_session():
    alarm = FakeAlarm(["fail"] * 6 + ["ok", "fail", "fail", "stop"])
    with patch.object(pai_main, "InterfaceManager"), patch.object(
        asyncio.get_running_loop(), "add_signal_handler"
    ), patch.object(pai_main, "_wait_for_reconnect") as wait:
        await pai_main._run(alarm)
    assert [call.args[1] for call in wait.await_args_list] == [5, 5, 8, 16, 30, 30, 5, 5, 8]


async def test_retry_after_timeout():
    alarm = FakeAlarm(["fail", "stop"])
    with patch.object(pai_main, "InterfaceManager"), patch.object(
        asyncio.get_running_loop(), "add_signal_handler"
    ), patch.object(pai_main, "RECONNECT_DELAYS", (0,)):
        await pai_main._run(alarm)
    assert alarm.attempts == 2


async def test_sigterm_interrupts_reconnect_wait():
    handlers = {}
    loop = asyncio.get_running_loop()

    class OfflineAlarm(FakeAlarm):
        async def full_connect(self):
            self.attempts += 1
            loop.call_soon(handlers[signal.SIGTERM])
            raise ConnectionError("Port unavailable")

    alarm = OfflineAlarm([])
    with patch.object(pai_main, "InterfaceManager") as manager, patch.object(
        loop, "add_signal_handler", side_effect=handlers.__setitem__
    ), patch.object(pai_main, "RECONNECT_DELAYS", (30,)):
        await asyncio.wait_for(pai_main._run(alarm), timeout=1)
    assert alarm.attempts == 1
    manager.return_value.stop.assert_called_once()


@pytest.mark.parametrize("failures", [1, 3])
async def test_cold_start_failures_do_not_log_a_recovery(failures, caplog):
    """A first-ever connect must never claim to have "recovered"."""
    messages = await run_scripted(["fail"] * failures + ["stop"], caplog)

    assert [m for m in messages if "Unable to connect to alarm" in m]
    assert not [m for m in messages if "Connection recovered" in m]


async def test_recovery_is_logged_after_a_real_session_drops(caplog):
    messages = await run_scripted(["ok", "fail", "stop"], caplog)

    assert [m for m in messages if "Panel connection ended after" in m]
    assert [m for m in messages if "Connection recovered after" in m]
    ends = [r.levelno for r in caplog.records if "Panel connection ended after" in r.message]
    assert ends == [logging.WARNING, logging.INFO]


async def test_first_successful_connect_logs_no_recovery(caplog):
    messages = await run_scripted(["stop"], caplog)

    assert not [m for m in messages if "Connection recovered" in m]


@pytest.mark.parametrize("poll_interrupted", [True, False])
async def test_sigterm_is_a_planned_stop(caplog, poll_interrupted):
    handlers = {}

    class TerminatingAlarm(FakeAlarm):
        async def loop(self):
            task = handlers[signal.SIGTERM]()
            assert handlers[signal.SIGTERM]() is task
            await asyncio.sleep(0)
            if poll_interrupted:
                raise ConnectionError("Not connected")

        async def disconnect(self):
            await asyncio.sleep(0)

    with patch.object(pai_main, "InterfaceManager") as manager, patch.object(
        asyncio.get_running_loop(), "add_signal_handler", side_effect=handlers.__setitem__
    ), caplog.at_level(logging.INFO, logger="PAI"):
        await pai_main._run(TerminatingAlarm(["ok"]))
    manager.return_value.stop.assert_called_once()
    assert "Captured signal SIGTERM" in caplog.text
    assert "Panel connection ended after" in caplog.text
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


async def test_banner_reports_version_and_connection(caplog):
    messages = await run_scripted(["stop"], caplog)

    assert any("PAI " in m for m in messages)
    assert any("Connection:" in m for m in messages)
