"""Replay keypad events and polls through storage and MQTT without a broker."""

import pytest

import paradox.paradox as core
from paradox.hardware.prt3.adapter import build_flat_status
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

    def feed(*lines):
        for line in lines:
            msg = parse_line(line)
            assert msg is not None
            if line.startswith("RA"):
                alarm._on_status_update(convert_raw_status(build_flat_status([msg], [])))
            else:
                alarm.handle_prt3_event_message(msg)
        return [
            call.args[1] for call in mqtt.publish.call_args_list
            if call.args[0] == "test/states/partitions/home/current_state"
        ]

    return feed, partitions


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


def test_keypad_away_without_user_event(replay):
    feed, _ = replay
    assert feed("RA001DOOOOOO", "G065N001A001", "G065N000A001", "RA001DOOOOOO") == [
        "disarmed", "arming"
    ]
    assert feed("G064N000A001", "RA001AOOOOOO") == ["disarmed", "arming", "armed_away"]


@pytest.mark.parametrize("mode,state", [
    ("A", "armed_away"), ("F", "armed_away"), ("S", "armed_home"), ("I", "armed_home")
])
def test_armed_poll_recovers_missing_events(replay, mode, state):
    feed, _ = replay
    assert feed("G065N001A001", f"RA001{mode}OOOOOO") == ["arming", state]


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


@pytest.mark.parametrize("group", [13, 14, 15, 16, 17, 18])
def test_disarm_forgets_previous_mode_before_next_keypad_arm(replay, group):
    feed, partitions = replay
    assert feed("RA001SOOOOOO", "G065N002A001", f"G{group:03d}N001A001") == [
        "armed_home", "disarmed"
    ]
    for flag in ("arm", "arm_stay", "arm_force", "arm_away", "entry_delay", "exit_delay"):
        assert partitions[1][flag] is False
    assert feed("G010N003A001")[-1] == "armed_away"


def test_status_does_not_change_another_partition(replay):
    feed, partitions = replay
    partitions[2] = {"id": 2, "key": "other", "label": "Other"}
    feed("RA001DOOOOOO", "RA002SOOOOOO", "G064N000A001")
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
    feed, _ = replay
    assert feed("G065N001A001", f"G064N000A{area}") == ["arming", "armed_away"]


def test_ambiguous_status_cannot_arm_both_partitions(replay):
    feed, partitions = replay
    partitions[2] = {"id": 2, "key": "other", "label": "Other"}
    feed("RA001DOOOOOO", "RA002SOOOOOO", "G064N000A255")
    assert partitions[1]["current_state"] == "disarmed"
    assert partitions[2]["current_state"] == "armed_home"


def test_other_status_bits_do_not_select_arm_mode(replay):
    feed, _ = replay
    assert feed("G065N001A001", "G064N004A001") == ["arming"]
