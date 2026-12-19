"""Websocket commands the Orb Control card uses for candle effects, presets and its version check."""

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
from .presets import DATA_PRESETS, PresetError, async_apply_preset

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
    websocket_api.async_register_command(hass, ws_subscribe_presets)
    websocket_api.async_register_command(hass, ws_save_preset)
    websocket_api.async_register_command(hass, ws_delete_preset)
    websocket_api.async_register_command(hass, ws_import_presets)
    websocket_api.async_register_command(hass, ws_apply_preset)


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


# ---- presets: each command acts on the presets of the user who sends it ----


@websocket_api.websocket_command(
    {vol.Required("type"): "orb_control/presets/subscribe"}
)
@callback
def ws_subscribe_presets(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the user's presets now and again whenever they change."""
    presets = hass.data[DATA_PRESETS]
    user_id = connection.user.id

    @callback
    def forward(user_presets: list[dict[str, Any]]) -> None:
        connection.send_message(
            websocket_api.event_message(msg["id"], {"presets": user_presets})
        )

    connection.subscriptions[msg["id"]] = presets.async_add_listener(user_id, forward)
    connection.send_result(msg["id"])
    forward(presets.get(user_id))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/presets/save",
        # Checked in full by the preset manager.
        vol.Required("preset"): dict,
    }
)
@callback
def ws_save_preset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save a preset, replacing the user's preset with the same name."""
    try:
        preset = hass.data[DATA_PRESETS].async_save(connection.user.id, msg["preset"])
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid_format", f"Invalid preset: {err}")
        return
    except PresetError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], {"preset": preset})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/presets/delete",
        vol.Required("name"): str,
    }
)
@callback
def ws_delete_preset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Delete one of the user's presets by name."""
    if not hass.data[DATA_PRESETS].async_delete(connection.user.id, msg["name"]):
        connection.send_error(msg["id"], "not_found", f"No preset named {msg['name']}")
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/presets/import",
        vol.Required("presets"): list,
    }
)
@callback
def ws_import_presets(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Add presets a browser kept before they were saved per user.

    Names the user already has are skipped, so a second import is harmless.
    """
    added = hass.data[DATA_PRESETS].async_import(connection.user.id, msg["presets"])
    connection.send_result(msg["id"], {"added": added})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "orb_control/presets/apply",
        vol.Required("name"): str,
        # Only change these of the preset's lights, e.g. the ones on a card.
        vol.Optional("entity_id"): cv.entities_domain("light"),
    }
)
@websocket_api.async_response
async def ws_apply_preset(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Put the lights of one of the user's presets back as they were saved."""
    preset = hass.data[DATA_PRESETS].find(connection.user.id, msg["name"])
    if preset is None:
        connection.send_error(msg["id"], "not_found", f"No preset named {msg['name']}")
        return
    result = await async_apply_preset(
        hass, preset, msg.get("entity_id"), connection.context(msg)
    )
    connection.send_result(msg["id"], result)
