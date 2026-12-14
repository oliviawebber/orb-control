"""Tests for serving the Orb Control card and sidebar panel."""

from unittest.mock import MagicMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.frontend import DATA_PANELS
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from custom_components.orb_control.const import (
    DEFAULT_SELECTION,
    DOMAIN,
    PANEL_URL_PATH,
)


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


async def _setup_entry(hass: HomeAssistant, host: str) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={"host": host, "name": host})
    entry.add_to_hass(hass)
    with patch("custom_components.orb_control.add_extra_js_url"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_sidebar_panel_registered(hass: HomeAssistant) -> None:
    """Setting up an entry adds the panel to the sidebar."""
    await _setup_entry(hass, "orb-1")
    version = (await async_get_integration(hass, DOMAIN)).version

    panel = hass.data[DATA_PANELS][PANEL_URL_PATH]
    assert panel.sidebar_title == "Orb Control"
    assert panel.sidebar_icon == "mdi:lightbulb-group"
    assert not panel.require_admin
    assert panel.config["selection"] == DEFAULT_SELECTION
    assert panel.config["_panel_custom"]["name"] == "orb-control-panel"
    assert panel.config["_panel_custom"]["module_url"] == (
        f"/orb_control_static/orb-control-card.js?v={version}"
    )


async def test_sidebar_panel_removed_with_last_entry(hass: HomeAssistant) -> None:
    """The panel is shared by all entries and removed when the last one unloads."""
    first = await _setup_entry(hass, "orb-1")
    second = await _setup_entry(hass, "orb-2")  # must not fail on the existing panel

    assert await hass.config_entries.async_unload(first.entry_id)
    assert PANEL_URL_PATH in hass.data[DATA_PANELS]

    assert await hass.config_entries.async_unload(second.entry_id)
    assert PANEL_URL_PATH not in hass.data[DATA_PANELS]

    # Reloading brings it back.
    assert await hass.config_entries.async_setup(first.entry_id)
    assert PANEL_URL_PATH in hass.data[DATA_PANELS]
