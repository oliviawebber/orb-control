"""Constants for the Orb Control integration."""

DOMAIN = "orb_control"
DEFAULT_NAME = "Orb Control"

# URL the bundled frontend files are served from.
FRONTEND_URL_BASE = "/orb_control_static"
CARD_FILENAME = "orb-control-card.js"

# Light selections used to be stored here; now each browser keeps its own.
# The old file is removed at startup.
LEGACY_SELECTION_STORAGE_KEY = "orb_control.selections"
LEGACY_SELECTION_STORAGE_VERSION = 1
# Name of the selection the sidebar panel uses (the card's default too).
DEFAULT_SELECTION = "default"

# Sidebar panel.
PANEL_URL_PATH = "orb-control"
PANEL_COMPONENT = "orb-control-panel"
PANEL_TITLE = "Orb Control"
PANEL_ICON = "mdi:lightbulb-group"

# Candle effects, persisted in .storage/ so they resume after a restart.
CANDLE_STORAGE_KEY = "orb_control.candles"
CANDLE_STORAGE_VERSION = 2

# Actions for scripts and automations.
SERVICE_START_CANDLE = "start_candle"
SERVICE_STOP_CANDLE = "stop_candle"
ATTR_LOW = "low"
ATTR_HIGH = "high"
ATTR_INTERVAL = "interval"
ATTR_GUST = "gust"
ATTR_RESTORE = "restore"
SERVICE_APPLY_PRESET = "apply_preset"
ATTR_PERSON = "person"
ATTR_PRESET = "preset"

# Presets, saved per Home Assistant user in .storage/.
PRESET_STORAGE_KEY = "orb_control.presets"
PRESET_STORAGE_VERSION = 1
