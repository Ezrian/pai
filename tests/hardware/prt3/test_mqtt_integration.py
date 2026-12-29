"""
MQTT / HA-discovery integration tests for PRT3.

Coverage:
  - panel_detected emitted from connect() with synthetic DetectedPanel
  - UtilityKeyButton.serialize() produces correct HA discovery JSON
  - MQTTAutodiscoveryEntityFactory.make_utility_key_button wires correctly
  - HomeAssistantMQTTInterface._publish_utility_key_configs publishes one
    config per key in PRT3_UTILITY_KEYS
  - PRT3Event.from_prt3 sets timestamp and subtype for event passthrough
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch, call

import pytest

from paradox.data.model import DetectedPanel
from paradox.interfaces.mqtt.entities.button import UtilityKeyButton
from paradox.interfaces.mqtt.entities.device import Device
from paradox.interfaces.mqtt.entities.factory import MQTTAutodiscoveryEntityFactory


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_device(serial="prt3_ttyusb0", model="PRT3"):
    panel = DetectedPanel(
        product_id=None,
        model=model,
        firmware_version="N/A",
        serial_number=serial,
    )
    return Device(panel)


# ---------------------------------------------------------------------------
# panel_detected emission on PRT3 connect()
# ---------------------------------------------------------------------------


async def test_prt3_connect_emits_panel_detected(monkeypatch):
    """After COMM&ok, connect() must publish panel_detected with model='PRT3'."""
    import paradox.paradox as paradox_module
    from paradox.paradox import Paradox
    from paradox.data.enums import RunState

    monkeypatch.setattr(paradox_module.cfg, "CONNECTION_TYPE", "PRT3")
    monkeypatch.setattr(paradox_module.cfg, "PRT3_SERIAL_PORT", "/dev/ttyUSB0")

    paradox = Paradox.__new__(Paradox)
    paradox.request_lock = asyncio.Lock()
    paradox.busy = asyncio.Lock()
    paradox.loop_wait_event = asyncio.Event()
    paradox._run_state = RunState.STOP
    paradox.work_loop = None
    paradox.panel = None
    paradox._connection = None

    from paradox.data.memory_storage import MemoryStorage
    paradox.storage = MemoryStorage()

    # Mock connection.connect() → True
    mock_conn = AsyncMock()
    mock_conn.connect = AsyncMock(return_value=True)
    mock_conn.connected = True
    paradox._connection = mock_conn

    # Capture ps.sendMessage calls
    detected_panels = []

    original_send = paradox_module.ps.sendMessage

    def capture_send(topic, **kwargs):
        if topic == "panel_detected":
            detected_panels.append(kwargs.get("panel"))
        return original_send(topic, **kwargs)

    monkeypatch.setattr(paradox_module.ps, "sendMessage", capture_send)

    # Mock PRT3Panel.initialize_communication → True
    with patch("paradox.hardware.prt3.panel.PRT3Panel.initialize_communication",
               new=AsyncMock(return_value=True)):
        result = await paradox.connect()

    assert result is True
    assert len(detected_panels) == 1
    panel = detected_panels[0]
    assert isinstance(panel, DetectedPanel)
    assert panel.model == "PRT3"
    assert panel.serial_number.startswith("prt3_")
    # serial_number must be MQTT-topic-safe (no slashes)
    assert "/" not in panel.serial_number

    stats = paradox.prt3_diagnostics
    assert stats.reconnections == 0
    assert paradox.panel.parse_message(b"RR002COOOO") is None
    with patch("paradox.hardware.prt3.panel.PRT3Panel.initialize_communication",
               new=AsyncMock(side_effect=[False, True])):
        assert not await paradox._prt3_connect()
        assert stats.reconnections == 0
        assert await paradox._prt3_connect()
    assert paradox.panel.diagnostics is stats
    assert stats.reconnections == 1
    assert stats.invalid_frames == 1


def test_mqtt_loop_starts_with_connection_parameters():
    from paradox.interfaces.mqtt.core import ConnectionState, MQTTConnection

    mqtt = MQTTConnection.__new__(MQTTConnection)
    mqtt.client = MagicMock()
    mqtt.state = ConnectionState.NEW

    def loop_start():
        assert mqtt.state == ConnectionState.CONNECTING
        mqtt.client.connect_async.assert_called_once()
        mqtt.state = ConnectionState.CONNECTED

    mqtt.client.loop_start.side_effect = loop_start
    mqtt.start()
    mqtt.start()
    mqtt.client.loop_start.assert_called_once()
    assert mqtt.state == ConnectionState.CONNECTED


@pytest.mark.parametrize("connection_type", ["PRT3", "Serial"])
def test_prt3_diagnostic_discovery(monkeypatch, connection_type):
    from paradox.config import config as cfg
    from paradox.hardware.prt3.diagnostics import PRT3Diagnostics
    from paradox.interfaces.mqtt.homeassistant import HomeAssistantMQTTInterface

    monkeypatch.setattr(cfg, "CONNECTION_TYPE", connection_type)
    iface = HomeAssistantMQTTInterface.__new__(HomeAssistantMQTTInterface)
    iface.entity_factory = MQTTAutodiscoveryEntityFactory("test/available")
    iface.publish = MagicMock()
    iface.run_status_topic = "test/state"
    iface.alarm = MagicMock()
    iface.alarm.storage.get_container.return_value = {}
    iface._publish_when_ready(DetectedPanel(None, "PRT3", "N/A", "test"), {})
    configs = [json.loads(c.args[1]) for c in iface.publish.call_args_list]
    pai_status = configs[0]
    assert pai_status["unique_id"] == "paradox_test_pai_status"
    assert pai_status["name"] == "PAI Status"
    assert pai_status["state_topic"] == "test/state"
    assert "availability_topic" not in pai_status
    assert iface.publish.call_args_list[0].args[0] == (
        f"{cfg.MQTT_HOMEASSISTANT_DISCOVERY_PREFIX}/sensor/test/pai_status/config"
    )
    if connection_type != "PRT3":
        assert len(configs) == 1
        assert "entity_category" not in pai_status
        assert "icon" not in pai_status
        return

    assert pai_status["entity_category"] == "diagnostic"
    assert pai_status["icon"] == "mdi:lan-connect"
    stats = iface.alarm.prt3_diagnostics = PRT3Diagnostics()
    stats.connected()
    stats.received()
    stats.poll_duration = 0.125
    iface._publish_prt3_diagnostics({})
    topic, payload, qos, retain = iface.publish.call_args.args
    assert topic == f"{cfg.MQTT_BASE_TOPIC}/diagnostics/prt3"
    assert retain == cfg.MQTT_RETAIN
    values = json.loads(payload)
    assert values["poll_duration"] == 0.125
    assert values["uptime"] >= 0
    assert values["connected_since"].endswith("+00:00")
    assert values["recovered_reads"] == 0
    assert len(values) == 8
    assert len(configs) == len({c["unique_id"] for c in configs}) == 8
    assert {c["value_template"] for c in configs[1:]} == {
        "{{ value_json." + key + " | default(none) }}" for key in values if key != "uptime"
    }
    by_id = {c["unique_id"]: c for c in configs}
    uptime = by_id["paradox_test_diagnostic_prt3_uptime"]
    assert uptime["device_class"] == "timestamp"
    assert "unit_of_measurement" not in uptime
    assert "value_json.connected_since" in uptime["value_template"]
    assert by_id["paradox_test_diagnostic_prt3_poll_duration"]["unit_of_measurement"] == "s"
    for config in configs[1:]:
        if "device_class" not in config:
            assert config["icon"].startswith("mdi:")
        assert config["state_topic"] == topic
        assert config["device"] == configs[0]["device"]
        assert config["entity_category"] == "diagnostic"
        assert config["availability_topic"] == "test/available"
        assert "command_topic" not in config


def test_prt3_software_version_scoped_to_bridge(monkeypatch):
    monkeypatch.delenv("PAI_ENHANCED_VERSION", raising=False)
    assert _make_device().serialize()["sw_version"] == "N/A"
    monkeypatch.setenv("PAI_ENHANCED_VERSION", "test")
    assert _make_device().serialize()["sw_version"] == "PAI Enhanced test"
    assert _make_device(model="EVO").serialize()["sw_version"] == "N/A"
    hardware = Device(DetectedPanel(None, "PRT3", "1.23", "test"))
    assert hardware.serialize()["sw_version"] == "1.23"


async def test_prt3_connect_no_panel_detected_on_comm_fail(monkeypatch):
    """If COMM&fail is received, panel_detected must NOT be sent."""
    import paradox.paradox as paradox_module
    from paradox.paradox import Paradox
    from paradox.data.enums import RunState

    monkeypatch.setattr(paradox_module.cfg, "CONNECTION_TYPE", "PRT3")
    monkeypatch.setattr(paradox_module.cfg, "PRT3_SERIAL_PORT", "/dev/ttyUSB0")

    paradox = Paradox.__new__(Paradox)
    paradox.request_lock = asyncio.Lock()
    paradox.busy = asyncio.Lock()
    paradox.loop_wait_event = asyncio.Event()
    paradox._run_state = RunState.STOP
    paradox.work_loop = None
    paradox.panel = None
    paradox._connection = None

    from paradox.data.memory_storage import MemoryStorage
    paradox.storage = MemoryStorage()

    mock_conn = AsyncMock()
    mock_conn.connect = AsyncMock(return_value=True)
    paradox._connection = mock_conn

    detected_panels = []
    original_send = paradox_module.ps.sendMessage

    def capture_send(topic, **kwargs):
        if topic == "panel_detected":
            detected_panels.append(kwargs.get("panel"))
        return original_send(topic, **kwargs)

    monkeypatch.setattr(paradox_module.ps, "sendMessage", capture_send)

    with patch("paradox.hardware.prt3.panel.PRT3Panel.initialize_communication",
               new=AsyncMock(return_value=False)):
        result = await paradox.connect()

    assert result is False
    assert detected_panels == []


# ---------------------------------------------------------------------------
# UtilityKeyButton serialisation
# ---------------------------------------------------------------------------


def test_utility_key_button_command_topic(monkeypatch):
    """command_topic must use MQTT_BASE_TOPIC / MQTT_CONTROL_TOPIC / MQTT_UTILITY_KEY_TOPIC."""
    import paradox.interfaces.mqtt.entities.button as btn_module

    monkeypatch.setattr(btn_module.cfg, "MQTT_BASE_TOPIC", "paradox")
    monkeypatch.setattr(btn_module.cfg, "MQTT_CONTROL_TOPIC", "control")
    monkeypatch.setattr(btn_module.cfg, "MQTT_UTILITY_KEY_TOPIC", "utility_key")

    device = _make_device()
    button = UtilityKeyButton(5, "Lock Door", device, "paradox/status")

    assert button.command_topic == "paradox/control/utility_key/5"


def test_utility_key_button_configuration_topic(monkeypatch):
    """configuration_topic must use HA discovery prefix / 'button' / serial / entity_id / 'config'."""
    import paradox.interfaces.mqtt.entities.button as btn_module

    monkeypatch.setattr(btn_module.cfg, "MQTT_HOMEASSISTANT_DISCOVERY_PREFIX", "homeassistant")

    device = _make_device(serial="prt3_ttyusb0")
    button = UtilityKeyButton(5, "Lock Door", device, "paradox/status")

    assert button.configuration_topic == "homeassistant/button/prt3_ttyusb0/utility_key_5/config"


def test_utility_key_button_serialize_keys(monkeypatch):
    """serialize() must include payload_press and command_topic; must not include state_topic."""
    import paradox.interfaces.mqtt.entities.button as btn_module

    monkeypatch.setattr(btn_module.cfg, "MQTT_BASE_TOPIC", "paradox")
    monkeypatch.setattr(btn_module.cfg, "MQTT_CONTROL_TOPIC", "control")
    monkeypatch.setattr(btn_module.cfg, "MQTT_UTILITY_KEY_TOPIC", "utility_key")
    monkeypatch.setattr(btn_module.cfg, "MQTT_HOMEASSISTANT_ENTITY_PREFIX", "")

    device = _make_device()
    button = UtilityKeyButton(5, "Lock Door", device, "paradox/status")
    config = button.serialize()

    assert config["payload_press"] == "trigger"
    assert "command_topic" in config
    assert "state_topic" not in config
    assert config["name"] == "Lock Door"
    assert "prt3_ttyusb0" in config["unique_id"]


def test_utility_key_button_label_fallback(monkeypatch):
    """Empty label falls back to 'Utility Key {n}'."""
    import paradox.interfaces.mqtt.entities.button as btn_module

    monkeypatch.setattr(btn_module.cfg, "MQTT_HOMEASSISTANT_ENTITY_PREFIX", "")

    device = _make_device()
    button = UtilityKeyButton(7, "", device, "paradox/status")
    config = button.serialize()

    assert config["name"] == "Utility Key 7"


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def test_factory_make_utility_key_button(monkeypatch):
    import paradox.interfaces.mqtt.entities.button as btn_module

    monkeypatch.setattr(btn_module.cfg, "MQTT_BASE_TOPIC", "paradox")
    monkeypatch.setattr(btn_module.cfg, "MQTT_CONTROL_TOPIC", "control")
    monkeypatch.setattr(btn_module.cfg, "MQTT_UTILITY_KEY_TOPIC", "utility_key")
    monkeypatch.setattr(btn_module.cfg, "MQTT_HOMEASSISTANT_ENTITY_PREFIX", "")

    device = _make_device()
    factory = MQTTAutodiscoveryEntityFactory("paradox/status", device)

    button = factory.make_utility_key_button(3, "Garden Lights")

    assert isinstance(button, UtilityKeyButton)
    assert button.key_num == 3
    assert button.label == "Garden Lights"
    assert button.command_topic == "paradox/control/utility_key/3"


# ---------------------------------------------------------------------------
# HomeAssistantMQTTInterface._publish_utility_key_configs
# ---------------------------------------------------------------------------


def test_publish_utility_key_configs_publishes_one_per_key(monkeypatch):
    """_publish_utility_key_configs must call _publish_config once per valid key."""
    import paradox.interfaces.mqtt.homeassistant as ha_module

    monkeypatch.setattr(ha_module.cfg, "MQTT_BASE_TOPIC", "paradox")
    monkeypatch.setattr(ha_module.cfg, "MQTT_CONTROL_TOPIC", "control")
    monkeypatch.setattr(ha_module.cfg, "MQTT_UTILITY_KEY_TOPIC", "utility_key")
    monkeypatch.setattr(ha_module.cfg, "MQTT_HOMEASSISTANT_DISCOVERY_PREFIX", "homeassistant")
    monkeypatch.setattr(ha_module.cfg, "MQTT_HOMEASSISTANT_ENTITY_PREFIX", "")

    from paradox.interfaces.mqtt.homeassistant import HomeAssistantMQTTInterface

    iface = HomeAssistantMQTTInterface.__new__(HomeAssistantMQTTInterface)
    device = _make_device()
    iface.entity_factory = MQTTAutodiscoveryEntityFactory("paradox/status", device)
    iface._publish_config = MagicMock()

    iface._publish_utility_key_configs({1: "Lock Front", 5: "Garden Lights"})

    assert iface._publish_config.call_count == 2
    published = [c.args[0] for c in iface._publish_config.call_args_list]
    topics = {b.configuration_topic for b in published}
    assert "homeassistant/button/prt3_ttyusb0/utility_key_1/config" in topics
    assert "homeassistant/button/prt3_ttyusb0/utility_key_5/config" in topics


def test_publish_utility_key_configs_skips_invalid_keys(monkeypatch):
    """Non-integer keys in PRT3_UTILITY_KEYS are skipped with a warning."""
    import paradox.interfaces.mqtt.homeassistant as ha_module

    monkeypatch.setattr(ha_module.cfg, "MQTT_BASE_TOPIC", "paradox")
    monkeypatch.setattr(ha_module.cfg, "MQTT_CONTROL_TOPIC", "control")
    monkeypatch.setattr(ha_module.cfg, "MQTT_UTILITY_KEY_TOPIC", "utility_key")
    monkeypatch.setattr(ha_module.cfg, "MQTT_HOMEASSISTANT_ENTITY_PREFIX", "")

    from paradox.interfaces.mqtt.homeassistant import HomeAssistantMQTTInterface

    iface = HomeAssistantMQTTInterface.__new__(HomeAssistantMQTTInterface)
    device = _make_device()
    iface.entity_factory = MQTTAutodiscoveryEntityFactory("paradox/status", device)
    iface._publish_config = MagicMock()

    iface._publish_utility_key_configs({"bad": "Label", 2: "Valid"})

    assert iface._publish_config.call_count == 1


# ---------------------------------------------------------------------------
# PRT3Event timestamp and subtype for event passthrough
# ---------------------------------------------------------------------------


def test_prt3_event_has_current_timestamp():
    import time
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    before = int(time.time())
    evt = PRT3Event.from_prt3(PRT3SystemEvent(group=10, number=1, area=1))
    after = int(time.time())

    assert before <= evt.timestamp <= after


def test_prt3_event_has_subtype():
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    evt = PRT3Event.from_prt3(PRT3SystemEvent(group=10, number=1, area=1))
    assert evt.subtype == "arm"


def test_prt3_event_unknown_group_has_subtype_unknown():
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    evt = PRT3Event.from_prt3(PRT3SystemEvent(group=999, number=0, area=0))
    assert evt.subtype == "unknown"


def test_prt3_event_props_includes_subtype_and_timestamp():
    """event.props must surface subtype and a non-zero timestamp for MQTT passthrough."""
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    evt = PRT3Event.from_prt3(PRT3SystemEvent(group=1, number=3, area=1))
    props = evt.props

    assert "subtype" in props
    assert props["subtype"] == "open"
    assert "timestamp" in props
    assert props["timestamp"] > 0


# ---------------------------------------------------------------------------
# Exit-delay / arming-state events (G065 per-N dispatch)
# ---------------------------------------------------------------------------


def test_g065_n1_sets_exit_delay():
    """G065N001 must set exit_delay=True so paradox.py maps current_state='arming'."""
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    evt = PRT3Event.from_prt3(PRT3SystemEvent(group=65, number=1, area=2))

    assert evt.change.get("exit_delay") is True
    assert "arm" not in evt.change, "G065N001 must not set arm=True (causes flicker)"
    assert evt.subtype == "exit_delay"
    assert evt.id == 2   # partition element_id == area


def test_g065_n2_sets_entry_delay():
    """G065N002 must set entry_delay=True."""
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    evt = PRT3Event.from_prt3(PRT3SystemEvent(group=65, number=2, area=1))

    assert evt.change.get("entry_delay") is True
    assert evt.subtype == "entry_delay"


def test_g065_other_n_is_noop():
    """G065 N=000 (Ready) and N>=3 produce no state change (informational only).

    Per spec, G065 N=000 is the 'Ready' status flag (no zones open), NOT an
    'exit-delay cleared' signal — the panel can fire it while exit delay is
    active.  exit_delay is cleared by arm/disarm events or by the optimistic
    update on disarm command acceptance, not by Ready snapshots.
    """
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    for n in (0, 3, 4, 5):
        evt = PRT3Event.from_prt3(PRT3SystemEvent(group=65, number=n, area=1))
        assert evt.change == {}, f"G065N{n:03d} should be a no-op, got {evt.change}"


def test_arm_event_clears_exit_delay():
    """Per PRT3 spec page 18: G009=Master, G010=User, G011=Keyswitch, G012=Special arm."""
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    for group in (9, 10, 11, 12):
        evt = PRT3Event.from_prt3(PRT3SystemEvent(group=group, number=1, area=1))
        assert evt.change.get("arm") is True, f"G{group:03d} must set arm=True"
        assert evt.change.get("exit_delay") is False, \
            f"G{group:03d} must clear exit_delay to avoid stale arming state"


def test_disarm_event_clears_exit_delay():
    """Per PRT3 spec page 18: G013=Master, G014=User, G015=Keyswitch, G016/17 after alarm.

    G013 is the critical regression: previously mismapped as 'auto-armed' which
    caused arm=True to be set when the panel reported a master-code disarm,
    producing a transient 'armed_away' flash in HA before the next RA poll
    corrected the state.
    """
    from paradox.hardware.prt3.parser import PRT3SystemEvent
    from paradox.hardware.prt3.event import PRT3Event

    for group in (13, 14, 15, 16, 17, 20):
        evt = PRT3Event.from_prt3(PRT3SystemEvent(group=group, number=1, area=1))
        assert evt.change.get("arm") is False, f"G{group:03d} must set arm=False"
        assert evt.change.get("exit_delay") is False, \
            f"G{group:03d} must clear exit_delay (cancels in-progress arming)"
