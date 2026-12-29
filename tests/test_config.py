import pytest
from unittest.mock import patch, mock_open

from paradox.config import config as cfg, get_limits_for_type

def test_get_limits_for_type_for_auto(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={
            "partition": 'auto',
        }
    )


    assert get_limits_for_type('partition') == None
    assert get_limits_for_type('partition', []) == []


def test_get_limits_for_type_for_specified_string_range(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={
            "partition": '1-4',
        }
    )


    assert get_limits_for_type('partition') == [1,2,3,4]
    assert get_limits_for_type('partition', []) == [1,2,3,4]


def test_get_limits_for_type_for_specified_string_list(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={
            "partition": '1,4',
        }
    )


    assert get_limits_for_type('partition') == [1,4]
    assert get_limits_for_type('partition', []) == [1,4]


def test_get_limits_for_type_for_specified_py_range(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={
            "partition": range(1,5),
        }
    )


    assert get_limits_for_type('partition') == [1,2,3,4]
    assert get_limits_for_type('partition', []) == [1,2,3,4]


def test_get_limits_for_type_for_specified_py_list(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={
            "partition": [1,2],
        }
    )


    assert get_limits_for_type('partition') == [1,2]
    assert get_limits_for_type('partition', []) == [1,2]


def test_get_limits_for_type_for_specified_py_None(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={}
    )


    assert get_limits_for_type('partition') == None
    assert get_limits_for_type('partition', []) == []


def test_get_limits_for_type_for_specified_empty_string(mocker):
    mocker.patch.multiple(
        cfg,
        LIMITS={
            'partition': ''
        }
    )


    assert get_limits_for_type('partition') == []
    assert get_limits_for_type('partition', [1,2]) == []


# ---------------------------------------------------------------------------
# PRT3 config validation
# ---------------------------------------------------------------------------

def _make_config(monkeypatch, entries: dict):
    """Return a fresh Config instance loaded with the given entries dict."""
    from paradox.config import Config
    c = Config()
    monkeypatch.setattr(c, "_find_config", lambda loc=None: None)
    monkeypatch.setattr(c, "_read_config", lambda: entries)
    c.load()
    return c


@pytest.mark.parametrize("level,expected", [
    ("DEBUG", 10), ("INFO", 20), ("WARNING", 30), ("ERROR", 40), (30, 30),
])
def test_console_log_level(monkeypatch, level, expected):
    monkeypatch.delenv("PAI_LOGGING_LEVEL_CONSOLE", raising=False)
    assert _make_config(monkeypatch, {"LOGGING_LEVEL_CONSOLE": level}).LOGGING_LEVEL_CONSOLE == expected


def test_console_log_level_invalid(monkeypatch):
    monkeypatch.delenv("PAI_LOGGING_LEVEL_CONSOLE", raising=False)
    with pytest.raises(ValueError, match="LOGGING_LEVEL_CONSOLE"):
        _make_config(monkeypatch, {"LOGGING_LEVEL_CONSOLE": "UNKNOWN"})


def test_mg6250_username_from_config(monkeypatch):
    monkeypatch.delenv("PAI_MG6250_USERNAME", raising=False)
    c = _make_config(monkeypatch, {"MG6250_USERNAME": "installer"})
    assert c.MG6250_USERNAME == "installer"


def test_mg6250_username_from_environment(monkeypatch):
    monkeypatch.setenv("PAI_MG6250_USERNAME", "installer")
    c = _make_config(monkeypatch, {})
    assert c.MG6250_USERNAME == "installer"


@pytest.mark.parametrize("seconds", [0, 45, 120, 999])
def test_prt3_exit_delay_seconds(monkeypatch, seconds):
    monkeypatch.delenv("PAI_PRT3_EXIT_DELAY", raising=False)
    assert _make_config(monkeypatch, {}).PRT3_EXIT_DELAY == 120
    assert _make_config(monkeypatch, {"PRT3_EXIT_DELAY": seconds}).PRT3_EXIT_DELAY == seconds


@pytest.mark.parametrize("seconds", [-1, 1000, 1.5, "120", True])
def test_prt3_exit_delay_invalid(monkeypatch, seconds):
    monkeypatch.delenv("PAI_PRT3_EXIT_DELAY", raising=False)
    with pytest.raises(Exception, match="PRT3_EXIT_DELAY"):
        _make_config(monkeypatch, {"PRT3_EXIT_DELAY": seconds})


def test_prt3_prompt_for_code(monkeypatch):
    monkeypatch.delenv("PAI_PRT3_PROMPT_FOR_CODE", raising=False)
    assert _make_config(monkeypatch, {}).PRT3_PROMPT_FOR_CODE is False
    options = {"CONNECTION_TYPE": "PRT3", "PRT3_PROMPT_FOR_CODE": True}
    assert _make_config(monkeypatch, options).PRT3_PROMPT_FOR_CODE is True
    with pytest.raises(Exception, match="PRT3_PROMPT_FOR_CODE"):
        _make_config(monkeypatch, dict(options, PRT3_PROMPT_FOR_CODE="false"))
    with pytest.raises(ValueError, match="MQTT_CHALLENGE_SECRET"):
        _make_config(monkeypatch, dict(options, MQTT_CHALLENGE_SECRET="test"))


def test_prt3_invalid_code_is_private(monkeypatch, capsys):
    with pytest.raises(ValueError, match="PRT3_USER_CODE") as error:
        _make_config(monkeypatch, {"PRT3_USER_CODE": "03872x"})
    assert "03872x" not in str(error.value)
    assert "03872x" not in capsys.readouterr().err


@pytest.mark.parametrize("milliseconds", [1, 500, 1750, 30000])
def test_prt3_command_timeout(monkeypatch, milliseconds):
    monkeypatch.delenv("PAI_PRT3_COMMAND_TIMEOUT_MS", raising=False)
    assert _make_config(monkeypatch, {}).PRT3_COMMAND_TIMEOUT_MS == 2000
    cfg = _make_config(monkeypatch, {"PRT3_COMMAND_TIMEOUT_MS": milliseconds})
    assert cfg.PRT3_COMMAND_TIMEOUT_MS == milliseconds
    assert cfg.PRT3_EXIT_DELAY == 120


@pytest.mark.parametrize("milliseconds", [-1, 0, 30001, 1.5, "2000", True])
def test_prt3_command_timeout_invalid(monkeypatch, milliseconds):
    monkeypatch.delenv("PAI_PRT3_COMMAND_TIMEOUT_MS", raising=False)
    with pytest.raises(Exception, match="PRT3_COMMAND_TIMEOUT_MS"):
        _make_config(monkeypatch, {"PRT3_COMMAND_TIMEOUT_MS": milliseconds})


def test_prt3_user_code_empty_accepted(monkeypatch):
    """Empty PRT3_USER_CODE is valid (quick-arm mode)."""
    c = _make_config(monkeypatch, {"PRT3_USER_CODE": ""})
    assert c.PRT3_USER_CODE == ""


def test_prt3_user_code_digits_accepted(monkeypatch):
    """A 1–6 digit code is valid."""
    c = _make_config(monkeypatch, {"PRT3_USER_CODE": "123456"})
    assert c.PRT3_USER_CODE == "123456"


def test_prt3_user_code_invalid_alpha_rejected(monkeypatch):
    """Alphabetic PRT3_USER_CODE raises at load time."""
    from paradox.config import Config
    c = Config()
    monkeypatch.setattr(c, "_find_config", lambda loc=None: None)
    monkeypatch.setattr(c, "_read_config", lambda: {"PRT3_USER_CODE": "abc"})
    with pytest.raises(ValueError, match="PRT3_USER_CODE"):
        c.load()


def test_prt3_user_code_too_long_rejected(monkeypatch):
    """A 7-digit code raises at load time."""
    from paradox.config import Config
    c = Config()
    monkeypatch.setattr(c, "_find_config", lambda loc=None: None)
    monkeypatch.setattr(c, "_read_config", lambda: {"PRT3_USER_CODE": "1234567"})
    with pytest.raises(ValueError, match="PRT3_USER_CODE"):
        c.load()


@pytest.mark.parametrize("baud", [9600, 19200, 57600])
def test_prt3_serial_baud_valid_accepted(monkeypatch, baud):
    monkeypatch.delenv("PAI_PRT3_SERIAL_BAUD", raising=False)
    c = _make_config(monkeypatch, {"PRT3_SERIAL_BAUD": baud})
    assert c.PRT3_SERIAL_BAUD == baud


def test_prt3_serial_baud_default(monkeypatch):
    monkeypatch.delenv("PAI_PRT3_SERIAL_BAUD", raising=False)
    assert _make_config(monkeypatch, {}).PRT3_SERIAL_BAUD == 9600


def test_prt3_serial_baud_38400_rejected(monkeypatch):
    """38400 is not a valid PRT3 baud rate and must raise at load time."""
    from paradox.config import Config
    c = Config()
    monkeypatch.setattr(c, "_find_config", lambda loc=None: None)
    monkeypatch.setattr(c, "_read_config", lambda: {"PRT3_SERIAL_BAUD": 38400})
    with pytest.raises(Exception, match="PRT3_SERIAL_BAUD"):
        c.load()
