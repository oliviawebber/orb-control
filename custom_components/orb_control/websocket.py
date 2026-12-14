"""Websocket commands the Orb Control card uses for selections and candle effects."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
import homeassistant.helpers.config_validation as cv
from homeassistant.loader import async_get_integration

from .candle import DATA_CANDLES, CandleError
from .const import DEFAULT_SELECTION, DOMAIN
from .selection import DATA_SELECTIONS

SELECTION_KEY = vol.All(cv.string, vol.Length(min=1, max=64))
BRIGHTNESS_PCT = vol.All(vol.Coerce(int), vol.Range(min=1, max=100))


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register the selection commands."""
    websocket_api.async_register_command(hass, ws_info)
    websocket_api.async_register_command(hass, ws_get_selection)
    websocket_api.async_register_command(hass, ws_set_selection)
    websocket_api.async_register_command(hass, ws_subscribe_selection)
    websocket_api.async_register_command(hass, ws_set_candle)
    websocket_api.async_register_command(hass, ws_set_candle_range)
    websocket_api.async_register_command(hass, ws_subscribe_candles)


@websocket_api.websocket_command({vol.Required("type"): "orb_control/info"})
@websocket_api.async_response
async def ws_info(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the version of the integration Home Assistant is running.

    The card compares it with its own version to spot a stale cached copy.
    """
    integration = await async_get_integration(hass, DOMAIN)
    connection.send_result(msg["id"], {"version": str(integration.version)})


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


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/candle/set",
        vol.Required("entity_id"): cv.entity_domain("light"),
        vol.Required("enabled"): bool,
        vol.Inclusive("low", "range"): BRIGHTNESS_PCT,
        vol.Inclusive("high", "range"): BRIGHTNESS_PCT,
    }
)
@websocket_api.async_response
async def ws_set_candle(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Turn the candle effect on or off for one light."""
    candles = hass.data[DATA_CANDLES]
    try:
        if msg["enabled"]:
            candles.async_start(msg["entity_id"], msg.get("low"), msg.get("high"))
        else:
            await candles.async_stop(msg["entity_id"])
    except CandleError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/candle/range",
        vol.Required("entity_id"): cv.entity_domain("light"),
        vol.Required("low"): BRIGHTNESS_PCT,
        vol.Required("high"): BRIGHTNESS_PCT,
    }
)
@callback
def ws_set_candle_range(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Set the brightness percent a light's candle effect flickers between."""
    try:
        hass.data[DATA_CANDLES].async_set_range(msg["entity_id"], msg["low"], msg["high"])
    except CandleError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): "orb_control/candle/subscribe"}
)
@callback
def ws_subscribe_candles(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send active lights and ranges now and again every time they change."""
    candles = hass.data[DATA_CANDLES]

    @callback
    def forward(entity_ids: list[str]) -> None:
        ranges = {
            eid: {"low": low, "high": high}
            for eid, (low, high) in candles.ranges().items()
        }
        connection.send_message(
            websocket_api.event_message(
                msg["id"], {"entity_ids": entity_ids, "ranges": ranges}
            )
        )

    connection.subscriptions[msg["id"]] = candles.async_add_listener(forward)
    connection.send_result(msg["id"])
    forward(candles.active())
