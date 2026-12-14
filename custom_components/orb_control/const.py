"""Constants for the Orb Control integration."""

DOMAIN = "orb_control"
DEFAULT_NAME = "Orb Control"

# URL the bundled frontend files are served from.
FRONTEND_URL_BASE = "/orb_control_static"
CARD_FILENAME = "orb-control-card.js"

# Light selections chosen in the card, persisted in .storage/.
STORAGE_KEY = "orb_control.selections"
STORAGE_VERSION = 1
DEFAULT_SELECTION = "default"

# Sidebar panel.
PANEL_URL_PATH = "orb-control"
PANEL_COMPONENT = "orb-control-panel"
PANEL_TITLE = "Orb Control"
PANEL_ICON = "mdi:lightbulb-group"

# Candle effects, persisted in .storage/ so they resume after a restart.
CANDLE_STORAGE_KEY = "orb_control.candles"
CANDLE_STORAGE_VERSION = 2
