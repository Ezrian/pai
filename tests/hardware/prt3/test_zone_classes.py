"""Check Supervisor options through the actual MQTT discovery serializer."""

import json
from unittest.mock import Mock

import pytest

from paradox.config import Config, PRT3_DEVICE_CLASSES
from paradox.data.model import DetectedPanel
from paradox.hardware.prt3.adapter import labels_dict_from_replies
from paradox.hardware.prt3.parser import parse_line
from paradox.interfaces.mqtt.basic import BasicMQTTInterface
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
    monkeypatch.setattr("paradox.interfaces.mqtt.helpers.cfg", config)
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
    expected = next(v for v in before.values() if v["state_topic"].endswith("/012/open"))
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


def test_numeric_zones_cannot_reuse_legacy_numeric_labels(monkeypatch, tmp_path):
    old = discover(monkeypatch, load(tmp_path, connection="Serial"))
    new = discover(monkeypatch, load(tmp_path))
    assert len(new) == 4 and not set(new).intersection(old)
    for field in ("state_topic", "unique_id"):
        assert not {v[field] for v in old.values()}.intersection(v[field] for v in new.values())
    for payload in new.values():
        assert "name" not in payload
        assert "/states/prt3/zones/" in payload["state_topic"]
        assert payload["device"]["model_id"] == payload["state_topic"].split("/")[-2]


@pytest.mark.parametrize("number,expected", [(1, "001"), (17, "017"), (192, "192")])
def test_zone_number_determines_device_id(monkeypatch, tmp_path, number, expected):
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
            "identifiers": [f"Paradox_test_prt3_zone_{expected}"],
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


def test_states_match_discovery_across_renames_and_legacy_topics(monkeypatch, tmp_path):
    config = load(tmp_path)
    for module in ("basic", "helpers", "entities.abstract_entity", "entities.binary_sensors"):
        monkeypatch.setattr(f"paradox.interfaces.mqtt.{module}.cfg", config)
    device = Device(DetectedPanel(None, "PRT3", "N/A", "test"))
    factory = MQTTAutodiscoveryEntityFactory("available", device)
    mqtt = BasicMQTTInterface.__new__(BasicMQTTInterface)
    mqtt.publish = Mock()
    base = f"{config.MQTT_BASE_TOPIC}/{config.MQTT_STATES_TOPIC}"
    retained = {"homeassistant/binary_sensor/test/zone_017_open/config": {
        "unique_id": "paradox_test_zone_017_open", "state_topic": f"{base}/zones/017/open",
        "device": {"identifiers": ["Paradox_test_zone_017"]},
    }}
    original = {}
    for label in ("017", "Front Door", "Window", ""):
        zones = labels_dict_from_replies(
            parse_line(f"ZL{n:03d}{label:<16}") for n in (2, 17)
        )["zone"]
        for number, zone in zones.items():
            for prop in ("open", "tamper"):
                sensor = factory.make_zone_status_binary_sensor(zone, prop)
                topic = sensor.configuration_topic
                payload = sensor.serialize()
                retained[topic] = payload
                name = payload["device"]["name"]
                assert name == (label or f"Zone {number:03d} · Sans nom")
                identity = (topic, payload["unique_id"], payload["state_topic"],
                            payload["device"]["identifiers"][0])
                assert original.setdefault((number, prop), identity) == identity
                for key in (zone["key"], number):
                    mqtt._publish(base, "zone", key, prop, True)
                    assert mqtt.publish.call_args.args == (payload["state_topic"], "True")
        assert len(retained) == 5
        for field in ("unique_id", "state_topic"):
            assert len({p[field] for p in retained.values()}) == 5
        assert len({p["device"]["identifiers"][0] for p in retained.values()}) == 3


def test_review_discovery_and_replay_after_ha_birth(monkeypatch):
    from paradox.config import config

    monkeypatch.setattr(config, "CONNECTION_TYPE", "PRT3")
    iface = HomeAssistantMQTTInterface.__new__(HomeAssistantMQTTInterface)
    iface.entity_factory = MQTTAutodiscoveryEntityFactory("available")
    iface.publish = Mock()
    iface.alarm = Mock()
    iface.alarm.prt3_zone_reviews = {"active": [], "suspended": ["017"]}
    iface.alarm.storage.get_container.return_value = {}
    iface.run_status_topic = "status"
    iface._publish_zone_reviews()
    iface.publish.assert_not_called()
    iface._publish_when_ready(DetectedPanel(None, "PRT3", "N/A", "test"), {})
    assert iface.publish.call_count == 10  # Eight original diagnostics, review config and state
    initial = iface.publish.call_args_list[-2:]
    discovery = json.loads(initial[0].args[1])
    assert discovery["device"]["identifiers"] == ["Paradox_test"]
    assert discovery["name"] == "Zones à vérifier"
    assert discovery["device_class"] == "problem"
    assert discovery["entity_category"] == "diagnostic"
    topic, raw, qos, retain = initial[1].args
    assert topic == discovery["state_topic"] == discovery["json_attributes_topic"]
    assert json.loads(raw) == {"active": [], "suspended": ["017"]}
    assert qos == 1 and retain
    iface.publish.reset_mock()
    iface._on_ha_status(None, None, Mock(payload=b"offline"))
    iface.publish.assert_not_called()
    iface._on_ha_status(None, None, Mock(payload=b"online"))
    assert iface.publish.call_args_list == initial
