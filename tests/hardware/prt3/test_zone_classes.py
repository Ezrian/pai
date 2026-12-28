"""Check Supervisor options through the actual MQTT discovery serializer."""

import json
from unittest.mock import Mock

import pytest

from paradox.config import Config, PRT3_DEVICE_CLASSES
from paradox.data.model import DetectedPanel
from paradox.hardware.prt3.adapter import labels_dict_from_replies
from paradox.hardware.prt3.parser import parse_line
from paradox.interfaces.mqtt.entities import binary_sensors
from paradox.interfaces.mqtt.entities.device import Device
from paradox.interfaces.mqtt.entities.factory import MQTTAutodiscoveryEntityFactory
from paradox.interfaces.mqtt.homeassistant import HomeAssistantMQTTInterface


def load(tmp_path, groups=None, connection="PRT3"):
    options = {"CONNECTION_TYPE": connection}
    if groups is not None:
        options["PRT3_ZONE_CLASSES"] = groups
    path = tmp_path / "options.json"
    path.write_text(json.dumps(options))
    config = Config()
    config.load(str(path))
    return config


def discover(monkeypatch, config):
    monkeypatch.setattr(binary_sensors, "cfg", config)
    interface = HomeAssistantMQTTInterface.__new__(HomeAssistantMQTTInterface)
    panel = DetectedPanel(None, "PRT3", "N/A", "test")
    interface.entity_factory = MQTTAutodiscoveryEntityFactory("test/available", Device(panel))
    interface.zones = labels_dict_from_replies(
        parse_line(f"ZL{zone:03d}{'Label' + str(zone):<16}") for zone in (12, 40)
    )["zone"]
    interface.publish = Mock()
    interface._publish_zone_configs({i: {"open": False, "tamper": False} for i in (12, 40)})
    return {
        call.args[0]: json.loads(call.args[1])
        for call in interface.publish.call_args_list
    }


@pytest.mark.parametrize("device_class", PRT3_DEVICE_CLASSES)
def test_only_selected_open_sensor_changes(monkeypatch, tmp_path, device_class):
    before = discover(monkeypatch, load(tmp_path))
    assert len(before) == 4
    config = load(tmp_path, [{"zones": "10 - 12, 33", "device_class": device_class}])
    expected = next(v for v in before.values() if v["state_topic"].endswith("/Label12/open"))
    assert expected["device_class"] == "motion"
    expected["device_class"] = device_class
    # This also checks device IDs, unique IDs, MQTT topics, payloads and tamper.
    assert discover(monkeypatch, config) == before


def test_multiple_groups_and_non_prt3(monkeypatch, tmp_path):
    groups = [{"zones": 12, "device_class": "door"}, {"zones": "40", "device_class": "window"}]
    assert load(tmp_path, groups).prt3_zone_classes == {12: "door", 40: "window"}
    assert discover(monkeypatch, load(tmp_path, groups, "Serial")) == discover(
        monkeypatch, load(tmp_path)
    )


@pytest.mark.parametrize("zones", ["", "0", "193", "8-4", "2,,3", "1-4,4", "a", True, None])
def test_bad_zone_selection_rejected(tmp_path, zones):
    with pytest.raises(ValueError, match="PRT3_ZONE_CLASSES"):
        load(tmp_path, [{"zones": zones, "device_class": "door"}])


@pytest.mark.parametrize("groups", [
    [{}], [None], [{"zones": "1", "device_class": "leak"}],
    [{"zones": "3-8", "device_class": "door"}, {"zones": 5, "device_class": "motion"}],
])
def test_conflicting_or_invalid_classes_rejected(tmp_path, groups):
    with pytest.raises(ValueError, match="PRT3_ZONE_CLASSES"):
        load(tmp_path, groups)
