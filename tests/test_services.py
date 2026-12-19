"""Tests for the candle effect actions used by scripts and automations."""

import pytest
from pytest_homeassistant_custom_component.common import async_mock_service
import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar, entity_registry as er

from custom_components.orb_control import candle
from custom_components.orb_control.candle import DATA_CANDLES
from custom_components.orb_control.const import DOMAIN

DIMMABLE = {"supported_color_modes": ["brightness"]}
ON_OFF_ONLY = {"supported_color_modes": ["onoff"]}


@pytest.fixture(autouse=True)
def slow_flicker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the effect from stepping during a test; only start/stop matter here."""
    monkeypatch.setattr(candle, "DEFAULT_INTERVAL", 60)


@pytest.fixture
def turn_on_calls(hass: HomeAssistant, setup_integration) -> list[ServiceCall]:
    """Record light.turn_on calls instead of controlling real lights."""
    return async_mock_service(hass, "light", "turn_on")


@pytest.mark.usefixtures("turn_on_calls")
async def test_start_and_stop(hass: HomeAssistant) -> None:
    """start_candle applies the given settings; stop_candle restores brightness."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 200})
    candles = hass.data[DATA_CANDLES]

    response = await hass.services.async_call(
        DOMAIN,
        "start_candle",
        {"entity_id": "light.lamp", "low": 20, "high": 60, "interval": 2, "gust": 25},
        blocking=True,
        return_response=True,
    )
    assert response == {"started": ["light.lamp"], "skipped": {}}
    assert candles.is_active("light.lamp")
    assert candles.get_range("light.lamp") == (20, 60)
    assert candles.get_flicker("light.lamp") == (2.0, 25)

    await hass.services.async_call(
        DOMAIN, "stop_candle", {"entity_id": "light.lamp"}, blocking=True
    )
    assert not candles.is_active("light.lamp")


async def test_stop_without_restore(
    hass: HomeAssistant, turn_on_calls: list[ServiceCall]
) -> None:
    """With restore off, stopping leaves the brightness alone."""
    hass.states.async_set("light.lamp", "on", {**DIMMABLE, "brightness": 200})
    await hass.services.async_call(
        DOMAIN, "start_candle", {"entity_id": "light.lamp"}, blocking=True
    )
    calls_before = len(turn_on_calls)

    await hass.services.async_call(
        DOMAIN,
        "stop_candle",
        {"entity_id": "light.lamp", "restore": False},
        blocking=True,
    )
    assert not hass.data[DATA_CANDLES].is_active("light.lamp")
    assert len(turn_on_calls) == calls_before


@pytest.mark.usefixtures("turn_on_calls")
async def test_targets_area_and_skips_unsupported(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """An area target reaches its lights; ones that can't flicker are skipped."""
    area = area_registry.async_create("Living room")
    for object_id, attrs in (("lamp", DIMMABLE), ("plug", ON_OFF_ONLY)):
        entry = entity_registry.async_get_or_create(
            "light", "test", object_id, suggested_object_id=object_id
        )
        entity_registry.async_update_entity(entry.entity_id, area_id=area.id)
        hass.states.async_set(entry.entity_id, "on", attrs)

    response = await hass.services.async_call(
        DOMAIN,
        "start_candle",
        {"area_id": area.id},
        blocking=True,
        return_response=True,
    )
    assert response == {
        "started": ["light.lamp"],
        "skipped": {"light.plug": "not_supported"},
    }
    assert hass.data[DATA_CANDLES].active() == ["light.lamp"]


@pytest.mark.usefixtures("turn_on_calls")
async def test_errors(hass: HomeAssistant) -> None:
    """Bad ranges, no lights, or only unsupported lights raise errors."""
    hass.states.async_set("light.plug", "on", ON_OFF_ONLY)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "start_candle",
            {"entity_id": "light.plug", "low": 60, "high": 20},
            blocking=True,
        )
    assert err.value.translation_key == "invalid_range"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "start_candle", {"entity_id": "light.plug"}, blocking=True
        )
    assert err.value.translation_key == "none_started"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "start_candle", {"entity_id": "switch.fan"}, blocking=True
        )
    assert err.value.translation_key == "no_lights"

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "start_candle",
            {"entity_id": "light.plug", "low": 20},  # high missing
            blocking=True,
        )

    assert hass.data[DATA_CANDLES].active() == []
