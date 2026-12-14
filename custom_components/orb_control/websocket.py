"""Websocket commands the Orb Control card uses for candle effects and its version check."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
import homeassistant.helpers.config_validation as cv
from homeassistant.loader import async_get_integration

from .candle import (
    DATA_CANDLES,
    MAX_INTERVAL,
    MIN_INTERVAL,
    CandleError,
    validate_range,
)
from .const import DOMAIN

BRIGHTNESS_PCT = vol.All(vol.Coerce(int), vol.Range(min=1, max=100))
INTERVAL = vol.All(vol.Coerce(float), vol.Range(min=MIN_INTERVAL, max=MAX_INTERVAL))
GUST_PCT = vol.All(vol.Coerce(int), vol.Range(min=0, max=100))


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register the Orb Control websocket commands."""
    websocket_api.async_register_command(hass, ws_info)
    websocket_api.async_register_command(hass, ws_set_candle)
    websocket_api.async_register_command(hass, ws_set_candle_range)
    websocket_api.async_register_command(hass, ws_set_candle_flicker)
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
        vol.Required("type"): "orb_control/candle/set",
        # One light or a list, e.g. every selected light.
        vol.Required("entity_id"): cv.entities_domain("light"),
        vol.Required("enabled"): bool,
        vol.Inclusive("low", "range"): BRIGHTNESS_PCT,
        vol.Inclusive("high", "range"): BRIGHTNESS_PCT,
        vol.Optional("interval"): INTERVAL,
        vol.Optional("gust"): GUST_PCT,
    }
)
@websocket_api.async_response
async def ws_set_candle(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Turn the candle effect on or off for one or more lights.

    Lights that can't run the effect (missing, or not dimmable) are skipped
    and listed in the result, so one on/off-only light in a selection doesn't
    stop the rest.
    """
    candles = hass.data[DATA_CANDLES]
    low, high = msg.get("low"), msg.get("high")
    skipped: dict[str, str] = {}

    if msg["enabled"]:
        if low is not None and high is not None:
            try:
                validate_range(low, high)
            except CandleError as err:
                connection.send_error(msg["id"], err.code, str(err))
                return
        for entity_id in msg["entity_id"]:
            try:
                candles.async_start(
                    entity_id,
                    low,
                    high,
                    interval=msg.get("interval"),
                    gust=msg.get("gust"),
                )
            except CandleError as err:
                skipped[entity_id] = err.code
    else:
        await asyncio.gather(
            *(candles.async_stop(entity_id) for entity_id in msg["entity_id"])
        )
    connection.send_result(msg["id"], {"skipped": skipped})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/candle/range",
        vol.Required("entity_id"): cv.entities_domain("light"),
        vol.Required("low"): BRIGHTNESS_PCT,
        vol.Required("high"): BRIGHTNESS_PCT,
    }
)
@callback
def ws_set_candle_range(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Set the brightness percent the candle effect flickers between.

    Applies to every light given, whether or not its effect is on.
    """
    try:
        validate_range(msg["low"], msg["high"])
    except CandleError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    candles = hass.data[DATA_CANDLES]
    for entity_id in msg["entity_id"]:
        candles.async_set_range(entity_id, msg["low"], msg["high"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/candle/flicker",
        vol.Required("entity_id"): cv.entities_domain("light"),
        vol.Optional("interval"): INTERVAL,
        vol.Optional("gust"): GUST_PCT,
    }
)
@callback
def ws_set_candle_flicker(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Set the seconds between brightness changes and/or the gust chance.

    Applies to every light given, whether or not its effect is on. A value
    left out keeps each light's current one.
    """
    if "interval" not in msg and "gust" not in msg:
        connection.send_error(
            msg["id"], "invalid_format", "Give interval, gust, or both"
        )
        return
    candles = hass.data[DATA_CANDLES]
    for entity_id in msg["entity_id"]:
        candles.async_set_flicker(entity_id, msg.get("interval"), msg.get("gust"))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): "orb_control/candle/subscribe"}
)
@callback
def ws_subscribe_candles(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send active lights and their settings now and again when they change."""
    candles = hass.data[DATA_CANDLES]

    @callback
    def forward(entity_ids: list[str]) -> None:
        ranges = {
            eid: {"low": low, "high": high}
            for eid, (low, high) in candles.ranges().items()
        }
        flicker = {
            eid: {"interval": interval, "gust": gust}
            for eid, (interval, gust) in candles.flicker().items()
        }
        connection.send_message(
            websocket_api.event_message(
                msg["id"],
                {"entity_ids": entity_ids, "ranges": ranges, "flicker": flicker},
            )
        )

    connection.subscriptions[msg["id"]] = candles.async_add_listener(forward)
    connection.send_result(msg["id"])
    forward(candles.active())
