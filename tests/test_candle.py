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
    monkeypatch.setattr(candle, "DEFAULT_INTERVAL", 0.008)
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


def _pct(pct: int) -> int:
    """Brightness (0-255) for a percentage, as the effect rounds it."""
    return round(pct * 255 / 100)


def _calls_for(calls: list[ServiceCall], entity_id: str) -> list[dict[str, Any]]:
    return [c.data for c in calls if entity_id in c.data["entity_id"]]


@pytest.mark.usefixtures("setup_integration")
async def test_flickers_around_current_brightness(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """With no range set, it flickers between 45% and 100% of the starting brightness."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 200})
    candles = hass.data[DATA_CANDLES]

    candles.async_start("light.lamp")
    assert candles.is_active("light.lamp")
    assert candles.active() == ["light.lamp"]

    await _wait_for(lambda: len(turn_on_calls) >= 20)
    assert candles.get_range("light.lamp") == (35, 78)  # 200/255 = 78%
    levels = [c["brightness"] for c in _calls_for(turn_on_calls, "light.lamp")]
    assert all(_pct(35) <= b <= _pct(78) for b in levels)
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
    assert hass.data[DATA_CANDLES].get_range("light.lamp") == (32, candle.DEFAULT_HIGH)
    assert all(c.data["brightness"] <= _pct(candle.DEFAULT_HIGH) for c in turn_on_calls)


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
    """Effects saved by version 0.0.3 are upgraded, restart, and pause on unload."""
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
    # 120/255 = 47%; 0.0.3 flickered between 45% and 100% of that.
    assert hass.data[DATA_CANDLES].get_range("light.lamp") == (21, 47)
    assert all(_pct(21) <= c.data["brightness"] <= _pct(47) for c in turn_on_calls)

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
    assert hass_storage[CANDLE_STORAGE_KEY]["version"] == 2
    assert hass_storage[CANDLE_STORAGE_KEY]["data"] == {
        "candles": {"light.lamp": 90},
        "ranges": {"light.lamp": {"low": 16, "high": 35}},
        "flicker": {"light.lamp": {"interval": 0.008, "gust": 10}},
    }
    await candles.async_stop("light.lamp", restore=False)


@pytest.mark.usefixtures("setup_integration", "turn_on_calls")
async def test_websocket_set_and_subscribe(hass: HomeAssistant, hass_ws_client) -> None:
    """The card can switch the effect and follow which lights have it on."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    hass.states.async_set("light.plain", "on", ON_OFF_ONLY)
    ws = await hass_ws_client(hass)

    await ws.send_json_auto_id({"type": "orb_control/candle/subscribe"})
    sub_id = (await ws.receive_json())["id"]
    assert (await ws.receive_json())["event"] == {
        "entity_ids": [],
        "ranges": {},
        "flicker": {},
    }

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.lamp", "enabled": True}
    )
    msgs = [await ws.receive_json(), await ws.receive_json()]
    lamp_range = {"light.lamp": {"low": 32, "high": 70}}
    lamp_flicker = {"light.lamp": {"interval": 0.008, "gust": 10}}
    assert {
        "id": sub_id,
        "type": "event",
        "event": {
            "entity_ids": ["light.lamp"],
            "ranges": lamp_range,
            "flicker": lamp_flicker,
        },
    } in msgs
    assert any(m.get("success") for m in msgs)

    # A light that can't dim is skipped, not an error.
    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.plain", "enabled": True}
    )
    msg = await ws.receive_json()
    assert msg["success"]
    assert msg["result"] == {"skipped": {"light.plain": "not_supported"}}

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "switch.x", "enabled": True}
    )
    msg = await ws.receive_json()
    assert not msg["success"] and msg["error"]["code"] == "invalid_format"

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.lamp", "enabled": False}
    )
    msgs = [await ws.receive_json(), await ws.receive_json()]
    assert {
        "id": sub_id,
        "type": "event",
        # Settings are remembered.
        "event": {"entity_ids": [], "ranges": lamp_range, "flicker": lamp_flicker},
    } in msgs


@pytest.mark.usefixtures("setup_integration")
async def test_custom_range(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """Brightness stays between the chosen low and high ends."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 255})
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp", low=20, high=40)
    await _wait_for(lambda: len(turn_on_calls) >= 20)
    levels = [c.data["brightness"] for c in turn_on_calls]
    assert all(_pct(20) <= b <= _pct(40) for b in levels)
    # It uses the whole range, not just one level.
    assert max(levels) - min(levels) > 15

    await candles.async_stop("light.lamp")
    assert turn_on_calls[-1].data["brightness"] == 255  # starting brightness


@pytest.mark.usefixtures("setup_integration")
async def test_range_changes_apply_while_running(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """A new range takes effect at the next flicker."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp", low=10, high=20)
    await _wait_for(lambda: len(turn_on_calls) >= 3)

    candles.async_set_range("light.lamp", 80, 90)
    turn_on_calls.clear()
    await _wait_for(lambda: len(turn_on_calls) >= 5)
    # Skip the step that may have been in flight during the change.
    assert all(_pct(80) <= c.data["brightness"] <= _pct(90) for c in turn_on_calls[1:])
    await candles.async_stop("light.lamp", restore=False)


@pytest.mark.usefixtures("setup_integration")
async def test_range_remembered_between_runs(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """A range set before starting, or during a run, is used next time."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 255})
    candles = hass.data[DATA_CANDLES]
    candles.async_set_range("light.lamp", 5, 15)
    assert not candles.is_active("light.lamp")

    candles.async_start("light.lamp")
    await _wait_for(lambda: len(turn_on_calls) >= 3)
    assert all(c.data["brightness"] <= _pct(15) for c in turn_on_calls)
    await candles.async_stop("light.lamp", restore=False)
    assert candles.get_range("light.lamp") == (5, 15)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("low", "high"), [(50, 50), (60, 40), (0, 40), (10, 101)]
)
async def test_invalid_range_rejected(hass: HomeAssistant, low: int, high: int) -> None:
    """Low must be below high, both 1-100."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    with pytest.raises(CandleError) as err:
        candles.async_set_range("light.lamp", low, high)
    assert err.value.code == "invalid_range"
    with pytest.raises(CandleError):
        candles.async_start("light.lamp", low=low, high=high)
    assert not candles.is_active("light.lamp")
    assert candles.get_range("light.lamp") is None


@pytest.mark.usefixtures("setup_integration")
async def test_start_needs_both_ends(hass: HomeAssistant) -> None:
    """Giving only one end of the range is an error."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    with pytest.raises(CandleError) as err:
        hass.data[DATA_CANDLES].async_start("light.lamp", low=10)
    assert err.value.code == "invalid_range"


@pytest.mark.usefixtures("setup_integration", "turn_on_calls")
async def test_websocket_range(hass: HomeAssistant, hass_ws_client) -> None:
    """The card can set a range when starting the effect or at any time after."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    ws = await hass_ws_client(hass)

    await ws.send_json_auto_id(
        {
            "type": "orb_control/candle/set",
            "entity_id": "light.lamp",
            "enabled": True,
            "low": 25,
            "high": 55,
        }
    )
    assert (await ws.receive_json())["success"]
    assert candles.get_range("light.lamp") == (25, 55)

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/range", "entity_id": "light.lamp", "low": 5, "high": 95}
    )
    assert (await ws.receive_json())["success"]
    assert candles.get_range("light.lamp") == (5, 95)

    # Low not below high: the manager refuses it.
    await ws.send_json_auto_id(
        {"type": "orb_control/candle/range", "entity_id": "light.lamp", "low": 60, "high": 60}
    )
    msg = await ws.receive_json()
    assert msg["error"]["code"] == "invalid_range"

    # Outside 1-100, or only one end on set: the message itself is invalid.
    await ws.send_json_auto_id(
        {"type": "orb_control/candle/range", "entity_id": "light.lamp", "low": 0, "high": 60}
    )
    assert (await ws.receive_json())["error"]["code"] == "invalid_format"
    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": "light.lamp", "enabled": True, "low": 10}
    )
    assert (await ws.receive_json())["error"]["code"] == "invalid_format"

    assert candles.get_range("light.lamp") == (5, 95)
    await candles.async_stop("light.lamp", restore=False)


@pytest.mark.usefixtures("setup_integration", "turn_on_calls")
async def test_websocket_many_lights(hass: HomeAssistant, hass_ws_client) -> None:
    """The card starts, ranges and stops every selected light in one request."""
    for eid in ("light.a", "light.b"):
        hass.states.async_set(eid, "on", DIMMABLE)
    hass.states.async_set("light.plain", "on", ON_OFF_ONLY)
    candles = hass.data[DATA_CANDLES]
    ws = await hass_ws_client(hass)
    selected = ["light.a", "light.b", "light.plain", "light.gone"]

    await ws.send_json_auto_id(
        {
            "type": "orb_control/candle/set",
            "entity_id": selected,
            "enabled": True,
            "low": 20,
            "high": 50,
        }
    )
    msg = await ws.receive_json()
    assert msg["result"] == {
        "skipped": {"light.plain": "not_supported", "light.gone": "not_found"}
    }
    assert candles.active() == ["light.a", "light.b"]
    assert candles.get_range("light.a") == candles.get_range("light.b") == (20, 50)

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/range", "entity_id": selected, "low": 40, "high": 90}
    )
    assert (await ws.receive_json())["success"]
    assert candles.get_range("light.a") == candles.get_range("light.b") == (40, 90)

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/set", "entity_id": selected, "enabled": False}
    )
    assert (await ws.receive_json())["result"] == {"skipped": {}}
    assert candles.active() == []


@pytest.mark.usefixtures("setup_integration", "turn_on_calls")
async def test_websocket_invalid_range_starts_nothing(
    hass: HomeAssistant, hass_ws_client
) -> None:
    """A bad range is refused before any light starts."""
    hass.states.async_set("light.a", "on", DIMMABLE)
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {
            "type": "orb_control/candle/set",
            "entity_id": ["light.a"],
            "enabled": True,
            "low": 60,
            "high": 30,
        }
    )
    assert (await ws.receive_json())["error"]["code"] == "invalid_range"
    assert hass.data[DATA_CANDLES].active() == []


@pytest.mark.usefixtures("setup_integration")
async def test_interval_sets_step_timing(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """Each step fades over half to one and a half times the chosen interval."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    candles.async_set_flicker("light.lamp", interval=6.0)
    assert candles.get_flicker("light.lamp") == (6.0, candle.DEFAULT_GUST)

    candles.async_start("light.lamp")
    await _wait_for(lambda: len(turn_on_calls) >= 1)
    assert 3.0 <= turn_on_calls[0].data["transition"] <= 9.0
    await asyncio.sleep(0.05)
    assert len(turn_on_calls) == 1  # still waiting for the next step

    # A shorter interval set while running applies from the next step.
    candles.async_set_flicker("light.lamp", interval=1.0)
    assert candles.get_flicker("light.lamp") == (1.0, candle.DEFAULT_GUST)
    await candles.async_stop("light.lamp", restore=False)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(("gust", "dips"), [(0, False), (100, True)])
async def test_gust_chance(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall], gust: int, dips: bool
) -> None:
    """A gust holds the flame in the bottom quarter of the range."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp", low=20, high=60, gust=gust)
    assert candles.get_flicker("light.lamp") == (candle.DEFAULT_INTERVAL, gust)
    await _wait_for(lambda: len(turn_on_calls) >= 30)
    levels = [c.data["brightness"] for c in turn_on_calls]
    in_bottom_quarter = all(b <= _pct(30) for b in levels)
    assert in_bottom_quarter == dips
    await candles.async_stop("light.lamp", restore=False)


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("interval", "gust"), [(0.9, None), (10.5, None), (None, -1), (None, 101)]
)
async def test_invalid_flicker_rejected(
    hass: HomeAssistant, interval: float | None, gust: int | None
) -> None:
    """Interval must be 1-10 seconds and gust chance 0-100 percent."""
    hass.states.async_set("light.lamp", "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    with pytest.raises(CandleError) as err:
        candles.async_set_flicker("light.lamp", interval, gust)
    assert err.value.code == "invalid_flicker"
    with pytest.raises(CandleError):
        candles.async_start("light.lamp", interval=interval, gust=gust)
    assert not candles.is_active("light.lamp")
    assert candles.get_flicker("light.lamp") is None


async def test_flicker_loaded_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Saved interval and gust chance come back after a restart; 0.0.8 data has none."""
    hass_storage[CANDLE_STORAGE_KEY] = {
        "version": 2,
        "key": CANDLE_STORAGE_KEY,
        "data": {
            "candles": {},
            "ranges": {"light.a": {"low": 10, "high": 20}},
            "flicker": {
                "light.a": {"interval": 3.5, "gust": 40},
                # Saved before 0.0.17, when the shortest interval was 0.8 seconds.
                "light.c": {"interval": 0.8, "gust": 10},
            },
        },
    }
    with patch("custom_components.orb_control.add_extra_js_url"):
        assert await async_setup_component(hass, DOMAIN, {})
    candles = hass.data[DATA_CANDLES]
    assert candles.get_flicker("light.a") == (3.5, 40)
    assert candles.get_flicker("light.b") is None
    assert candles.get_flicker("light.c") == (1.0, 10)


@pytest.mark.usefixtures("setup_integration", "turn_on_calls")
async def test_websocket_flicker(hass: HomeAssistant, hass_ws_client) -> None:
    """The card can set interval and gust chance on start or at any time."""
    for eid in ("light.a", "light.b"):
        hass.states.async_set(eid, "on", DIMMABLE)
    candles = hass.data[DATA_CANDLES]
    ws = await hass_ws_client(hass)

    await ws.send_json_auto_id(
        {
            "type": "orb_control/candle/set",
            "entity_id": "light.a",
            "enabled": True,
            "interval": 2,
            "gust": 30,
        }
    )
    assert (await ws.receive_json())["success"]
    assert candles.get_flicker("light.a") == (2.0, 30)

    # One value at a time keeps the other.
    await ws.send_json_auto_id(
        {"type": "orb_control/candle/flicker", "entity_id": ["light.a", "light.b"], "gust": 50}
    )
    assert (await ws.receive_json())["success"]
    assert candles.get_flicker("light.a") == (2.0, 50)
    assert candles.get_flicker("light.b") == (candle.DEFAULT_INTERVAL, 50)

    await ws.send_json_auto_id(
        {"type": "orb_control/candle/flicker", "entity_id": "light.a", "interval": 4.5}
    )
    assert (await ws.receive_json())["success"]
    assert candles.get_flicker("light.a") == (4.5, 50)

    for bad in ({}, {"interval": 0.9}, {"interval": 11}, {"gust": 101}):
        await ws.send_json_auto_id(
            {"type": "orb_control/candle/flicker", "entity_id": "light.a", **bad}
        )
        assert (await ws.receive_json())["error"]["code"] == "invalid_format", bad
    assert candles.get_flicker("light.a") == (4.5, 50)
    await candles.async_stop("light.a", restore=False)
