"""Websocket commands the Orb Control card uses to share its selection."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
import homeassistant.helpers.config_validation as cv

from .const import DEFAULT_SELECTION
from .selection import DATA_SELECTIONS

SELECTION_KEY = vol.All(cv.string, vol.Length(min=1, max=64))


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register the selection commands."""
    websocket_api.async_register_command(hass, ws_get_selection)
    websocket_api.async_register_command(hass, ws_set_selection)
    websocket_api.async_register_command(hass, ws_subscribe_selection)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/selection/get",
        vol.Optional("key", default=DEFAULT_SELECTION): SELECTION_KEY,
    }
)
@callback
def ws_get_selection(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the entity IDs in a selection."""
    connection.send_result(
        msg["id"], {"entity_ids": hass.data[DATA_SELECTIONS].get(msg["key"])}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/selection/set",
        vol.Optional("key", default=DEFAULT_SELECTION): SELECTION_KEY,
        vol.Required("entity_ids"): cv.entities_domain("light"),
    }
)
@callback
def ws_set_selection(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Replace the entity IDs in a selection."""
    hass.data[DATA_SELECTIONS].async_set(msg["key"], msg["entity_ids"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/selection/subscribe",
        vol.Optional("key", default=DEFAULT_SELECTION): SELECTION_KEY,
    }
)
@callback
def ws_subscribe_selection(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the selection now and again every time it changes."""
    manager = hass.data[DATA_SELECTIONS]

    @callback
    def forward(entity_ids: list[str]) -> None:
        connection.send_message(
            websocket_api.event_message(msg["id"], {"entity_ids": entity_ids})
        )

    connection.subscriptions[msg["id"]] = manager.async_add_listener(
        msg["key"], forward
    )
    connection.send_result(msg["id"])
    forward(manager.get(msg["key"]))
