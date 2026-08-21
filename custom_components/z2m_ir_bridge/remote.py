"""Remote platform for Z2M IR Bridge.

Exposes each IR device as a standard Home Assistant `remote` entity so
stock integrations that only know how to call the generic
`remote.send_command` service against a Broadlink-style device (e.g.
SmartIR's Broadlink controller) can drive it without any modification.
Incoming Broadlink-format commands are transparently translated to the
Tuya format the physical blaster expects.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from homeassistant.components.remote import RemoteEntity
from homeassistant.components.mqtt import DOMAIN as MQTT_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .const import (
    ATTR_BACKEND,
    ATTR_ZHA_CLUSTER_ID,
    ATTR_ZHA_COMMAND,
    ATTR_ZHA_ENDPOINT_ID,
    ATTR_ZHA_IEEE,
    BACKEND_Z2M,
    BACKEND_ZHA,
    CONF_BASE_TOPIC,
    DEFAULT_BASE_TOPIC,
    DEFAULT_ZHA_CLUSTER_ID,
    DEFAULT_ZHA_COMMAND,
    DEFAULT_ZHA_ENDPOINT_ID,
    DOMAIN,
    SIGNAL_NEW_IR_DEVICE,
)
from .mqtt_helpers import broadlink_b64_to_tuya, build_payload, build_topic

_LOGGER = logging.getLogger(__name__)


class Z2MIRBridgeRemote(RemoteEntity):
    """A `remote` entity backed by a Zigbee2MQTT/ZHA IR device."""

    _attr_has_entity_name = True
    _attr_is_on = True  # the blaster has no meaningful on/off state

    def __init__(
        self,
        hass: HomeAssistant,
        friendly_name: str,
        base_topic: str = DEFAULT_BASE_TOPIC,
        device: dict[str, Any] | None = None,
    ) -> None:
        """Initialize the entity."""

        self.hass = hass
        self._friendly_name = friendly_name
        self._base_topic = base_topic
        self._device = device or {}

        self._attr_name = "Remote"
        self._attr_unique_id = f"{DOMAIN}_{friendly_name}_remote"
        # Deterministic entity_id so it can be referenced from config
        # (e.g. a SmartIR `controller_data`) before the entity is ever created.
        self.entity_id = f"remote.{slugify(friendly_name)}_ir_bridge"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, friendly_name)},
            "name": friendly_name,
        }

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send commands, translating Broadlink-format codes as needed."""

        num_repeats = int(kwargs.get("num_repeats", 1))

        for _command in command:
            code = _command[4:] if _command.startswith("b64:") else _command
            tuya_code = broadlink_b64_to_tuya(code)

            for _ in range(max(1, num_repeats)):
                if self._device.get(ATTR_BACKEND, BACKEND_Z2M) == BACKEND_ZHA:
                    await self._async_send_zha(tuya_code)
                else:
                    await self._async_send_z2m(tuya_code)

    async def _async_send_zha(self, tuya_code: str) -> None:
        """Send an already Tuya-encoded command through ZHA."""

        service_data = {
            "cluster_type": "in",
            "ieee": self._device[ATTR_ZHA_IEEE],
            "endpoint_id": int(
                self._device.get(ATTR_ZHA_ENDPOINT_ID, DEFAULT_ZHA_ENDPOINT_ID)
            ),
            "command": int(self._device.get(ATTR_ZHA_COMMAND, DEFAULT_ZHA_COMMAND)),
            "params": {"code": tuya_code},
            "command_type": "server",
            "cluster_id": int(
                self._device.get(ATTR_ZHA_CLUSTER_ID, DEFAULT_ZHA_CLUSTER_ID)
            ),
        }
        await self.hass.services.async_call(
            "zha", "issue_zigbee_cluster_command", service_data, blocking=True
        )

    async def _async_send_z2m(self, tuya_code: str) -> None:
        """Send an already Tuya-encoded command through Zigbee2MQTT."""

        topic = build_topic(self._friendly_name, base_topic=self._base_topic)
        payload = build_payload(tuya_code)
        await self.hass.services.async_call(
            MQTT_DOMAIN,
            "publish",
            {"topic": topic, "payload": payload},
            blocking=True,
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up discovered IR devices as `remote` entities."""

    data = hass.data[DOMAIN][entry.entry_id]
    added: set[str] = set()

    @callback
    def add_device(device: dict) -> None:
        friendly_name = device["friendly_name"]
        if friendly_name in added:
            return

        base_topic = data.get(
            "base_topic",
            entry.data.get(CONF_BASE_TOPIC, DEFAULT_BASE_TOPIC),
        )
        added.add(friendly_name)
        async_add_entities(
            [Z2MIRBridgeRemote(hass, friendly_name, base_topic, device)]
        )

    for device in data["devices"].values():
        add_device(device)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_NEW_IR_DEVICE.format(entry.entry_id),
            add_device,
        )
    )
