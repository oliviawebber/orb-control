"""Tests for presets saved per Home Assistant user."""

from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.components.person import async_create_person
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component

from custom_components.orb_control.const import DOMAIN, PRESET_STORAGE_KEY
from custom_components.orb_control.candle import DATA_CANDLES
from custom_components.orb_control.presets import DATA_PRESETS

LAMP = {
    "light.lamp": {
        "state": "on",
        "brightness": 120,
        "rgb_color": [255, 149, 0],
        "candle": {"low": 20, "high": 60, "interval": 2.0, "gust": 10},
    }
}
STRIP = {"light.strip": {"state": "off"}}


async def _next_event(ws) -> list[dict[str, Any]]:
    msg = await ws.receive_json()
    assert msg["type"] == "event"
    return msg["event"]["presets"]


@pytest.mark.usefixtures("setup_integration")
async def test_save_delete_and_subscribe(hass: HomeAssistant, hass_ws_client) -> None:
    """Saving replaces a preset of the same name (any case); subscribers hear it all."""
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": "orb_control/presets/subscribe"})
    assert (await ws.receive_json())["success"]
    assert await _next_event(ws) == []

    await ws.send_json_auto_id(
        {"type": "orb_control/presets/save", "preset": {"name": " Movie ", "lights": LAMP}}
    )
    presets = await _next_event(ws)
    result = await ws.receive_json()
    assert result["success"]
    assert result["result"]["preset"]["name"] == "Movie"
    assert [p["name"] for p in presets] == ["Movie"]
    assert presets[0]["lights"] == LAMP
    assert presets[0]["saved"]  # filled in

    await ws.send_json_auto_id(
        {"type": "orb_control/presets/save", "preset": {"name": "evening", "lights": STRIP}}
    )
    assert [p["name"] for p in await _next_event(ws)] == ["evening", "Movie"]
    assert (await ws.receive_json())["success"]

    # Same name in another case: replaced, not added.
    await ws.send_json_auto_id(
        {"type": "orb_control/presets/save", "preset": {"name": "MOVIE", "lights": STRIP}}
    )
    presets = await _next_event(ws)
    assert [p["name"] for p in presets] == ["evening", "MOVIE"]
    assert presets[1]["lights"] == STRIP
    assert (await ws.receive_json())["success"]

    await ws.send_json_auto_id({"type": "orb_control/presets/delete", "name": "evening"})
    assert [p["name"] for p in await _next_event(ws)] == ["MOVIE"]
    assert (await ws.receive_json())["success"]

    await ws.send_json_auto_id({"type": "orb_control/presets/delete", "name": "evening"})
    result = await ws.receive_json()
    assert result["error"]["code"] == "not_found"


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "preset",
    [
        {"name": "", "lights": LAMP},
        {"name": "x" * 41, "lights": LAMP},
        {"name": "No lights", "lights": {}},
        {"name": "Switch", "lights": {"switch.fan": {"state": "on"}}},
        {"name": "Bright", "lights": {"light.lamp": {"state": "on", "brightness": 300}}},
        {"name": "State", "lights": {"light.lamp": {"state": "dim"}}},
    ],
)
async def test_invalid_preset_rejected(
    hass: HomeAssistant, hass_ws_client, preset: dict[str, Any]
) -> None:
    """Malformed presets aren't stored."""
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": "orb_control/presets/save", "preset": preset})
    result = await ws.receive_json()
    assert result["error"]["code"] == "invalid_format"
    assert hass.data[DATA_PRESETS].get("any") == []


@pytest.mark.usefixtures("setup_integration")
async def test_presets_private_per_user(
    hass: HomeAssistant,
    hass_ws_client,
    hass_admin_user,
    hass_read_only_user,
    hass_read_only_access_token: str,
) -> None:
    """Each user sees and changes only their own presets."""
    admin = await hass_ws_client(hass)
    other = await hass_ws_client(hass, hass_read_only_access_token)

    await other.send_json_auto_id({"type": "orb_control/presets/subscribe"})
    assert (await other.receive_json())["success"]
    assert await _next_event(other) == []

    await admin.send_json_auto_id(
        {"type": "orb_control/presets/save", "preset": {"name": "Mine", "lights": LAMP}}
    )
    assert (await admin.receive_json())["success"]

    # The other user can't delete it, and heard nothing.
    await other.send_json_auto_id({"type": "orb_control/presets/delete", "name": "Mine"})
    assert (await other.receive_json())["error"]["code"] == "not_found"

    presets = hass.data[DATA_PRESETS]
    assert [p["name"] for p in presets.get(hass_admin_user.id)] == ["Mine"]
    assert presets.get(hass_read_only_user.id) == []


@pytest.mark.usefixtures("setup_integration")
async def test_import_browser_presets(
    hass: HomeAssistant, hass_ws_client, hass_admin_user
) -> None:
    """Presets a browser kept are added; known names and broken ones are skipped."""
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {"type": "orb_control/presets/save", "preset": {"name": "Movie", "lights": STRIP}}
    )
    assert (await ws.receive_json())["success"]

    legacy = [
        {"name": "movie", "saved": "2026-11-01T10:00:00.000Z", "lights": LAMP},
        # Before 0.0.17 the interval could be 0.8 s.
        {
            "name": "Reading",
            "saved": "2026-11-02T10:00:00.000Z",
            "lights": {"light.lamp": {"state": "on", "candle": {"interval": 0.8}}},
        },
        {"name": "Broken"},
        "not a preset",
    ]
    await ws.send_json_auto_id({"type": "orb_control/presets/import", "presets": legacy})
    result = await ws.receive_json()
    assert result["result"] == {"added": 1}

    stored = hass.data[DATA_PRESETS].get(hass_admin_user.id)
    assert [p["name"] for p in stored] == ["Movie", "Reading"]
    assert stored[0]["lights"] == STRIP  # the account's own copy wins
    assert stored[1]["saved"] == "2026-11-02T10:00:00+00:00"

    # Importing again adds nothing.
    await ws.send_json_auto_id({"type": "orb_control/presets/import", "presets": legacy})
    assert (await ws.receive_json())["result"] == {"added": 0}


async def test_saved_and_loaded(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client,
    hass_admin_user,
    freezer: FrozenDateTimeFactory,
    setup_integration,
) -> None:
    """Presets are written to storage under the user's ID."""
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {"type": "orb_control/presets/save", "preset": {"name": "Movie", "lights": LAMP}}
    )
    assert (await ws.receive_json())["success"]

    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    users = hass_storage[PRESET_STORAGE_KEY]["data"]["users"]
    assert [p["name"] for p in users[hass_admin_user.id]] == ["Movie"]


async def test_loads_from_storage(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    """Presets saved earlier are there after a restart."""
    hass_storage[PRESET_STORAGE_KEY] = {
        "version": 1,
        "key": PRESET_STORAGE_KEY,
        "data": {
            "users": {
                "abc": [{"name": "Movie", "saved": "2026-11-01T10:00:00+00:00", "lights": LAMP}]
            }
        },
    }
    with patch("custom_components.orb_control.add_extra_js_url"):
        assert await async_setup_component(hass, DOMAIN, {})
    assert [p["name"] for p in hass.data[DATA_PRESETS].get("abc")] == ["Movie"]


# The owner exists first: Home Assistant won't remove the owner.
@pytest.mark.usefixtures("setup_integration", "hass_owner_user")
async def test_removed_user_presets_deleted(hass: HomeAssistant) -> None:
    """When a user is removed from Home Assistant, so are their presets."""
    user = await hass.auth.async_create_user("Guest")
    presets = hass.data[DATA_PRESETS]
    presets.async_save(user.id, {"name": "Movie", "lights": LAMP})

    await hass.auth.async_remove_user(user)
    await hass.async_block_till_done()
    assert presets.get(user.id) == []


# ---- applying presets ------------------------------------------------------

DIMMABLE = {"supported_color_modes": ["brightness", "rgb", "color_temp"]}
MOVIE = {
    "light.lamp": {"state": "on", "brightness": 120, "rgb_color": [255, 149, 0]},
    "light.strip": {"state": "off"},
    "light.candle": {
        "state": "on",
        "brightness": 100,
        "candle": {"low": 20, "high": 60, "interval": 0.8, "gust": 5},
    },
    "light.gone": {"state": "on"},
    "light.porch": {"state": "on"},
    "light.was_unavailable": {"state": None},
}


@pytest.fixture
def lights(hass: HomeAssistant) -> None:
    """Lights for the presets to change; the porch light is unavailable."""
    for entity_id in ("light.lamp", "light.strip", "light.candle", "light.was_unavailable"):
        hass.states.async_set(entity_id, "on", {**DIMMABLE, "brightness": 255})
    hass.states.async_set("light.porch", "unavailable", DIMMABLE)


def _mock_lights(hass: HomeAssistant) -> dict[str, list]:
    return {
        "turn_on": async_mock_service(hass, "light", "turn_on"),
        "turn_off": async_mock_service(hass, "light", "turn_off"),
    }


@pytest.mark.usefixtures("setup_integration", "lights")
async def test_apply_over_websocket(
    hass: HomeAssistant, hass_ws_client, hass_admin_user
) -> None:
    """Applying sets each light, starts candles, and reports what it skipped."""
    calls = _mock_lights(hass)
    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp")  # the preset has no candle here: stopped
    hass.data[DATA_PRESETS].async_save(hass_admin_user.id, {"name": "Movie", "lights": MOVIE})

    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {
            "type": "orb_control/presets/apply",
            "name": "movie",
            # As a card sends it: the lights it shows.
            "entity_id": ["light.lamp", "light.strip", "light.candle", "light.porch",
                          "light.was_unavailable", "light.gone"],
        }
    )
    result = (await ws.receive_json())["result"]
    assert result == {
        "applied": ["light.lamp", "light.strip", "light.candle"],
        "skipped": {
            "light.gone": "not_found",
            "light.porch": "unavailable",
            "light.was_unavailable": "unavailable",
        },
        "failed": {},
    }
    on = {c.data["entity_id"]: c.data for c in calls["turn_on"]}
    assert on["light.lamp"]["brightness"] == 120
    assert on["light.lamp"]["rgb_color"] == [255, 149, 0]
    assert [c.data["entity_id"] for c in calls["turn_off"]] == ["light.strip"]
    assert candles.active() == ["light.candle"]
    assert candles.get_range("light.candle") == (20, 60)
    assert candles.get_flicker("light.candle") == (1.0, 5)  # 0.8 s raised to the minimum
    await candles.async_stop("light.candle", restore=False)

    # Lights the card doesn't show are left alone.
    await ws.send_json_auto_id(
        {"type": "orb_control/presets/apply", "name": "Movie", "entity_id": ["light.strip"]}
    )
    result = (await ws.receive_json())["result"]
    assert result["applied"] == ["light.strip"]
    assert result["skipped"]["light.lamp"] == "not_included"
    assert not candles.active()

    await ws.send_json_auto_id({"type": "orb_control/presets/apply", "name": "Nope"})
    assert (await ws.receive_json())["error"]["code"] == "not_found"


async def _make_person(hass: HomeAssistant, user_id: str | None) -> str:
    assert await async_setup_component(hass, "person", {})
    await hass.async_block_till_done()
    await async_create_person(hass, "Olivia", user_id=user_id)
    await hass.async_block_till_done()
    return "person.olivia"


@pytest.mark.usefixtures("setup_integration", "lights")
async def test_apply_action_with_person(hass: HomeAssistant, hass_admin_user) -> None:
    """The action applies the named person's preset and returns the result."""
    calls = _mock_lights(hass)
    person = await _make_person(hass, hass_admin_user.id)
    hass.data[DATA_PRESETS].async_save(
        hass_admin_user.id, {"name": "Evening", "lights": {"light.lamp": {"state": "off"}}}
    )

    response = await hass.services.async_call(
        DOMAIN,
        "apply_preset",
        {"person": person, "preset": "EVENING"},
        blocking=True,
        return_response=True,
    )
    assert response == {"applied": ["light.lamp"], "skipped": {}, "failed": {}}
    assert [c.data["entity_id"] for c in calls["turn_off"]] == ["light.lamp"]


@pytest.mark.usefixtures("setup_integration", "lights")
async def test_apply_action_uses_caller(hass: HomeAssistant, hass_admin_user) -> None:
    """Without a person, the user who started the action is used."""
    calls = _mock_lights(hass)
    hass.data[DATA_PRESETS].async_save(
        hass_admin_user.id, {"name": "Evening", "lights": {"light.lamp": {"state": "off"}}}
    )
    await hass.services.async_call(
        DOMAIN,
        "apply_preset",
        {"preset": "Evening"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert len(calls["turn_off"]) == 1


@pytest.mark.usefixtures("setup_integration", "lights")
async def test_apply_action_errors(hass: HomeAssistant, hass_admin_user) -> None:
    """Missing users, people and presets, and total failure, are errors."""
    _mock_lights(hass)

    async def apply(data: dict[str, Any]) -> str:
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(DOMAIN, "apply_preset", data, blocking=True)
        return err.value.translation_key

    # No person and no user (as from an automation).
    assert await apply({"preset": "Evening"}) == "no_user"
    assert await apply({"person": "person.nobody", "preset": "Evening"}) == "person_not_found"
    person = await _make_person(hass, None)
    assert await apply({"person": person, "preset": "Evening"}) == "person_without_user"

    hass.states.async_set(
        person, "home", {**hass.states.get(person).attributes, "user_id": hass_admin_user.id}
    )
    assert await apply({"person": person, "preset": "Evening"}) == "preset_not_found"

    # Every light fails: the candle can't run on an on/off-only light.
    hass.states.async_set("light.plug", "on", {"supported_color_modes": ["onoff"]})
    hass.data[DATA_PRESETS].async_save(
        hass_admin_user.id,
        {"name": "Evening", "lights": {"light.plug": {"state": "on", "candle": {"gust": 5}}}},
    )
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "apply_preset", {"person": person, "preset": "Evening"}, blocking=True
        )
    assert not isinstance(err.value, ServiceValidationError)
    assert err.value.translation_key == "preset_failed"
