from paradox.config import config as cfg
from paradox.interfaces.mqtt.entities.device import Device
from paradox.interfaces.mqtt.helpers import (
    get_control_topic_prefix,
    get_state_topic_prefix,
)


def to_label(txt):
    return txt.replace("_", " ").title()


class AbstractEntity:
    def __init__(self, device: Device, availability_topic):
        self.availability_topic = availability_topic
        self.device = device

        self.pai_entity_type: str = None
        self.hass_entity_type: str = None

        self.key: str = None
        self.property: str = None
        self.label: str = None
        self.zone_id = None

    @property
    def prt3_zone_number(self):
        if (
            self.pai_entity_type == "zone"
            and cfg.CONNECTION_TYPE == "PRT3"
            and type(self.zone_id) is int
            and 1 <= self.zone_id <= 192
        ):
            return f"{self.zone_id:03d}"
        return None

    @property
    def entity_id(self):
        if self.prt3_zone_number:
            return f"prt3_zone_{self.prt3_zone_number}_{self.property}"
        return f"{self.pai_entity_type}_{self.key.lower()}_{self.property}"

    @property
    def entity_name(self):
        label = self.label or to_label(self.key)

        return f"{self.pai_entity_type.title()} {label} {to_label(self.property)}"

    @property
    def configuration_topic(self):
        return "/".join(
            [
                cfg.MQTT_HOMEASSISTANT_DISCOVERY_PREFIX,
                self.hass_entity_type,
                self.device.serial_number,
                self.entity_id,
                "config",
            ]
        )

    def _hass_device(self):
        """Device block for the discovery payload.

        Zones get their own device, linked to the panel with ``via_device`` so
        Home Assistant nests them underneath it. Without this every zone sensor,
        binary sensor and bypass switch lands on the panel device, which on a
        large system is a flat list of hundreds of entities.

        PRT3 has its own namespace so numeric labels from older releases
        cannot bind the wrong device to a newly numbered zone.
        """
        if self.pai_entity_type != "zone":
            return self.device

        device = dict(
            identifiers=[f"Paradox_{self.device.serial_number}_zone_{self.key}"],
            name=self.label or to_label(self.key),
            manufacturer="Paradox",
            model="Zone",
            via_device=self.device.serialize()["identifiers"][0],
        )
        if number := self.prt3_zone_number:
            device["model_id"] = number
            device["identifiers"] = [f"Paradox_{self.device.serial_number}_prt3_zone_{number}"]
            device["name"] = self.label or f"Zone {number} · Sans nom"
        return device

    def serialize(self):
        prefix = cfg.MQTT_HOMEASSISTANT_ENTITY_PREFIX.format_map(
            {
                "serial_number": self.device.serial_number,
                "model": self.device.model,
            }
        )
        return dict(
            availability_topic=self.availability_topic,
            device=self._hass_device(),
            name=prefix + f"{self.entity_name}",
            unique_id=f"paradox_{self.device.serial_number}_{self.entity_id}",
            state_topic=self.state_topic,
        )

    @property
    def command_topic(self):
        prefix = get_control_topic_prefix(self.pai_entity_type)
        return f"{prefix}/{self.key}"

    @property
    def state_topic(self):
        prefix = get_state_topic_prefix(self.pai_entity_type)
        return f"{prefix}/{self.prt3_zone_number or self.key}/{self.property}"


class AbstractControllableEntity(AbstractEntity):
    def serialize(self):
        config = super().serialize()
        config.update(dict(command_topic=self.command_topic))
        return config
