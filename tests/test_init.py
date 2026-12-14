"""Tests for setting up Orb Control."""

from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.orb_control.const import DOMAIN, LEGACY_SELECTION_STORAGE_KEY


async def test_removes_legacy_selection_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Selections saved by older versions are deleted: browsers keep their own now."""
    hass_storage[LEGACY_SELECTION_STORAGE_KEY] = {
        "version": 1,
        "key": LEGACY_SELECTION_STORAGE_KEY,
        "data": {"selections": {"default": ["light.sofa_lamp"]}},
    }
    with patch("custom_components.orb_control.add_extra_js_url"):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    assert LEGACY_SELECTION_STORAGE_KEY not in hass_storage
