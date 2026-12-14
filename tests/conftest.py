"""Shared fixtures for Orb Control tests."""

from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.orb_control.const import DOMAIN


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load integrations from custom_components/."""
    return


@pytest.fixture
async def setup_integration(hass: HomeAssistant):
    """Set up Orb Control and return the mock used to register the card's JS URL."""
    with patch("custom_components.orb_control.add_extra_js_url") as add_js:
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
    return add_js
