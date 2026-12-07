"""Infrared platform for Z2M IR Bridge."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_BASE_TOPIC, DEFAULT_BASE_TOPIC, DOMAIN, SIGNAL_NEW_IR_DEVICE
from .ir_entity import Z2MInfraredEntity
from .learn import IRLearner

_LOGGER = logging.getLogger(__name__)

try:
    from .ir_receiver import Z2MInfraredReceiverEntity
except ImportError:  # Home Assistant without infrared receiver support
    Z2MInfraredReceiverEntity = None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up discovered Zigbee2MQTT IR entities."""

    data = hass.data[DOMAIN][entry.entry_id]
    receivers = data.setdefault("receivers", {})
    added: set[str] = set()

    if Z2MInfraredReceiverEntity is None:
        _LOGGER.warning(
            "This Home Assistant version has no infrared receiver support; "
            "IR receiver entities will not be created"
        )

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
        entities = [
            Z2MInfraredEntity(
                hass,
                friendly_name,
                base_topic,
                device,
            )
        ]
        if Z2MInfraredReceiverEntity is not None:
            receiver = Z2MInfraredReceiverEntity(
                hass,
                friendly_name,
                IRLearner(hass, friendly_name, base_topic, device),
                device,
            )
            receivers[friendly_name] = receiver
            entities.append(receiver)
        async_add_entities(entities)

    for device in data["devices"].values():
        add_device(device)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_NEW_IR_DEVICE.format(entry.entry_id),
            add_device,
        )
    )
