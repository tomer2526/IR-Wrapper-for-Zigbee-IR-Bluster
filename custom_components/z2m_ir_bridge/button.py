"""Learn button for Z2M IR Bridge receivers."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DEFAULT_LEARN_TIMEOUT, DOMAIN, SIGNAL_NEW_IR_DEVICE
from .device_registry import build_device_info

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a learn button for every IR blaster."""

    try:
        from . import ir_receiver  # noqa: F401
    except ImportError:  # No infrared receiver support, so nothing to learn into
        return

    data = hass.data[DOMAIN][entry.entry_id]
    added: set[str] = set()

    @callback
    def add_device(device: dict) -> None:
        friendly_name = device["friendly_name"]
        if friendly_name in added:
            return
        added.add(friendly_name)
        async_add_entities([Z2MIRLearnButton(hass, entry.entry_id, friendly_name, device)])

    for device in data["devices"].values():
        add_device(device)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_NEW_IR_DEVICE.format(entry.entry_id),
            add_device,
        )
    )


class Z2MIRLearnButton(ButtonEntity):
    """Start learn mode on an IR blaster."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:remote"

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        friendly_name: str,
        device: dict,
    ) -> None:
        """Initialize the button."""

        self.hass = hass
        self._entry_id = entry_id
        self._friendly_name = friendly_name
        self._attr_name = "Learn IR code"
        self._attr_unique_id = f"{DOMAIN}_{friendly_name}_learn"
        self._attr_device_info = build_device_info(friendly_name, device)

    async def async_press(self) -> None:
        """Start learning without blocking the button press."""

        receiver = (
            self.hass.data.get(DOMAIN, {})
            .get(self._entry_id, {})
            .get("receivers", {})
            .get(self._friendly_name)
        )
        if receiver is None:
            raise HomeAssistantError(
                f"No IR receiver entity exists for {self._friendly_name}"
            )
        if receiver._learner.is_learning:  # noqa: SLF001
            # A second press while learning (e.g. a double tap) is harmless.
            _LOGGER.debug("%s is already waiting for an IR code", self._friendly_name)
            return

        async def _learn() -> None:
            try:
                await receiver.async_learn(DEFAULT_LEARN_TIMEOUT)
            except HomeAssistantError as err:
                _LOGGER.warning("%s", err)

        self.hass.async_create_task(_learn(), f"{DOMAIN} learn {self._friendly_name}")
