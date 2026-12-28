from paradox.config import config as cfg
from paradox.interfaces.mqtt.entities.abstract_entity import AbstractEntity
from paradox.lib.utils import sanitize_key


class PAIStatusSensor(AbstractEntity):
    def __init__(self, run_status_topic, device, availability_topic):
        super().__init__(device, availability_topic)

        self.hass_entity_type = "sensor"

        self.run_status_topic = run_status_topic

    def serialize(self):
        config = super().serialize()

        del config["availability_topic"]

        return config

    @property
    def state_topic(self):
        return self.run_status_topic

    @property
    def entity_id(self):
        return "pai_status"

    @property
    def entity_name(self):
        return "PAI Status"


class PRT3DiagnosticSensor(AbstractEntity):
    metrics = {
        "uptime": ("Connection uptime", "duration"),
        "last_communication": ("Last communication", "timestamp"),
        "reconnections": ("Reconnections", None),
        "failed_reads": ("Failed reads", None),
        "invalid_frames": ("Invalid frames", None),
        "poll_duration": ("Last poll duration", "duration"),
    }

    def __init__(self, metric, device, availability_topic):
        super().__init__(device, availability_topic)
        self.hass_entity_type = "sensor"
        self.pai_entity_type = "diagnostic"
        self.key = "prt3"
        self.property = metric

    @staticmethod
    def topic():
        return f"{cfg.MQTT_BASE_TOPIC}/diagnostics/prt3"

    @property
    def state_topic(self):
        return self.topic()

    @property
    def entity_name(self):
        return self.metrics[self.property][0]

    def serialize(self):
        config = super().serialize()
        config["entity_category"] = "diagnostic"
        config["value_template"] = "{{ value_json." + self.property + " }}"
        device_class = self.metrics[self.property][1]
        if device_class:
            config["device_class"] = device_class
        if device_class == "duration":
            config["unit_of_measurement"] = "s"
        return config


class ZoneNumericSensor(AbstractEntity):
    def __init__(self, entity, property, device, availability_topic):
        super().__init__(device, availability_topic)

        self.property = property
        self.label = entity.get("label", entity["key"].replace("_", " "))

        self.key = sanitize_key(entity["key"])

        self.pai_entity_type = "zone"
        self.hass_entity_type = "sensor"


class SystemStatusSensor(AbstractEntity):
    def __init__(self, key, property, device, availability_topic):
        super().__init__(device, availability_topic)

        self.property = property
        self.label = key.replace("_", " ").title()

        self.key = sanitize_key(key)

        self.pai_entity_type = "system"
        self.hass_entity_type = "sensor"

    def serialize(self):
        config = super().serialize()
        if self.key == "power":
            config["unit_of_measurement"] = "V"

        return config
