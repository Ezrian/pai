from paradox.config import config as cfg
from paradox.interfaces.mqtt.entities.abstract_entity import AbstractEntity
from paradox.lib.utils import sanitize_key


class AbstractStatusBinarySensor(AbstractEntity):
    def __init__(self, entity, property: str, device, availability_topic: str):
        super().__init__(device, availability_topic)

        self.label = entity.get("label", entity["key"].replace("_", " "))
        self.property = property

        self.key = sanitize_key(entity["key"])

        self.hass_entity_type = "binary_sensor"

    def serialize(self):
        config = super().serialize()
        config.update(dict(
            payload_on="True",
            payload_off="False",
        ))
        return config


class PartitionBinarySensor(AbstractStatusBinarySensor):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.pai_entity_type = "partition"


class ZoneStatusBinarySensor(AbstractStatusBinarySensor):
    def __init__(self, entity, *args, **kwargs):
        super().__init__(entity, *args, **kwargs)

        self.pai_entity_type = "zone"
        self.zone_id = entity.get("id")

    def serialize(self):
        config = super().serialize()
        prt3 = cfg.CONNECTION_TYPE == "PRT3"
        if self.property == "open":
            classes = cfg.prt3_zone_classes if prt3 else {}
            config["device_class"] = classes.get(self.zone_id, "motion")
        elif prt3 and self.property == "tamper":
            config["device_class"] = "tamper"

        if prt3 and "device_class" in config and not cfg.MQTT_HOMEASSISTANT_ENTITY_PREFIX:
            # Omit name so HA translates the class. An explicit null would
            # select the device name alone for both sensors.
            del config["name"]

        return config


class ZoneReviewSensor(AbstractEntity):
    """One retained JSON snapshot for both the problem flag and its attributes."""

    def __init__(self, device, availability_topic):
        super().__init__(device, availability_topic)
        self.hass_entity_type = "binary_sensor"
        self.pai_entity_type = "diagnostic"
        self.key = "prt3"
        self.property = "zone_reviews"

    @property
    def entity_name(self):
        return "Zones à vérifier"

    @property
    def state_topic(self):
        return f"{cfg.MQTT_BASE_TOPIC}/diagnostics/prt3/zone_reviews"

    def serialize(self):
        return dict(
            super().serialize(),
            device_class="problem",
            entity_category="diagnostic",
            value_template="{{ 'ON' if value_json.active else 'OFF' }}",
            json_attributes_topic=self.state_topic,
        )


class SystemBinarySensor(AbstractStatusBinarySensor):
    def __init__(self, key: str, property: str, device, availability_topic: str):
        super().__init__({"key": key}, property, device, availability_topic)

        self.pai_entity_type = "system"
