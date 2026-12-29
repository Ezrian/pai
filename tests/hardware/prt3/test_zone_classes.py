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
    monkeypatch.setattr("paradox.interfaces.mqtt.entities.abstract_entity.cfg", config)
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


def test_multiple_groups(tmp_path):
    groups = [{"zones": 12, "device_class": "door"}, {"zones": "40", "device_class": "window"}]
    assert load(tmp_path, groups).prt3_zone_classes == {12: "door", 40: "window"}


@pytest.mark.parametrize("connection", ["Serial", "IP"])
def test_other_connections_keep_original_discovery(monkeypatch, tmp_path, connection):
    groups = [{"zones": 12, "device_class": "door"}]
    actual = discover(monkeypatch, load(tmp_path, groups, connection))
    assert actual == discover(monkeypatch, load(tmp_path, connection=connection))
    for payload in actual.values():
        assert "model_id" not in payload["device"]
        assert payload["name"].startswith("Zone Label")
        if payload["state_topic"].endswith("/open"):
            assert payload["device_class"] == "motion"
        else:
            assert "device_class" not in payload


def test_native_names_change_only_discovery_metadata(monkeypatch, tmp_path):
    old = discover(monkeypatch, load(tmp_path, connection="Serial"))
    new = discover(monkeypatch, load(tmp_path))
    assert len(new) == 4
    for payload in old.values():
        del payload["name"]
        payload["device"]["model_id"] = "012" if "/Label12/" in payload["state_topic"] else "040"
        if payload["state_topic"].endswith("/tamper"):
            payload["device_class"] = "tamper"
    assert new == old


@pytest.mark.parametrize("number,expected", [(1, "001"), (17, "017"), (192, "192")])
def test_zone_number_only_changes_device_model_id(monkeypatch, tmp_path, number, expected):
    config = load(tmp_path)
    monkeypatch.setattr("paradox.interfaces.mqtt.entities.abstract_entity.cfg", config)
    monkeypatch.setattr(binary_sensors, "cfg", config)
    factory = MQTTAutodiscoveryEntityFactory("available", Device(DetectedPanel(None, "PRT3", "N/A", "test")))
    zone = {"id": number, "key": "Patio", "label": "Porte patio"}
    for entity in (
        factory.make_zone_status_binary_sensor(zone, "open"),
        factory.make_zone_status_binary_sensor(zone, "tamper"),
        factory.make_zone_status_numeric_sensor(zone, "signal_strength"),
        factory.make_zone_bypass_switch(zone),
    ):
        assert entity.serialize()["device"] == {
            "identifiers": ["Paradox_test_zone_Patio"],
            "name": "Porte patio",
            "model": "Zone",
            "model_id": expected,
            "manufacturer": "Paradox",
            "via_device": "Paradox_test",
        }
    assert "model_id" not in factory.device.serialize()


@pytest.mark.parametrize("number", [None, 0, True, 193, "17"])
def test_no_invented_zone_number(monkeypatch, tmp_path, number):
    monkeypatch.setattr("paradox.interfaces.mqtt.entities.abstract_entity.cfg", load(tmp_path))
    factory = MQTTAutodiscoveryEntityFactory("available", Device(DetectedPanel(None, "PRT3", "N/A", "test")))
    sensor = factory.make_zone_status_binary_sensor({"id": number, "key": "Entry"}, "open")
    assert "model_id" not in sensor.serialize()["device"]


def test_explicit_name_prefix_is_respected(monkeypatch, tmp_path):
    config = load(tmp_path)
    monkeypatch.setattr(config, "MQTT_HOMEASSISTANT_ENTITY_PREFIX", "Custom ")
    for payload in discover(monkeypatch, config).values():
        assert payload["name"].startswith("Custom Zone Label")
        if payload["state_topic"].endswith("/tamper"):
            assert payload["device_class"] == "tamper"


def test_other_zone_properties_keep_their_names(monkeypatch, tmp_path):
    monkeypatch.setattr(binary_sensors, "cfg", load(tmp_path))
    factory = MQTTAutodiscoveryEntityFactory("available", Device(DetectedPanel(None, "PRT3", "N/A", "test")))
    sensor = factory.make_zone_status_binary_sensor({"id": 7, "key": "Entry"}, "low_battery_trouble")
    payload = sensor.serialize()
    assert payload["name"] == "Zone Entry Low Battery Trouble"
    assert "device_class" not in payload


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
