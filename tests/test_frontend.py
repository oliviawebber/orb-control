"""Tests for serving the Orb Control card."""

from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from custom_components.orb_control.const import DOMAIN


async def test_card_url_registered(
    hass: HomeAssistant, setup_integration: MagicMock
) -> None:
    """The card is loaded on every dashboard, with a cache-busting version."""
    version = (await async_get_integration(hass, DOMAIN)).version
    setup_integration.assert_called_once_with(
        hass, f"/orb_control_static/orb-control-card.js?v={version}"
    )


async def test_card_served(hass: HomeAssistant, setup_integration, hass_client) -> None:
    """The card's JavaScript is served over HTTP."""
    client = await hass_client()
    resp = await client.get("/orb_control_static/orb-control-card.js")
    assert resp.status == 200
    assert "customElements.define" in await resp.text()
