"""The Orb Control integration."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components import panel_custom
from homeassistant.components.frontend import (
    DATA_PANELS,
    add_extra_js_url,
    async_remove_panel,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .candle import DATA_CANDLES, CandleManager
from .const import (
    CARD_FILENAME,
    DEFAULT_SELECTION,
    DOMAIN,
    FRONTEND_URL_BASE,
    LEGACY_SELECTION_STORAGE_KEY,
    LEGACY_SELECTION_STORAGE_VERSION,
    PANEL_COMPONENT,
    PANEL_ICON,
    PANEL_TITLE,
    PANEL_URL_PATH,
)
from .presets import DATA_PRESETS, PresetManager
from .services import async_register_services
from .websocket import async_register_websocket_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# Add platforms here as they are implemented, e.g. Platform.LIGHT, Platform.SENSOR.
PLATFORMS: list[Platform] = []


async def _async_module_url(hass: HomeAssistant) -> str:
    """Return the URL of the frontend module (card and panel).

    The version query string busts the browser cache after an update.
    """
    integration = await async_get_integration(hass, DOMAIN)
    return f"{FRONTEND_URL_BASE}/{CARD_FILENAME}?v={integration.version}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Load candle effects and presets, and serve the Orb Control card."""
    # Selections are kept by each browser now; drop the file older versions saved.
    await Store(
        hass, LEGACY_SELECTION_STORAGE_VERSION, LEGACY_SELECTION_STORAGE_KEY
    ).async_remove()
    candles = CandleManager(hass)
    await candles.async_load()
    hass.data[DATA_CANDLES] = candles
    presets = PresetManager(hass)
    await presets.async_load()
    hass.data[DATA_PRESETS] = presets
    async_register_websocket_commands(hass)
    async_register_services(hass)

    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                FRONTEND_URL_BASE,
                str(Path(__file__).parent / "frontend"),
                cache_headers=True,
            )
        ]
    )
    add_extra_js_url(hass, await _async_module_url(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Orb Control from a config entry."""
    # One sidebar panel is shared by all entries.
    if PANEL_URL_PATH not in hass.data.get(DATA_PANELS, {}):
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_URL_PATH,
            webcomponent_name=PANEL_COMPONENT,
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            module_url=await _async_module_url(hass),
            config={"selection": DEFAULT_SELECTION},
            require_admin=False,
        )

    # Restart candle effects once every light has been set up.
    @callback
    def _resume_candles(hass: HomeAssistant) -> None:
        hass.data[DATA_CANDLES].async_resume()

    entry.async_on_unload(async_at_started(hass, _resume_candles))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False

    # Remove the sidebar panel and pause candle effects (they resume when an
    # entry is set up again) when the last entry goes away.
    if not any(
        other.state is ConfigEntryState.LOADED
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    ):
        async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
        hass.data[DATA_CANDLES].async_pause()
    return True
