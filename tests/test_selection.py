"""Tests for the shared light selections and their websocket commands."""

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.orb_control.const import DOMAIN, STORAGE_KEY
from custom_components.orb_control.selection import DATA_SELECTIONS


def _stored(selections: dict[str, list[str]]) -> dict[str, Any]:
    return {"version": 1, "key": STORAGE_KEY, "data": {"selections": selections}}


async def test_loads_saved_selections(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Selections saved before a restart are available at startup."""
    hass_storage[STORAGE_KEY] = _stored({"default": ["light.saved"]})
    assert await async_setup_component(hass, DOMAIN, {})

    manager = hass.data[DATA_SELECTIONS]
    assert manager.get() == ["light.saved"]
    assert manager.get("missing") == []


@pytest.mark.usefixtures("setup_integration")
async def test_set_dedupes_notifies_and_saves(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Setting a selection removes duplicates, notifies listeners and saves to disk."""
    manager = hass.data[DATA_SELECTIONS]
    seen: list[list[str]] = []
    unsub = manager.async_add_listener("default", seen.append)

    manager.async_set("default", ["light.a", "light.b", "light.a"])
    manager.async_set("default", ["light.a", "light.b"])  # unchanged: no event
    manager.async_set("bedroom", ["light.c"])
    assert manager.get() == ["light.a", "light.b"]
    assert sorted(manager.keys()) == ["bedroom", "default"]
    assert seen == [["light.a", "light.b"]]

    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[STORAGE_KEY]["data"]["selections"] == {
        "default": ["light.a", "light.b"],
        "bedroom": ["light.c"],
    }

    unsub()
    manager.async_set("default", [])
    assert manager.keys() == ["bedroom"]  # empty selections are dropped
    assert seen == [["light.a", "light.b"]]  # no event after unsubscribing


@pytest.mark.usefixtures("setup_integration")
async def test_websocket_get_and_set(hass: HomeAssistant, hass_ws_client) -> None:
    """The card can read and replace selections."""
    ws = await hass_ws_client(hass)

    await ws.send_json_auto_id(
        {"type": "orb_control/selection/set", "entity_ids": ["light.a"]}
    )
    assert (await ws.receive_json())["success"]

    await ws.send_json_auto_id(
        {"type": "orb_control/selection/set", "key": "bedroom", "entity_ids": ["light.b"]}
    )
    assert (await ws.receive_json())["success"]

    await ws.send_json_auto_id({"type": "orb_control/selection/get"})
    assert (await ws.receive_json())["result"] == {"entity_ids": ["light.a"]}

    await ws.send_json_auto_id({"type": "orb_control/selection/get", "key": "bedroom"})
    assert (await ws.receive_json())["result"] == {"entity_ids": ["light.b"]}


@pytest.mark.usefixtures("setup_integration")
async def test_websocket_rejects_non_lights(hass: HomeAssistant, hass_ws_client) -> None:
    """Only light entities can be selected."""
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {"type": "orb_control/selection/set", "entity_ids": ["switch.kettle"]}
    )
    msg = await ws.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"
    assert hass.data[DATA_SELECTIONS].get() == []


@pytest.mark.usefixtures("setup_integration")
async def test_websocket_subscribe(hass: HomeAssistant, hass_ws_client) -> None:
    """Subscribers get the current selection, then every change, until they unsubscribe."""
    manager = hass.data[DATA_SELECTIONS]
    manager.async_set("default", ["light.a"])
    ws = await hass_ws_client(hass)

    await ws.send_json_auto_id({"type": "orb_control/selection/subscribe"})
    sub_id = (await ws.receive_json())["id"]
    assert (await ws.receive_json())["event"] == {"entity_ids": ["light.a"]}

    manager.async_set("default", ["light.a", "light.b"])
    manager.async_set("other", ["light.c"])  # different key: not forwarded
    msg = await ws.receive_json()
    assert msg["id"] == sub_id
    assert msg["event"] == {"entity_ids": ["light.a", "light.b"]}

    await ws.send_json_auto_id({"type": "unsubscribe_events", "subscription": sub_id})
    assert (await ws.receive_json())["success"]
    manager.async_set("default", [])
    await ws.send_json_auto_id({"type": "ping"})
    assert (await ws.receive_json())["type"] == "pong"  # no stray event first
