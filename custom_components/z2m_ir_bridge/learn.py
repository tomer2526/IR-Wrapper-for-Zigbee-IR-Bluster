"""Put a Zigbee IR blaster into learn mode and wait for the captured code.

The Tuya/Zosung blasters (ZS06, TS1201 and similar) cannot listen all the time.
They only capture a code after being told to learn, and then only one press.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.mqtt import DOMAIN as MQTT_DOMAIN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import (
    ATTR_BACKEND,
    ATTR_ZHA_CLUSTER_ID,
    ATTR_ZHA_ENDPOINT_ID,
    ATTR_ZHA_IEEE,
    BACKEND_Z2M,
    BACKEND_ZHA,
    DEFAULT_ZHA_CLUSTER_ID,
    DEFAULT_ZHA_ENDPOINT_ID,
    Z2M_LEARN_KEY,
    Z2M_LEARNED_KEY,
    ZHA_LEARN_COMMAND,
    ZHA_LEARN_POLL_INTERVAL,
)
from .mqtt_helpers import build_topic

_LOGGER = logging.getLogger(__name__)


class IRLearner:
    """Run one learn session at a time for a single IR blaster."""

    def __init__(
        self,
        hass: HomeAssistant,
        friendly_name: str,
        base_topic: str,
        device: dict[str, Any],
    ) -> None:
        """Initialize the learner."""

        self.hass = hass
        self._friendly_name = friendly_name
        self._base_topic = base_topic
        self._device = device
        self._lock = asyncio.Lock()
        self._z2m_last_code: str | None = None
        self._z2m_future: asyncio.Future[str] | None = None
        self._z2m_baseline: str | None = None
        self._unsub_state = None

    @property
    def backend(self) -> str:
        """Return the backend used by this blaster."""

        return self._device.get(ATTR_BACKEND, BACKEND_Z2M)

    @property
    def is_learning(self) -> bool:
        """Return True while a learn session is running."""

        return self._lock.locked()

    async def async_start(self) -> None:
        """Start tracking the device so a learned code can be noticed."""

        if self.backend != BACKEND_Z2M or self._unsub_state is not None:
            return

        state_topic = f"{self._base_topic}/{self._friendly_name}"
        self._unsub_state = await mqtt.async_subscribe(
            self.hass, state_topic, self._handle_z2m_state, 0
        )

    @callback
    def async_stop(self) -> None:
        """Stop tracking the device."""

        if self._unsub_state is not None:
            self._unsub_state()
            self._unsub_state = None
        if self._z2m_future is not None and not self._z2m_future.done():
            self._z2m_future.cancel()

    async def async_learn(self, timeout: float) -> str:
        """Put the blaster in learn mode and return the captured Tuya code."""

        if self._lock.locked():
            raise HomeAssistantError(
                f"{self._friendly_name} is already waiting for an IR code"
            )

        async with self._lock:
            if self.backend == BACKEND_ZHA:
                return await self._async_learn_zha(timeout)
            return await self._async_learn_z2m(timeout)

    # Zigbee2MQTT ---------------------------------------------------------

    @callback
    def _handle_z2m_state(self, message) -> None:
        """Track learned_ir_code from the Zigbee2MQTT device state topic."""

        try:
            payload = json.loads(message.payload)
        except (TypeError, ValueError):
            return
        if not isinstance(payload, dict):
            return

        code = payload.get(Z2M_LEARNED_KEY)
        if not isinstance(code, str) or not code:
            return

        self._z2m_last_code = code
        future = self._z2m_future
        if future is not None and not future.done() and code != self._z2m_baseline:
            future.set_result(code)

    async def _async_learn_z2m(self, timeout: float) -> str:
        """Learn a code through Zigbee2MQTT."""

        await self.async_start()
        self._z2m_baseline = self._z2m_last_code
        self._z2m_future = self.hass.loop.create_future()
        topic = build_topic(self._friendly_name, base_topic=self._base_topic)

        await self._async_publish_z2m(topic, {Z2M_LEARN_KEY: "ON"})
        try:
            async with asyncio.timeout(timeout):
                return await self._z2m_future
        except TimeoutError as err:
            await self._async_publish_z2m(topic, {Z2M_LEARN_KEY: "OFF"})
            raise HomeAssistantError(
                f"No IR code received by {self._friendly_name} within {timeout:g} seconds"
            ) from err
        finally:
            self._z2m_future = None

    async def _async_publish_z2m(self, topic: str, payload: dict[str, Any]) -> None:
        await self.hass.services.async_call(
            MQTT_DOMAIN,
            "publish",
            {"topic": topic, "payload": json.dumps(payload)},
            blocking=True,
        )

    # ZHA -----------------------------------------------------------------

    def _zigpy_device(self) -> Any:
        """Return the zigpy device for this blaster from ZHA.

        This reaches into ZHA's runtime objects because the ZHA quirk keeps the
        learned code on the device and does not announce it with an event.
        """

        ieee = str(self._device.get(ATTR_ZHA_IEEE, "")).lower()
        try:
            from homeassistant.components.zha.helpers import get_zha_gateway

            gateway = get_zha_gateway(self.hass)
        except Exception as err:  # noqa: BLE001 - ZHA internals vary by release
            raise HomeAssistantError(f"ZHA is not ready: {err}") from err

        for device_ieee, zha_device in gateway.devices.items():
            if str(device_ieee).lower() == ieee:
                return getattr(zha_device, "device", zha_device)

        raise HomeAssistantError(f"ZHA device {ieee} was not found")

    async def _async_learn_zha(self, timeout: float) -> str:
        """Learn a code through ZHA and the Zosung quirk."""

        zigpy_device = self._zigpy_device()
        if not hasattr(zigpy_device, "last_learned_ir_code"):
            raise HomeAssistantError(
                f"{self._friendly_name} is not using the ZHA quirk for Tuya IR "
                "blasters, so learned codes cannot be read"
            )

        # Clear the old value so the same button can be learned twice.
        zigpy_device.last_learned_ir_code = ""
        await self._async_zha_learn_mode(True)

        try:
            async with asyncio.timeout(timeout):
                while True:
                    await asyncio.sleep(ZHA_LEARN_POLL_INTERVAL)
                    code = getattr(zigpy_device, "last_learned_ir_code", "")
                    if code:
                        return str(code)
        except TimeoutError as err:
            try:
                await self._async_zha_learn_mode(False)
            except HomeAssistantError:
                _LOGGER.debug("Could not take %s out of learn mode", self._friendly_name)
            raise HomeAssistantError(
                f"No IR code received by {self._friendly_name} within {timeout:g} seconds"
            ) from err

    async def _async_zha_learn_mode(self, on: bool) -> None:
        await self.hass.services.async_call(
            "zha",
            "issue_zigbee_cluster_command",
            {
                "ieee": self._device[ATTR_ZHA_IEEE],
                "endpoint_id": int(
                    self._device.get(ATTR_ZHA_ENDPOINT_ID, DEFAULT_ZHA_ENDPOINT_ID)
                ),
                "cluster_id": int(
                    self._device.get(ATTR_ZHA_CLUSTER_ID, DEFAULT_ZHA_CLUSTER_ID)
                ),
                "cluster_type": "in",
                "command": ZHA_LEARN_COMMAND,
                "command_type": "server",
                "params": {"on_off": on},
            },
            blocking=True,
        )
