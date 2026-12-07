"""Infrared receiver entity for Zigbee IR blasters (learn mode)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.infrared import (
    InfraredReceivedSignal,
    InfraredReceiverEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import ATTR_LAST_CODE, DOMAIN, EVENT_IR_RECEIVED
from .device_registry import build_device_info
from .ir_codes import InvalidIRCode, decode_tuya_ir
from .learn import IRLearner

_LOGGER = logging.getLogger(__name__)


class Z2MInfraredReceiverEntity(InfraredReceiverEntity):
    """A Home Assistant infrared receiver backed by a blaster's learn mode."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({ATTR_LAST_CODE})

    def __init__(
        self,
        hass: HomeAssistant,
        friendly_name: str,
        learner: IRLearner,
        device: dict[str, Any],
    ) -> None:
        """Initialize the entity."""

        self.hass = hass
        self._friendly_name = friendly_name
        self._learner = learner
        self._last_code: str | None = None
        self._last_learned: str | None = None

        self._attr_name = "IR receiver"
        self._attr_unique_id = f"{DOMAIN}_{friendly_name}_receiver"
        self._attr_device_info = build_device_info(friendly_name, device)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the last learned code so it can be reused with send_code."""

        return {
            ATTR_LAST_CODE: self._last_code,
            "last_learned": self._last_learned,
            "learning": self._learner.is_learning,
        }

    async def async_added_to_hass(self) -> None:
        """Start tracking the blaster."""

        await super().async_added_to_hass()
        await self._learner.async_start()
        self.async_on_remove(self._learner.async_stop)

    async def async_learn(self, timeout: float) -> dict[str, Any]:
        """Learn one code and deliver it to Home Assistant."""

        self.async_write_ha_state()
        try:
            code = await self._learner.async_learn(timeout)
        finally:
            self.async_write_ha_state()

        try:
            timings = decode_tuya_ir(code)
        except InvalidIRCode as err:
            raise HomeAssistantError(
                f"{self._friendly_name} returned an IR code that could not be decoded: {err}"
            ) from err

        self._last_code = code
        self._last_learned = dt_util.utcnow().isoformat(timespec="milliseconds")
        _LOGGER.debug(
            "Learned IR code on %s with %d timings", self._friendly_name, len(timings)
        )

        # Hand the signal to any infrared consumers. The base class only
        # updates its own state when a consumer recognizes the signal.
        self._handle_received_signal(InfraredReceivedSignal(timings=timings))
        self.hass.bus.async_fire(
            EVENT_IR_RECEIVED,
            {
                "entity_id": self.entity_id,
                "friendly_name": self._friendly_name,
                "code": code,
                "timings": timings,
            },
        )
        self.async_write_ha_state()
        return {"code": code, "timings": timings}
