import asyncio
import binascii
from collections import namedtuple
import hashlib
import json
import logging
import os
import typing

from paho.mqtt.client import Client, MQTTMessage

from paradox.config import config as cfg, is_valid_prt3_code
from paradox.event import Change, Event, EventLevel, Notification
from paradox.lib import ps
from paradox.lib.utils import (
    JSONByteEncoder,
    call_soon_in_main_loop,
    sanitize_key,
    set_future_result_threadsafe,
)

from .core import AbstractMQTTInterface
from .helpers import get_control_topic_prefix, state_element_topic

logger = logging.getLogger("PAI").getChild(__name__)

ParsedMessage = namedtuple("parsed_message", "topics element content")


def mqtt_handle_decorator(
    func: typing.Callable[
        ["BasicMQTTInterface", ParsedMessage],
        typing.Coroutine[None, "BasicMQTTInterface", ParsedMessage],
    ],
):
    async def try_func(*args, **kwargs):
        try:
            return await func(*args, **kwargs)
        except Exception:
            logger.exception("Exception executing MQTT function")

    def wrapper(
        self: "BasicMQTTInterface", client: Client, userdata, message: MQTTMessage
    ):
        try:
            # A command can carry a panel code, even on an error path.
            if message.retain:
                logger.warning("Ignoring retained command on %s", message.topic)
                return

            if self.alarm is None:
                logger.warning("No alarm. Ignoring command on %s", message.topic)
                return

            logger.info("message topic=%s", message.topic)
            topic = message.topic.removeprefix(cfg.MQTT_BASE_TOPIC)

            topics = topic.split("/")

            if len(topics) < 3:
                logger.warning(f"Invalid topic in mqtt message: {message.topic}")
                return

            content = message.payload.decode("utf-8").strip()

            element = None
            if len(topics) >= 4:
                element = topics[3]

            call_soon_in_main_loop(
                try_func(self, ParsedMessage(topics, element, content))
            )
        except Exception:
            logger.exception("Failed to execute command")

    return wrapper


def _extract_command_user(command):
    aux = command.split(" ")
    if len(aux) > 1:
        return aux[0], aux[1]
    else:
        return aux[0], None


class BasicMQTTInterface(AbstractMQTTInterface):
    def __init__(self, alarm):
        super().__init__(alarm)

        self.partitions = {}
        self.definitions = {}
        self.labels = {}
        self.challenges = None
        self.connected_future = (
            asyncio.Future()
        )  # TODO: do not create it, use some other
        self.labels_future = asyncio.Future()
        self.definitions_future = asyncio.Future()

        ready_future = asyncio.ensure_future(
            asyncio.gather(
                self.connected_future, self.labels_future, self.definitions_future
            )
        )
        ready_future.add_done_callback(lambda x: self._on_ready())

        ps.subscribe(self._handle_panel_labels, "labels_loaded")
        ps.subscribe(self._handle_panel_definitions, "definitions_loaded")
        ps.subscribe(self._handle_panel_change, "changes")
        ps.subscribe(self._handle_panel_event, "events")

    def on_connect(self, mqttc, userdata, connect_flags, reason_code, properties=None):
        self.subscribe_callback(
            get_control_topic_prefix("output") + "/#",
            self._mqtt_handle_output_control,
        )
        self.subscribe_callback(
            get_control_topic_prefix("door") + "/#",
            self._mqtt_handle_door_control,
        )
        self.subscribe_callback(
            get_control_topic_prefix("zone") + "/#",
            self._mqtt_handle_zone_control,
        )
        self.subscribe_callback(
            get_control_topic_prefix("partition") + "/#",
            self._mqtt_handle_partition_control,
        )
        self.subscribe_callback(
            "{}/{}/{}".format(cfg.MQTT_BASE_TOPIC, cfg.MQTT_NOTIFICATIONS_TOPIC, "+"),
            self._mqtt_handle_notifications,
        )
        self.subscribe_callback(
            "{}/{}/{}/{}".format(
                cfg.MQTT_BASE_TOPIC, cfg.MQTT_SEND_PANIC_TOPIC, "+", "+"
            ),
            self._mqtt_handle_send_panic,
        )

        if cfg.CONNECTION_TYPE == "PRT3":
            self.subscribe_callback(
                "{}/{}/{}/+".format(
                    cfg.MQTT_BASE_TOPIC,
                    cfg.MQTT_CONTROL_TOPIC,
                    cfg.MQTT_UTILITY_KEY_TOPIC,
                ),
                self._mqtt_handle_utility_key,
            )

        set_future_result_threadsafe(self.connected_future, True)

    @mqtt_handle_decorator
    async def _mqtt_handle_notifications(self, prep: ParsedMessage):
        topics = prep.topics
        try:
            level = EventLevel.from_name(topics[2].upper())
        except Exception as e:
            logger.error(e)
            return

        ps.sendNotification(
            Notification(sender=self.name, message=prep.content, level=level)
        )

    @mqtt_handle_decorator
    async def _mqtt_handle_zone_control(self, prep: ParsedMessage):
        topics, element, command = prep

        if cfg.MQTT_CHALLENGE_SECRET is not None:
            command, user = self._validate_command_with_challenge(command)
            if command is None:
                return
        else:
            command, user = _extract_command_user(command)

        message = f"Zone command: {element}={command} user: {user}"
        logger.debug(message)
        self._publish_command_status(message)

        if not await self.alarm.control_zone(element, command):
            message = "Zone command refused: {}={} user: {}".format(
                element, command, user
            )
            logger.warning(message)
        else:
            message = "Zone command accepted: {}={} user: {}".format(
                element, command, user
            )

        self._publish_command_status(message)

    @mqtt_handle_decorator
    async def _mqtt_handle_partition_control(self, prep: ParsedMessage):
        topics, element, command = prep

        if cfg.CONNECTION_TYPE == "PRT3":
            if cfg.PRT3_PROMPT_FOR_CODE:
                await self._handle_prt3_code_command(prep)
                return
            # A stale HA discovery config may still send a code after switching
            # back. Never pass that payload to legacy user parsing or status.
            if command.startswith("{"):
                logger.warning("Ignoring coded command while code entry is disabled")
                return

        if cfg.MQTT_CHALLENGE_SECRET is not None:
            command, user = self._validate_command_with_challenge(command)
            if command is None:
                return
        else:
            command, user = _extract_command_user(command)

        command = cfg.MQTT_COMMAND_ALIAS.get(command, command)

        if command.startswith("code_toggle-"):
            tokens = command.split("-")
            if len(tokens) < 2:
                logger.warning(f"Invalid token length {len(tokens)}")
                return

            if tokens[1] not in cfg.MQTT_TOGGLE_CODES:
                logger.warning(f"Invalid toggle code {tokens[1]}")
                return

            if element.lower() == "all":
                command = "arm"

                for k, _ in self.partitions.items():
                    # If "all" and a single partition is armed, default is
                    # to disarm
                    for k1, v1 in self.partitions[k].items():
                        if (
                            k1 == "arm" or k1 == "exit_delay" or k1 == "entry_delay"
                        ) and v1:
                            command = "disarm"
                            break

                    if command == "disarm":
                        break

            elif element in self.partitions:
                if (
                    "arm" in self.partitions[element]
                    and self.partitions[element]["arm"]
                ) or (
                    "exit_delay" in self.partitions[element]
                    and self.partitions[element]["exit_delay"]
                ):
                    command = "disarm"
                else:
                    command = "arm"
            else:
                logger.warning(f"Element {element} not found")
                return

            ps.sendNotification(
                Notification(
                    sender="mqtt",
                    message="Command by {}: {}".format(
                        cfg.MQTT_TOGGLE_CODES[tokens[1]], command
                    ),
                    level=EventLevel.INFO,
                )
            )

        await self._execute_partition_command(element, command, user)

    async def _handle_prt3_code_command(self, prep: ParsedMessage):
        """Only accept the JSON generated by the numeric HA keypad."""
        try:
            data = json.loads(prep.content)
        except (ValueError, RecursionError):
            logger.warning("Invalid PRT3 partition command")
            return

        if (
            len(prep.topics) != 4
            or prep.element in (None, "", "all", "0")
            or not isinstance(data, dict)
            or data.keys() != {"action", "code"}
            or data["action"] not in ("arm", "arm_stay", "arm_sleep", "disarm")
            or not is_valid_prt3_code(data["code"])
        ):
            logger.warning("Expected one PRT3 partition, an action and a numeric code")
            return

        await self._execute_partition_command(
            prep.element, data["action"], user_code=data["code"]
        )

    async def _execute_partition_command(self, element, command, user=None, *, user_code=None):
        # The panel reports its user separately. Preserve the existing MQTT
        # status format without adding any panel names to retained messages.
        target = f"{element}={command}"
        status_target = f"{target} user: {user}"
        log_target = (
            target if cfg.CONNECTION_TYPE == "PRT3" and user is None else status_target
        )
        logger.info("Partition command: %s", log_target)
        self._publish_command_status(f"Partition command: {status_target}")

        if user_code is None:
            accepted = await self.alarm.control_partition(element, command)
        else:
            accepted = await self.alarm.control_partition(
                element, command, user_code=user_code
            )

        if accepted:
            status = "accepted"
        else:
            status = "unconfirmed" if accepted is None else "refused"
            logger.warning("Partition command %s: %s", status, log_target)
        self._publish_command_status(f"Partition command {status}: {status_target}")

    @mqtt_handle_decorator
    async def _mqtt_handle_output_control(self, prep: ParsedMessage):
        topics, element, command = prep

        if cfg.MQTT_CHALLENGE_SECRET is not None:
            command, user = self._validate_command_with_challenge(command)

            if command is None:
                return
        else:
            command, user = _extract_command_user(command)

        message = f"Output command: {element}={command} user: {user}"
        logger.debug(message)
        self._publish_command_status(message)

        if not await self.alarm.control_output(element, command):
            message = "Output command refused: {}={} user: {}".format(
                element, command, user
            )
            logger.warning(message)
        else:
            message = "Output command accepted: {}={} user: {}".format(
                element, command, user
            )

        self._publish_command_status(message)

    @mqtt_handle_decorator
    async def _mqtt_handle_send_panic(self, prep: ParsedMessage):
        topics, partition, userid = prep

        panic_type = topics[2]

        if cfg.MQTT_CHALLENGE_SECRET is not None:
            userid, user = self._validate_command_with_challenge(userid)

            if userid is None:
                return
        else:
            userid, user = _extract_command_user(userid)

        message = (
            "Send panic command: partition: {}, userid: {}, user: {}, type: {}".format(
                partition, userid, user, panic_type
            )
        )
        logger.debug(message)
        self._publish_command_status(message)

        if not await self.alarm.send_panic(partition, panic_type, userid):
            message = (
                "Send panic command refused: {}, userid: {}, user: {}, type: {}".format(
                    partition, userid, user, panic_type
                )
            )

            logger.warning(message)
        else:
            message = "Send panic command accepted: {}, userid: {}, user: {}, type: {}".format(
                partition, userid, user, panic_type
            )

        self._publish_command_status(message)

    @mqtt_handle_decorator
    async def _mqtt_handle_door_control(self, prep: ParsedMessage):
        topics, element, command = prep

        if cfg.MQTT_CHALLENGE_SECRET is not None:
            command, user = self._validate_command_with_challenge(command)

            if command is None:
                return
        else:
            command, user = _extract_command_user(command)

        message = f"Door command: {element}={command} user="

        logger.debug(message)
        self._publish_command_status(message)

        if not await self.alarm.control_door(element, command):
            message = "Door command refused: {}={} user: {}".format(
                element, command, user
            )
            logger.warning(message)
        else:
            message = "Door command accepted: {}={} user: {}".format(
                element, command, user
            )

        self._publish_command_status(message)

    @mqtt_handle_decorator
    async def _mqtt_handle_utility_key(self, prep: ParsedMessage):
        """PRT3-only: trigger a utility key (UK{nnn}). Payload is ignored."""
        topics = prep.topics
        if len(topics) < 4:
            logger.warning("PRT3 utility key: malformed topic %r", topics)
            return
        try:
            key = int(topics[3])
        except (ValueError, TypeError):
            logger.warning("PRT3 utility key: invalid key number %r", topics[3])
            return

        message = f"Utility key command: key={key}"
        logger.info(message)
        self._publish_command_status(message)

        if not await self.alarm.control_utility_key(key):
            message = f"Utility key command refused: key={key}"
            logger.warning(message)
        else:
            message = f"Utility key command accepted: key={key}"

        self._publish_command_status(message)

    def _handle_panel_event(self, event: Event):
        """
        Handle Live Event

        :param raw: object with properties (can have byte properties)
        :return:
        """

        if cfg.MQTT_PUBLISH_RAW_EVENTS:
            self.publish(
                "{}/{}/{}".format(
                    cfg.MQTT_BASE_TOPIC, cfg.MQTT_EVENTS_TOPIC, cfg.MQTT_RAW_TOPIC
                ),
                json.dumps(
                    event.props,
                    ensure_ascii=False,
                    cls=JSONByteEncoder,
                    default=str,
                    sort_keys=True,
                ),
                0,
                cfg.MQTT_RETAIN,
            )

    def _handle_panel_labels(self, data: dict):
        self.labels = data

        if not self.labels_future.done():
            self.labels_future.set_result(data)

    def _handle_panel_definitions(self, data: dict):
        self.definitions = data

        if not self.definitions_future.done():
            self.definitions_future.set_result(data)

    def _handle_panel_change(self, change: Change):
        attribute = change.property
        label = change.key
        value = change.new_value
        element_type = change.type

        """Handle Property Change"""
        if label not in self.partitions:
            self.partitions[label] = dict()

        self.partitions[label][attribute] = value
        self._publish(
            f"{cfg.MQTT_BASE_TOPIC}/{cfg.MQTT_STATES_TOPIC}",
            element_type,
            label,
            attribute,
            value,
        )

    def _publish(
        self,
        base: str,
        element_type: str,
        label: str,
        attribute: str,
        value: [str, int, bool],
    ):
        element_topic = state_element_topic(element_type)
        if element_type == "zone" and cfg.CONNECTION_TYPE == "PRT3":
            # A status/event may arrive before the first label reply.
            label = str(label).zfill(3)

        if isinstance(value, dict):
            # This is fragile...
            if "/" in attribute and not attribute.startswith("/"):
                attribute = f"/{attribute}"

            for attr_name, attr_value in value.items():
                label_tp = f"{attribute}/{attr_name}"
                self._publish(base, element_type, label, label_tp, attr_value)
            return

        if cfg.MQTT_USE_NUMERIC_STATES:
            try:
                publish_value = int(value)
            except (TypeError, ValueError):
                logger.debug("Conversion int(%s) failed, use original value", value)
                publish_value = value
        else:
            publish_value = value

        self.publish(
            f"{base}/{element_topic}/{sanitize_key(label)}/{attribute}",
            f"{publish_value}",
            qos=cfg.MQTT_QOS,
            retain=cfg.MQTT_RETAIN,
        )

    def _on_ready(self):
        if cfg.MQTT_PUBLISH_DEFINITIONS:
            for element_type in self.definitions:  # zones, partitions
                labels = self.labels[element_type]
                definitions = self.definitions[element_type]
                for i in definitions:  # numeric index
                    if i not in labels:
                        continue

                    definition = {**(definitions[i]), "id": i}
                    for attribute in definition:  # attribute
                        if element_type == "user" and attribute == "code":
                            continue
                        self._publish(
                            f"{cfg.MQTT_BASE_TOPIC}/{cfg.MQTT_DEFINITION_TOPIC}",
                            element_type,
                            labels[i]["key"],
                            attribute,
                            definition[attribute],
                        )

        if (
            cfg.MQTT_DASH_PUBLISH
            and len(list(self.labels.get("partition", {}).keys())) >= 2
        ):
            self._publish_dash(cfg.MQTT_DASH_TEMPLATE, self.labels.get("partition", {}))

        if cfg.MQTT_CHALLENGE_SECRET:
            logger.info("MQTT Commands authentication enabled")
            self._refresh_challenge()

    def _publish_dash(self, fname, partitions):
        # TODO: move to a separate component
        if len(list(partitions.keys())) < 2:
            return

        if os.path.exists(fname):
            with open(fname) as f:
                data = f.read()

                for k in partitions.keys():
                    data = data.replace(f"__PARTITION{k}__", partitions[k]["label"])

                self.publish(cfg.MQTT_DASH_TOPIC, data, 2, True)
                logger.info(f"MQTT Dash panel published to {cfg.MQTT_DASH_TOPIC}")
        else:
            logger.warning(f"MQTT DASH Template not found: {fname}")

    def _refresh_challenge(self):
        self.challenge = binascii.hexlify(os.urandom(16)).decode("utf-8")
        self.publish(
            f"{cfg.MQTT_BASE_TOPIC}/{cfg.MQTT_STATES_TOPIC}/{cfg.MQTT_CHALLENGE_TOPIC}",
            self.challenge,
            2,
            True,
        )

    def _validate_command_with_challenge(self, command):
        aux = command.strip().split(" ")

        challenge = self.challenge
        self._refresh_challenge()

        if challenge is None:
            logger.warning("No challenge set")
            return None, None

        if len(aux) != 2 and len(aux) != 3:
            logger.warning("Invalid command format. Authentication code required")
            return None, None

        user = None
        response = None

        if isinstance(cfg.MQTT_CHALLENGE_SECRET, dict):
            if aux[1] in cfg.MQTT_CHALLENGE_SECRET and len(aux) == 3:
                secret = cfg.MQTT_CHALLENGE_SECRET[aux[1]]
                user = aux[1]
                response = aux[2]
        elif isinstance(cfg.MQTT_CHALLENGE_SECRET, str):
            secret = cfg.MQTT_CHALLENGE_SECRET
            response = aux[1]
        else:
            logger.error(
                f"Authentication failed. Invalid setting MQTT_CHALLENGE_SECRET of type {type(cfg.MQTT_CHALLENGE_SECRET)}"
            )
            return None, None

        h = hashlib.new("SHA1")
        i = cfg.MQTT_CHALLENGE_ROUNDS
        text = f"{challenge}{secret}".encode()

        while i > 0:
            h.update(text)
            i -= 1

        if response == h.hexdigest():
            message = f"Authentication success. user: {user}"
            ret = aux[0]  # Pass the command
        else:
            message = f"Authentication failed. user: {user}"
            ret = None
            user = None  # Clear user

        self._publish_command_status(message)
        logger.info(message)
        return ret, user
