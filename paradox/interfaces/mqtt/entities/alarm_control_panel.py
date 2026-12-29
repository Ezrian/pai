from paradox.config import config as cfg
from paradox.interfaces.mqtt.entities.abstract_entity import AbstractControllableEntity
from paradox.interfaces.mqtt.entities.device import Device
from paradox.lib.utils import sanitize_key


class AlarmControlPanel(AbstractControllableEntity):
    def __init__(
        self, partition: dict, device: Device, availability_topic: str, code: str = None
    ):
        super().__init__(device, availability_topic)

        self.key = sanitize_key(partition["key"])
        self.label = partition["label"]
        self.property = "current_state"

        self.hass_entity_type = "alarm_control_panel"
        self.pai_entity_type = "partition"

        self.code = code

    def serialize(self):
        config = super().serialize()
        config.update(
            dict(
                payload_disarm="disarm",
                payload_arm_home="arm_stay",
                payload_arm_away="arm",
                payload_arm_night="arm_sleep",
            )
        )
        if cfg.CONNECTION_TYPE == "PRT3" and cfg.PRT3_PROMPT_FOR_CODE:
            config.update(
                code="REMOTE_CODE",
                code_arm_required=True,
                code_disarm_required=True,
                code_trigger_required=False,
                supported_features=["arm_away", "arm_home", "arm_night"],
                command_template='{{ {"action": action, "code": code} | to_json }}',
                retain=False,
            )
        elif self.code is not None:
            config["code"] = self.code
        else:
            config.update(
                dict(
                    code_arm_required=False,
                    code_disarm_required=False,
                    code_trigger_required=False,
                )
            )
        return config

    @property
    def entity_id(self):
        return f"{self.pai_entity_type}_{self.key.lower()}"

    @property
    def entity_name(self):
        return f"{self.pai_entity_type.title()} {self.label}"
