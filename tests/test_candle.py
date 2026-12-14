"""Tests for the candle effect."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component

from custom_components.orb_control import candle
from custom_components.orb_control.candle import DATA_CANDLES, CandleError
from custom_components.orb_control.const import CANDLE_STORAGE_KEY, DOMAIN

DIMMABLE = {"supported_color_modes": ["brightness"]}
ON_OFF_ONLY = {"supported_color_modes": ["onoff"]}


@pytest.fixture(autouse=True)
def fast_flicker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the effect step every few milliseconds instead of every second."""
    monkeypatch.setattr(candle, "MIN_INTERVAL", 0.005)
    monkeypatch.setattr(candle, "MAX_INTERVAL", 0.01)
    monkeypatch.setattr(candle, "RETRY_DELAY", 0.01)


@pytest.fixture
def turn_on_calls(hass: HomeAssistant, setup_integration) -> list[ServiceCall]:
    """Record light.turn_on calls instead of controlling real lights.

    Registered after setup, which loads the real light component and its service.
    """
    return async_mock_service(hass, "light", "turn_on")


async def _wait_for(predicate, timeout: float = 2) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


def _calls_for(calls: list[ServiceCall], entity_id: str) -> list[dict[str, Any]]:
    return [c.data for c in calls if entity_id in c.data["entity_id"]]


@pytest.mark.usefixtures("setup_integration")
async def test_flickers_around_current_brightness(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """Brightness moves up and down below the light's starting brightness."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 200})
    candles = hass.data[DATA_CANDLES]

    candles.async_start("light.lamp")
    assert candles.is_active("light.lamp")
    assert candles.active() == ["light.lamp"]

    await _wait_for(lambda: len(turn_on_calls) >= 20)
    levels = [c["brightness"] for c in _calls_for(turn_on_calls, "light.lamp")]
    assert all(1 <= b <= 200 for b in levels)
    assert len(set(levels)) > 5  # it actually varies
    assert all("transition" in c.data for c in turn_on_calls)

    await candles.async_stop("light.lamp")
    assert not candles.is_active("light.lamp")
    # Restores the original brightness, then stays quiet.
    assert turn_on_calls[-1].data["brightness"] == 200
    count = len(turn_on_calls)
    await asyncio.sleep(0.05)
    assert len(turn_on_calls) == count


@pytest.mark.usefixtures("setup_integration")
async def test_light_that_is_off_uses_default_brightness(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """A light that is off is turned on and flickers around the default level."""
    hass.states.async_set("light.lamp", "off", DIMMABLE)
    hass.data[DATA_CANDLES].async_start("light.lamp")
    await _wait_for(lambda: len(turn_on_calls) >= 5)
    assert all(
        c.data["brightness"] <= candle.DEFAULT_BASE_BRIGHTNESS for c in turn_on_calls
    )


@pytest.mark.usefixtures("setup_integration")
async def test_rejects_missing_and_non_dimmable_lights(hass: HomeAssistant) -> None:
    """The effect needs a light that exists and can dim."""
    hass.states.async_set("light.plain", "on", ON_OFF_ONLY)
    candles = hass.data[DATA_CANDLES]

    with pytest.raises(CandleError) as err:
        candles.async_start("light.missing")
    assert err.value.code == "not_found"

    with pytest.raises(CandleError) as err:
        candles.async_start("light.plain")
    assert err.value.code == "not_supported"
    assert candles.active() == []


@pytest.mark.usefixtures("setup_integration")
async def test_turning_light_off_stops_effect(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """Switching the light off elsewhere ends the effect without turning it back on."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 150})
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp")
    await _wait_for(lambda: len(turn_on_calls) >= 3)

    hass.states.async_set("light.lamp", "off", DIMMABLE)
    await hass.async_block_till_done()
    assert not candles.is_active("light.lamp")

    count = len(turn_on_calls)
    await asyncio.sleep(0.05)
    assert len(turn_on_calls) == count  # no restore, no more flicker


@pytest.mark.usefixtures("setup_integration")
async def test_waits_while_light_unavailable(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """No commands go to an unavailable light; the effect picks up when it returns."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp")
    hass.states.async_set("light.lamp", "unavailable", DIMMABLE)
    turn_on_calls.clear()
    await asyncio.sleep(0.05)
    assert turn_on_calls == []

    hass.states.async_set("light.lamp", "on", DIMMABLE)
    await _wait_for(lambda: len(turn_on_calls) >= 2)
    assert candles.is_active("light.lamp")
    await candles.async_stop("light.lamp", restore=False)


async def test_resumes_saved_effects_and_pauses_on_unload(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Saved effects restart with the integration and pause when it unloads."""
    hass_storage[CANDLE_STORAGE_KEY] = {
        "version": 1,
        "key": CANDLE_STORAGE_KEY,
        "data": {"candles": {"light.lamp": 120}},
    }
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "orb", "name": "Orb"})
    entry.add_to_hass(hass)
    with patch("custom_components.orb_control.add_extra_js_url"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    # Mock after setup: setting up Orb Control loads the real light component.
    turn_on_calls = async_mock_service(hass, "light", "turn_on")

    await _wait_for(lambda: len(turn_on_calls) >= 3)
    assert all(c.data["brightness"] <= 120 for c in turn_on_calls)

    assert await hass.config_entries.async_unload(entry.entry_id)
    count = len(turn_on_calls)
    await asyncio.sleep(0.05)
    assert len(turn_on_calls) == count
    # Paused, not forgotten.
    assert hass.data[DATA_CANDLES].active() == ["light.lamp"]


async def test_effects_saved_to_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """Active effects are written to disk so they survive a restart."""
    with patch("custom_components.orb_control.add_extra_js_url"):
        assert await async_setup_component(hass, DOMAIN, {})
    async_mock_service(hass, "light", "turn_on")
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 90})
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp")

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[CANDLE_STORAGE_KEY]["data"]["candles"] == {"light.lamp": 90}
    await candles.async_stop("light.lamp", restore=False)


@pytest.mark.usefixtures("setup_integration", "turn_on_calls")
async def test_websocket_set_and_subscribe(hass: HomeAssistant, hass_ws_client) -> None:
    """The card can switch the effect and follow which lights have it on."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    hass.states.async_set("light.plain", "on", ON_OFF_ONLY)
    ws = await hass_ws_client(hass)

    await ws.send_json_auto_id({"type": "orb_control/candle/subscribe"})
    sub_id = (await ws.receive_json())["id"]
    assert (await ws.receive_json())["event"] == {"entity_ids": []}

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.lamp", "enabled": True}
    )
    msgs = [await ws.receive_json(), await ws.receive_json()]
    assert {"id": sub_id, "type": "event", "event": {"entity_ids": ["light.lamp"]}} in msgs
    assert any(m.get("success") for m in msgs)

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.plain", "enabled": True}
    )
    msg = await ws.receive_json()
    assert not msg["success"] and msg["error"]["code"] == "not_supported"

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "switch.x", "enabled": True}
    )
    msg = await ws.receive_json()
    assert not msg["success"] and msg["error"]["code"] == "invalid_format"

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.lamp", "enabled": False}
    )
    msgs = [await ws.receive_json(), await ws.receive_json()]
    assert {"id": sub_id, "type": "event", "event": {"entity_ids": []}} in msgs
