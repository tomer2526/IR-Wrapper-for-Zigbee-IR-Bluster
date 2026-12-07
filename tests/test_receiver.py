"""Tests for the IR receiver entity, learn service and learn button."""

from __future__ import annotations

import asyncio
import json
import logging
import types
from typing import Any

import pytest
from homeassistant.const import CONF_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_mqtt_message,
)

from custom_components.z2m_ir_bridge.const import (
    CONF_ENABLE_AUTO,
    CONF_ENABLE_Z2M,
    CONF_ZHA_DEVICES,
    DOMAIN,
    EVENT_IR_RECEIVED,
)
from custom_components.z2m_ir_bridge.ir_codes import decode_tuya_ir
from custom_components.z2m_ir_bridge.mqtt_helpers import encode_tuya_ir

IEEE = "40:38:02:ff:fe:ef:4b:8f"
TIMINGS = [9000, 4500, 560, 560, 560, 1690, 560]
CODE = encode_tuya_ir(TIMINGS)


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll the fake ZHA device quickly."""

    monkeypatch.setattr(
        "custom_components.z2m_ir_bridge.learn.ZHA_LEARN_POLL_INTERVAL", 0.01
    )


class FakeZigpyDevice:
    """Stands in for the zigpy device carrying the Zosung quirk."""

    last_learned_ir_code = "stale"


@pytest.fixture
def zha_device(monkeypatch: pytest.MonkeyPatch) -> FakeZigpyDevice:
    """Provide a fake ZHA gateway holding one IR blaster."""

    device = FakeZigpyDevice()
    gateway = types.SimpleNamespace(
        devices={IEEE.upper(): types.SimpleNamespace(device=device)}
    )
    module = types.ModuleType("homeassistant.components.zha.helpers")
    module.get_zha_gateway = lambda hass: gateway
    monkeypatch.setitem(
        __import__("sys").modules, "homeassistant.components.zha.helpers", module
    )
    return device


def _register_zha_service(
    hass: HomeAssistant, device: FakeZigpyDevice, learned: str | None
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def handler(call: ServiceCall) -> None:
        calls.append(dict(call.data))
        if call.data["command"] == 1 and call.data["params"]["on_off"] and learned:

            async def deliver() -> None:
                await asyncio.sleep(0.03)
                device.last_learned_ir_code = learned

            hass.async_create_task(deliver())

    hass.services.async_register("zha", "issue_zigbee_cluster_command", handler)
    return calls


async def _setup_zha(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ENABLE_AUTO: True,
            CONF_ENABLE_Z2M: False,
            CONF_ZHA_DEVICES: f"blaster 1 ir|{IEEE}",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities_created_without_deprecation(
    hass: HomeAssistant, mqtt_mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Emitter, receiver and learn button are created; no deprecated class used."""

    caplog.set_level(logging.WARNING)
    await _setup_zha(hass)

    registry = er.async_get(hass)
    unique_ids = {
        entry.unique_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN
    }
    assert unique_ids == {
        f"{DOMAIN}_blaster 1 ir",
        f"{DOMAIN}_blaster 1 ir_receiver",
        f"{DOMAIN}_blaster 1 ir_learn",
    }
    assert hass.states.get("infrared.blaster_1_ir_ir_emitter") is not None
    assert hass.states.get("infrared.blaster_1_ir_ir_receiver") is not None
    assert hass.states.get("button.blaster_1_ir_learn_ir_code") is not None
    assert "deprecated class InfraredEntity" not in caplog.text


async def test_zha_learn_service(
    hass: HomeAssistant, mqtt_mock, zha_device: FakeZigpyDevice
) -> None:
    """Learning through ZHA returns the code, fires an event and sets attributes."""

    calls = _register_zha_service(hass, zha_device, CODE)
    await _setup_zha(hass)
    events = async_capture_events(hass, EVENT_IR_RECEIVED)

    result = await hass.services.async_call(
        DOMAIN,
        "learn_code",
        {CONF_ENTITY_ID: "infrared.blaster_1_ir_ir_receiver", "timeout": 5},
        blocking=True,
        return_response=True,
    )

    assert result == {"code": CODE, "timings": decode_tuya_ir(CODE)}
    assert calls[0]["ieee"] == IEEE
    assert calls[0]["cluster_id"] == 57348
    assert calls[0]["command"] == 1
    assert calls[0]["params"] == {"on_off": True}
    assert len(events) == 1
    assert events[0].data["code"] == CODE
    state = hass.states.get("infrared.blaster_1_ir_ir_receiver")
    assert state.attributes["last_code"] == CODE
    assert state.attributes["learning"] is False


async def test_zha_learn_twice_same_code(
    hass: HomeAssistant, mqtt_mock, zha_device: FakeZigpyDevice
) -> None:
    """The same button can be learned twice in a row."""

    _register_zha_service(hass, zha_device, CODE)
    await _setup_zha(hass)

    for _ in range(2):
        result = await hass.services.async_call(
            DOMAIN,
            "learn_code",
            {CONF_ENTITY_ID: "infrared.blaster_1_ir_ir_receiver", "timeout": 5},
            blocking=True,
            return_response=True,
        )
        assert result["code"] == CODE


async def test_zha_learn_timeout(
    hass: HomeAssistant, mqtt_mock, zha_device: FakeZigpyDevice, monkeypatch
) -> None:
    """A learn with no button press times out and leaves learn mode."""

    calls = _register_zha_service(hass, zha_device, None)
    await _setup_zha(hass)
    receiver = hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))]["receivers"][
        "blaster 1 ir"
    ]

    with pytest.raises(HomeAssistantError, match="No IR code received"):
        await receiver.async_learn(0.05)

    assert [call["params"] for call in calls] == [{"on_off": True}, {"on_off": False}]


async def test_learn_button(
    hass: HomeAssistant, mqtt_mock, zha_device: FakeZigpyDevice
) -> None:
    """Pressing the learn button starts learning in the background."""

    _register_zha_service(hass, zha_device, CODE)
    await _setup_zha(hass)
    events = async_capture_events(hass, EVENT_IR_RECEIVED)

    await hass.services.async_call(
        "button",
        "press",
        {CONF_ENTITY_ID: "button.blaster_1_ir_learn_ir_code"},
        blocking=True,
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if events:
            break

    assert len(events) == 1


async def test_learn_service_rejects_other_entities(
    hass: HomeAssistant, mqtt_mock
) -> None:
    """The learn service only accepts this integration's receivers."""

    await _setup_zha(hass)
    with pytest.raises(HomeAssistantError, match="is not a"):
        await hass.services.async_call(
            DOMAIN,
            "learn_code",
            {CONF_ENTITY_ID: "infrared.blaster_1_ir_ir_emitter"},
            blocking=True,
            return_response=True,
        )


async def test_z2m_learn(hass: HomeAssistant, mqtt_mock) -> None:
    """Learning through Zigbee2MQTT uses learn_ir_code and learned_ir_code."""

    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ENABLE_AUTO: True})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    async_fire_mqtt_message(
        hass,
        "zigbee2mqtt/bridge/devices",
        json.dumps([{"friendly_name": "lounge_ir", "model_id": "ZS06"}]),
    )
    await hass.async_block_till_done()
    # An old code already in the device state must not count as a new one.
    async_fire_mqtt_message(
        hass, "zigbee2mqtt/lounge_ir", json.dumps({"learned_ir_code": "b2xk"})
    )
    await hass.async_block_till_done()

    task = asyncio.ensure_future(
        hass.services.async_call(
            DOMAIN,
            "learn_code",
            {CONF_ENTITY_ID: "infrared.lounge_ir_ir_receiver", "timeout": 5},
            blocking=True,
            return_response=True,
        )
    )
    for _ in range(20):
        await asyncio.sleep(0.01)
        if mqtt_mock.async_publish.mock_calls:
            break

    published = [call.args[:2] for call in mqtt_mock.async_publish.mock_calls]
    assert (
        "zigbee2mqtt/lounge_ir/set",
        json.dumps({"learn_ir_code": "ON"}),
    ) in published
    async_fire_mqtt_message(
        hass,
        "zigbee2mqtt/lounge_ir",
        json.dumps({"learned_ir_code": "b2xk", "linkquality": 90}),
    )
    async_fire_mqtt_message(
        hass, "zigbee2mqtt/lounge_ir", json.dumps({"learned_ir_code": CODE})
    )

    result = await task
    assert result["code"] == CODE


async def test_learn_button_double_press(
    hass: HomeAssistant, mqtt_mock, zha_device: FakeZigpyDevice
) -> None:
    """A second press while learning is ignored instead of raising."""

    _register_zha_service(hass, zha_device, CODE)
    await _setup_zha(hass)
    events = async_capture_events(hass, EVENT_IR_RECEIVED)

    for _ in range(2):
        await hass.services.async_call(
            "button",
            "press",
            {CONF_ENTITY_ID: "button.blaster_1_ir_learn_ir_code"},
            blocking=True,
        )
    for _ in range(50):
        await asyncio.sleep(0.01)
        if events:
            break

    assert len(events) == 1
