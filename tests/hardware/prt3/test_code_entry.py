"""Exercise PRT3 keypad discovery and MQTT commands with a simulated serial link."""

import asyncio
import json
import logging
from unittest.mock import AsyncMock, Mock, call

from paho.mqtt.client import MQTTMessage
import pytest

from paradox.config import config as cfg
from paradox.data.model import DetectedPanel
from paradox.hardware.prt3.adapter import labels_dict_from_replies
from paradox.hardware.prt3.panel import PRT3Panel
from paradox.hardware.prt3.parser import parse_line
from paradox.interfaces.mqtt.basic import BasicMQTTInterface
from paradox.interfaces.mqtt.entities.device import Device
from paradox.interfaces.mqtt.entities.factory import MQTTAutodiscoveryEntityFactory
from paradox.interfaces.mqtt.homeassistant import HomeAssistantMQTTInterface
from paradox.lib import ps
from paradox.paradox import Paradox


@pytest.fixture
def bridge(monkeypatch, mocker, caplog):
    monkeypatch.setattr(cfg, "CONNECTION_TYPE", "PRT3")
    monkeypatch.setattr(cfg, "PRT3_PROMPT_FOR_CODE", True)
    monkeypatch.setattr(cfg, "PRT3_USER_CODE", "975312")
    monkeypatch.setattr(cfg, "MQTT_BASE_TOPIC", "test")
    monkeypatch.setattr(cfg, "MQTT_PUBLISH_COMMAND_STATUS", True)
    caplog.set_level(logging.DEBUG, logger="PAI")
    for name in ("subscribe", "sendChange", "sendEvent", "sendMessage"):
        mocker.patch("paradox.paradox.ps." + name)
    alarm = Paradox()
    alarm.panel = PRT3Panel(alarm)
    alarm._connection = Mock()
    alarm.storage.get_container("partition")[1] = {
        "id": 1, "key": "home", "label": "Home", "arm": True,
    }
    mqtt = BasicMQTTInterface.__new__(BasicMQTTInterface)
    mqtt.alarm = alarm
    mqtt.publish = Mock()
    return mqtt


async def send(mqtt, payload, target="home", retain=False):
    message = MQTTMessage(topic=f"test/control/partitions/{target}".encode())
    message.payload = payload.encode()
    message.retain = retain
    mqtt._mqtt_handle_partition_control(None, None, message)
    await asyncio.sleep(0)  # Dispatch the decorator's scheduled coroutine.


def discovery():
    ha = HomeAssistantMQTTInterface.__new__(HomeAssistantMQTTInterface)
    device = Device(DetectedPanel(None, "PRT3", "N/A", "test"))
    ha.entity_factory = MQTTAutodiscoveryEntityFactory("test/available", device)
    ha.partitions = {1: {"key": "home", "label": "Home"}}
    ha.publish = Mock()
    ha._publish_partition_configs({1: {}})
    return json.loads(ha.publish.call_args.args[1])


def test_keypad_reuses_existing_entity_and_hides_static_codes(bridge, monkeypatch):
    monkeypatch.setattr(cfg, "PRT3_PROMPT_FOR_CODE", False)
    old = discovery()
    assert not old["code_arm_required"] and not old["code_disarm_required"]
    assert "code" not in old and "command_template" not in old
    monkeypatch.setattr(cfg, "MQTT_HOMEASSISTANT_CODE", "071993")
    assert discovery()["code"] == "071993"
    monkeypatch.setattr(cfg, "PRT3_PROMPT_FOR_CODE", True)
    keypad = discovery()
    for key in ("unique_id", "state_topic", "command_topic"):
        assert keypad[key] == old[key]
    assert keypad["code"] == "REMOTE_CODE"
    assert keypad["code_arm_required"] and keypad["code_disarm_required"]
    assert keypad["retain"] is False
    assert keypad["supported_features"] == ["arm_away", "arm_home", "arm_night"]
    assert "071993" not in str(keypad) and cfg.PRT3_USER_CODE not in str(keypad)
    monkeypatch.setattr(cfg, "CONNECTION_TYPE", "Serial")
    assert discovery()["code"] == "071993"


@pytest.mark.parametrize("button,frame", [
    ("arm_away", b"AA001A038729\r"),
    ("arm_home", b"AA001S038729\r"),
    ("arm_night", b"AA001I038729\r"),
    ("disarm", b"AD001038729\r"),
])
async def test_keypad_to_wire(bridge, button, frame, caplog):
    conn = bridge.alarm.connection
    conn.wait_for_message = AsyncMock(return_value=parse_line(frame[:5].decode() + "&OK"))
    action = discovery()["payload_" + button]
    await send(bridge, json.dumps({"action": action, "code": "038729"}))
    conn.write.assert_called_once_with(frame)
    assert "accepted" in bridge.publish.call_args.args[1]
    assert cfg.PRT3_USER_CODE == "975312"
    assert "038729" not in caplog.text + str(bridge.publish.call_args_list)
    if button == "disarm":
        assert not bridge.alarm.storage.get_container("partition")[1]["arm"]


@pytest.mark.parametrize("action,echo", [("arm_stay", "AA001"), ("disarm", "AD001")])
async def test_panel_identifies_code_entry_separately(
    bridge, action, echo, monkeypatch, caplog
):
    monkeypatch.setattr(cfg, "MQTT_PUBLISH_RAW_EVENTS", True)
    ps.sendEvent.side_effect = bridge._handle_panel_event
    alarm = bridge.alarm
    reply = parse_line("UL001" + "Alex".ljust(16))
    alarm._on_labels_load(labels_dict_from_replies([reply]))
    alarm.connection.wait_for_message = AsyncMock(return_value=parse_line(echo + "&OK"))
    await send(bridge, json.dumps({"action": action, "code": "038729"}))
    assert f"Partition command: home={action}" in caplog.messages
    assert "Alex" not in caplog.text
    assert bridge.publish.call_args.args[1] == (
        f"Partition command accepted: home={action} user: None"
    )

    # A global entry also occurs at physical keypads without an MQTT command.
    alarm.handle_prt3_event_message(parse_line("G005N001A000"))
    assert (
        "PRT3 system event: G005N001A000 - code entered, user: Alex (#001)"
        in caplog.messages
    )
    assert "user: None" not in caplog.text
    assert "Alex" not in str(bridge.publish.call_args_list)
    assert "038729" not in caplog.text + str(bridge.publish.call_args_list)
    assert alarm.connection.write.call_count == 1


async def test_reconnect_forgets_previous_slot_owner(bridge, caplog):
    alarm = bridge.alarm
    alarm._on_labels_load({"user": {1: {"key": "alex", "label": "Alex"}}})
    alarm.connection.connected = False
    alarm.connection.connect = AsyncMock(return_value=True)
    alarm.connection.wait_for_message = AsyncMock(return_value=parse_line("COMM&ok"))
    assert await alarm.connect()
    alarm.handle_prt3_event_message(parse_line("G005N001A000"))
    assert "code entered, user: #001" in caplog.text
    assert "Alex" not in caplog.text


@pytest.mark.parametrize("group,action", [
    (9, "armed"), (10, "armed"), (13, "disarmed"), (14, "disarmed"),
    (16, "disarmed after alarm"), (17, "disarmed after alarm"),
])
def test_arm_disarm_uses_own_user_not_last_keypad(bridge, group, action, caplog):
    alarm = bridge.alarm
    alarm._on_labels_load({"user": {1: {"label": "Alex"}, 2: {"label": "Renée Roy"}}})
    alarm.handle_prt3_event_message(parse_line("G005N001A000"))
    caplog.clear()
    frame = f"G{group:03d}N002A001"
    alarm.handle_prt3_event_message(parse_line(frame))
    assert f"{frame} - partition 1 {action}, user: Renée Roy (#002)" in caplog.text
    assert "Alex" not in caplog.text
    assert "Renée Roy" not in str(ps.sendEvent.call_args.args[0].props)


def test_unlabelled_slots_and_non_user_events(bridge, caplog):
    alarm = bridge.alarm
    alarm._on_labels_load({"user": {
        1: {"label": "Alex"}, 2: {"label": " "}, 3: {"label": "038729"},
        4: {"label": "New\nLine"},
    }})
    for group in (1, 11, 12, 15, 18, 64, 65):
        frame = f"G{group:03d}N001A001"
        alarm.handle_prt3_event_message(parse_line(frame))
        assert f"PRT3 system event: {frame}" in caplog.messages
    assert "Alex" not in caplog.text
    for slot in ("002", "003", "004", "999"):
        alarm.handle_prt3_event_message(parse_line(f"G014N{slot}A001"))
        assert f"partition 1 disarmed, user: #{slot}" in caplog.text
    alarm.handle_prt3_event_message(parse_line("G005N000A000"))
    assert "code entered, user: unknown" in caplog.text
    assert "038729" not in caplog.text and "New\nLine" not in caplog.text


@pytest.mark.parametrize("action,frame", [
    ("arm_stay", b"AA001S038729\r"),
    ("disarm", b"AD001038729\r"),
])
@pytest.mark.parametrize("reply,status", [
    ("&fail", "refused"),
    ("!", "refused"),
    ("", "unconfirmed"),
])
async def test_keypad_command_confirmation(
    bridge, monkeypatch, action, frame, reply, status, caplog
):
    monkeypatch.setattr(cfg, "PRT3_COMMAND_TIMEOUT_MS", 1750)
    bridge.alarm.request_status_refresh = Mock()
    partition = bridge.alarm.storage.get_container("partition")[1]
    partition["arm"] = action == "disarm"
    conn = bridge.alarm.connection
    if reply == "&fail":
        reply = frame[:5].decode() + reply
    conn.wait_for_message = AsyncMock(return_value=parse_line(reply))
    await send(bridge, json.dumps({"action": action, "code": "038729"}))
    conn.write.assert_called_once_with(frame)
    conn.wait_for_message.assert_awaited_once()
    assert conn.wait_for_message.await_args.kwargs["timeout"] == 1.75
    bridge.alarm.request_status_refresh.assert_called_once()
    assert partition["arm"] is (action == "disarm")
    assert not bridge.alarm._partition_arm_freeze_until
    assert f"Partition command {status}:" in bridge.publish.call_args.args[1]
    assert "user: None" not in caplog.text
    if status == "unconfirmed":
        assert "1750 ms" in caplog.text
        assert "refused" not in caplog.text
    assert "038729" not in caplog.text + str(bridge.publish.call_args_list)


@pytest.mark.parametrize("payload", [
    "arm", "arm_stay", "disarm", "disarm 038729", "code_toggle-038729",
    '{"action":"arm"}', '{"action":"arm","code":"038729"', '["038729"]',
    '{"action":"disarm","code":"038729","user":"test"}',
    '{"action":"038729","code":"038729"}',
] + [json.dumps({"action": "arm", "code": value}) for value in (
    None, "", True, 38729, [], "0387290", "0387 9", "03872\n", "０３８７２９",
)])
async def test_invalid_messages_never_fall_back(bridge, payload, caplog):
    await send(bridge, payload)
    bridge.alarm.connection.write.assert_not_called()
    bridge.publish.assert_not_called()
    assert "038729" not in caplog.text


async def test_retained_unavailable_and_stale_discovery(bridge, monkeypatch, caplog):
    message = '{"action":"arm","code":"038729"}'
    alarm = bridge.alarm
    await send(bridge, message, retain=True)
    for target in ("home/extra", "0", "all"):
        await send(bridge, message, target)
    bridge.alarm = None
    await send(bridge, message)
    bridge.alarm = alarm
    monkeypatch.setattr(cfg, "PRT3_PROMPT_FOR_CODE", False)
    await send(bridge, message)
    alarm.connection.write.assert_not_called()
    bridge.publish.assert_not_called()
    assert "038729" not in caplog.text


@pytest.mark.parametrize("saved", ["", "975312"])
async def test_direct_commands_cannot_skip_prompt(bridge, saved, monkeypatch):
    monkeypatch.setattr(cfg, "PRT3_USER_CODE", saved)
    for action in ("arm", "disarm"):
        assert not await bridge.alarm.control_partition("home", action)
        assert not await bridge.alarm.panel.control_partitions([1], action, user_code="")
    bridge.alarm.connection.write.assert_not_called()


async def test_each_command_has_its_own_code(bridge, caplog):
    conn = bridge.alarm.connection
    conn.wait_for_message = AsyncMock(return_value=parse_line("AA001&OK"))
    await asyncio.gather(
        send(bridge, '{"action":"arm","code":"0183"}'),
        send(bridge, '{"action":"arm_stay","code":"0345"}'),
    )
    await send(bridge, "arm")
    assert conn.write.call_args_list == [call(b"AA001A0183\r"), call(b"AA001S0345\r")]
    assert cfg.PRT3_USER_CODE == "975312"
    for code in ("0183", "0345"):
        assert code not in caplog.text + str(bridge.publish.call_args_list)


async def test_legacy_mqtt_commands(bridge, monkeypatch, caplog):
    monkeypatch.setattr(cfg, "PRT3_PROMPT_FOR_CODE", False)
    conn = bridge.alarm.connection
    conn.wait_for_message = AsyncMock(side_effect=[
        parse_line("AA001&OK"), parse_line("AD001&OK"), parse_line("AQ001&OK")
    ])
    await send(bridge, "armed_home USER")
    assert "Partition command: home=arm_stay user: USER" in caplog.messages
    await send(bridge, "disarm")
    monkeypatch.setattr(cfg, "PRT3_USER_CODE", "")
    await send(bridge, "arm")
    await send(bridge, "disarm")
    assert conn.write.call_args_list == [
        call(b"AA001S975312\r"), call(b"AD001975312\r"), call(b"AQ001A\r")
    ]
