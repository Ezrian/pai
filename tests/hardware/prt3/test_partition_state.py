"""Replay keypad events and polls through storage and MQTT without a broker."""

import pytest

import paradox.paradox as core
from paradox.hardware.prt3.adapter import build_flat_status
from paradox.hardware.prt3.event import PRT3Event
from paradox.hardware.prt3.parser import parse_line
from paradox.interfaces.mqtt.basic import BasicMQTTInterface
from paradox.parsers.status import convert_raw_status


@pytest.fixture
def replay(monkeypatch, mocker):
    monkeypatch.setattr(core.cfg, "CONNECTION_TYPE", "PRT3")
    monkeypatch.setattr(core.cfg, "SYNC_TIME", False)
    monkeypatch.setattr(core.cfg, "MQTT_BASE_TOPIC", "test")
    mocker.patch.object(core.ps, "subscribe")
    mocker.patch.object(core.ps, "sendEvent")
    mqtt = BasicMQTTInterface.__new__(BasicMQTTInterface)
    mqtt.partitions = {}
    mqtt.publish = mocker.Mock()
    monkeypatch.setattr(core.ps, "sendChange", mqtt._handle_panel_change)
    alarm = core.Paradox()
    partitions = alarm.storage.get_container("partition")
    partitions[1] = {"id": 1, "key": "home", "label": "Home"}

    def feed(*lines, poll_started=None):
        for line in lines:
            msg = parse_line(line)
            assert msg is not None
            if line.startswith("RA"):
                status = build_flat_status([msg], [])
                if poll_started is not None:
                    status["partition__poll_started"] = {msg.area: poll_started}
                alarm._on_status_update(convert_raw_status(status))
            else:
                alarm.handle_prt3_event_message(msg)
        return [
            call.args[1] for call in mqtt.publish.call_args_list
            if call.args[0] == "test/states/partitions/home/current_state"
        ]

    return feed, partitions


def test_stay_mode_precedes_exit_then_repeated_polls(replay, monkeypatch):
    """EVOHD sends the mode just before the countdown, then RA already says S."""
    feed, partitions = replay
    now = 1000.0
    monkeypatch.setattr(core.time, "monotonic", lambda: now)
    feed("RA001DOOOOOO", "G064N002A001", "G065N000A015", "G065N001A001")
    for elapsed in range(10, 120, 10):
        now = 1000.0 + elapsed
        states = feed("RA001SOOOOOO")
        assert states == ["disarmed", "arming"]
        assert partitions[1]["target_state"] == "armed_home"
    now = 1120.0
    assert feed("G010N001A001", "RA001SOOOOOO") == ["disarmed", "arming", "armed_home"]


def test_cancel_stay_at_keypad_without_disarm_event(replay):
    feed, partitions = replay
    assert feed(
        "RA001DOOOOOO", "G064N002A001", "G065N001A001", "RA001SOOOOOO",
        "G005N001A000", "G065N000A015", "RA001DOOOOOO",
    ) == ["disarmed", "arming", "disarmed"]
    assert partitions[1]["exit_delay"] is False
    assert partitions[1]["arm_stay"] is False


def test_alarm_during_exit_and_memory_afterwards(replay):
    feed, _ = replay
    assert feed("RA001DOOOOOO", "G065N001A001", "RA001AOOOOAO", "RA001DMOOOOO") == [
        "disarmed", "arming", "triggered", "disarmed"
    ]


def test_alarm_without_arming(replay):
    feed, _ = replay
    assert feed("RA001DOOOOAO", "RA001DOOOOOS") == ["triggered", "disarmed"]


def test_alarm_flag_while_armed_away(replay):
    feed, _ = replay
    assert feed("RA001AOOOOOO", "RA001AOOOOAO", "RA001AOOOOOO") == [
        "armed_away", "triggered", "armed_away"
    ]


def test_keypad_away_without_user_event(replay, monkeypatch):
    feed, _ = replay
    now = 0
    monkeypatch.setattr(core.time, "monotonic", lambda: now)
    assert feed("RA001DOOOOOO", "G065N001A001", "G065N000A001", "RA001DOOOOOO") == [
        "disarmed", "arming"
    ]
    now = core.cfg.PRT3_EXIT_DELAY
    assert feed("G064N000A001", "RA001AOOOOOO") == ["disarmed", "arming", "armed_away"]


@pytest.mark.parametrize("mode,state", [
    ("A", "armed_away"), ("F", "armed_away"), ("S", "armed_home"), ("I", "armed_home")
])
def test_armed_poll_recovers_missing_events(replay, monkeypatch, mode, state):
    feed, _ = replay
    monkeypatch.setattr(core.cfg, "PRT3_EXIT_DELAY", 45)
    now = 0
    monkeypatch.setattr(core.time, "monotonic", lambda: now)
    reply = f"RA001{mode}OOOOOO"
    assert feed("G065N001A001", reply) == ["arming"]
    now = 44
    assert feed("G065N001A001", reply) == ["arming"]  # duplicate does not extend
    now = 46
    assert feed(reply, poll_started=44) == ["arming"]  # stale after a slow zone scan
    assert feed("G065N000A001") == ["arming"]  # time alone cannot arm
    assert feed(reply, poll_started=45) == ["arming", state]


def test_zero_allows_first_poll_after_exit(replay, monkeypatch):
    feed, _ = replay
    monkeypatch.setattr(core.cfg, "PRT3_EXIT_DELAY", 0)
    assert feed("G064N002A001", "G065N001A001", "RA001SOOOOOO") == ["arming", "armed_home"]


def test_ambiguous_disarmed_poll_and_missing_event(replay, monkeypatch):
    feed, partitions = replay
    now = 0
    monkeypatch.setattr(core.time, "monotonic", lambda: now)
    assert feed("RA001DOOOOOO", "G064N002A001", "G065N001A001", "RA001DOOOOOO") == [
        "disarmed", "arming"
    ]
    assert partitions[1]["target_state"] == "armed_home"
    now = core.cfg.PRT3_EXIT_DELAY
    assert feed("RA001DOOOOOO") == ["disarmed", "arming", "disarmed"]
    assert partitions[1]["arm_stay"] is False


def test_partitions_have_independent_exit_delays(replay, monkeypatch):
    feed, partitions = replay
    partitions[2] = {"id": 2, "key": "other", "label": "Other"}
    now = 0
    monkeypatch.setattr(core.time, "monotonic", lambda: now)
    feed("G065N001A001")
    now = 30
    feed("G065N001A002")
    now = core.cfg.PRT3_EXIT_DELAY
    feed("RA001SOOOOOO", "RA002AOOOOOO")
    assert partitions[1]["current_state"] == "armed_home"
    assert partitions[2]["current_state"] == "arming"
    now += 30
    feed("RA002AOOOOOO")
    assert partitions[2]["current_state"] == "armed_away"


def test_next_poll_uses_upcoming_deadline_only(monkeypatch):
    monkeypatch.setattr(core.ps, "subscribe", lambda *args: None)
    alarm = core.Paradox()
    monkeypatch.setattr(core.cfg, "KEEP_ALIVE_INTERVAL", 10)
    monkeypatch.setattr(core.time, "monotonic", lambda: 101)
    alarm._prt3_exit_until = {1: 108, 2: 105, 3: 100}
    assert alarm._next_poll_wait(100) == 4
    monkeypatch.setattr(core.time, "monotonic", lambda: 110)
    assert alarm._next_poll_wait(104) == 0
    assert alarm._next_poll_wait(109) == 9


@pytest.mark.parametrize("number,state,force", [
    (0, "armed_away", False), (1, "armed_away", True),
    (2, "armed_home", False), (3, "armed_home", False),
])
def test_status_event_selects_mode_without_poll(replay, number, state, force):
    feed, partitions = replay
    assert feed("G065N001A001", f"G064N{number:03d}A001", "G010N001A001") == [
        "arming", state
    ]
    assert partitions[1]["arm_force"] is force


@pytest.mark.parametrize("group", [13, 14, 15, 16, 17, 18, 20])
def test_disarm_forgets_previous_mode_before_next_keypad_arm(replay, group):
    feed, partitions = replay
    assert feed("RA001SOOOOOO", "G065N002A001", f"G{group:03d}N001A001") == [
        "armed_home", "pending", "disarmed"
    ]
    for flag in ("arm", "arm_stay", "arm_force", "arm_away", "entry_delay", "exit_delay"):
        assert partitions[1][flag] is False
    assert feed("G010N003A001")[-1] == "armed_away"


def test_entry_delay_survives_armed_poll_until_disarmed_poll(replay):
    feed, partitions = replay
    assert feed("RA001AOOOOOO", "G065N002A001", "G065N000A001", "RA001AOOOOOO") == [
        "armed_away", "pending"
    ]
    assert partitions[1]["target_state"] == "armed_away"
    assert feed("RA001DOOOOOO")[-1] == "disarmed"
    assert partitions[1]["entry_delay"] is False


def test_alarm_ends_entry_delay_and_cannot_be_masked(replay):
    feed, partitions = replay
    assert feed("RA001AOOOOOO", "G065N002A001", "RA001AOOOOAO") == [
        "armed_away", "pending", "triggered"
    ]
    assert partitions[1]["entry_delay"] is False
    assert feed("G065N002A001", "RA001DOOOOOO")[-2:] == ["triggered", "disarmed"]


def test_new_countdown_replaces_previous_delay(replay):
    feed, _ = replay
    assert feed("G065N001A001", "G065N002A001", "G065N001A001", "G064N002A001") == [
        "arming", "pending", "arming"
    ]
    assert feed("G010N001A001")[-1] == "armed_home"


def test_late_to_close_is_informational_even_during_exit(replay):
    feed, _ = replay
    warning = "G012N002A001"
    event = PRT3Event.from_prt3(parse_line(warning))
    assert event.subtype == "late_to_close"
    assert "arm" not in event.tags
    assert not event.change
    assert feed(warning) == []
    assert feed("RA001DOOOOOO", warning, "G065N001A001", warning, "G012N000A001") == [
        "disarmed", "arming", "armed_away"
    ]


def test_status_does_not_change_another_partition(replay):
    feed, partitions = replay
    partitions[2] = {"id": 2, "key": "other", "label": "Other"}
    feed("RA001DOOOOOO", "RA002SOOOOOO", "G064N000A001")
    assert partitions[1]["current_state"] == "disarmed"
    feed("RA001AOOOOOO")
    assert partitions[1]["current_state"] == "armed_away"
    assert partitions[2]["current_state"] == "armed_home"


def test_cancel_exit_from_keypad(replay):
    feed, _ = replay
    assert feed("RA001DOOOOOO", "G065N001A001", "G014N001A001") == [
        "disarmed", "arming", "disarmed"
    ]


def test_exit_event_cannot_mask_an_alarm(replay):
    feed, _ = replay
    assert feed("RA001DOOOOAO", "G065N001A001") == ["triggered"]


@pytest.mark.parametrize("group", [16, 17, 18])
def test_disarm_after_alarm(replay, group):
    feed, _ = replay
    assert feed("RA001SOOOOAO", f"G{group:03d}N001A001") == ["triggered", "disarmed"]


@pytest.mark.parametrize("area", ["000", "255"])
def test_status_for_single_partition(replay, area):
    feed, partitions = replay
    assert feed(f"G065N001A{area}", f"G064N000A{area}") == ["arming"]
    assert partitions[1]["target_state"] == "armed_away"
    assert feed("G010N001A001") == ["arming", "armed_away"]


@pytest.mark.parametrize("event", ["G064N000A255", "G065N001A255", "G065N002A255"])
def test_ambiguous_status_cannot_change_both_partitions(replay, event):
    feed, partitions = replay
    partitions[2] = {"id": 2, "key": "other", "label": "Other"}
    feed("RA001DOOOOOO", "RA002SOOOOOO", event)
    assert partitions[1]["current_state"] == "disarmed"
    assert partitions[2]["current_state"] == "armed_home"


@pytest.mark.parametrize("area", ["001", "000", "255"])
def test_entry_delay_for_single_partition(replay, area):
    feed, _ = replay
    assert feed("RA001AOOOOOO", f"G065N002A{area}") == ["armed_away", "pending"]


def test_other_status_bits_do_not_select_arm_mode(replay):
    feed, _ = replay
    assert feed("G065N001A001", "G064N004A001") == ["arming"]
