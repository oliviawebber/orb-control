"""Presets: named snapshots of lights, saved per Home Assistant user.

Each user has their own list, so their presets follow them to every device
they log in on, and other users don't see them. The card saves them; the
integration stores them, tells open cards when they change, and applies
them, both for the card and for the ``orb_control.apply_preset`` action.

A preset is ``{"name", "saved", "lights": {entity_id: settings}}``, where
settings is ``{"state": "on" | "off" | None, "brightness"?, "rgb_color"?,
"color_temp_kelvin"?, "candle"?: {"low", "high", "interval", "gust"}}``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
import logging
from typing import Any

import voluptuous as vol

from homeassistant.auth import EVENT_USER_REMOVED
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    DOMAIN as LIGHT_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .candle import DATA_CANDLES, MIN_INTERVAL, CandleError
from .const import DOMAIN, PRESET_STORAGE_KEY, PRESET_STORAGE_VERSION

_LOGGER = logging.getLogger(__name__)

DATA_PRESETS: HassKey[PresetManager] = HassKey(f"{DOMAIN}_presets")

# Must match PRESET_NAME_MAX in the card.
PRESET_NAME_MAX = 40
# Generous limits that keep one user from filling the storage file.
MAX_PRESETS = 200
MAX_LIGHTS = 500

PresetListener = Callable[[list[dict[str, Any]]], None]

_PCT = vol.All(vol.Coerce(int), vol.Range(min=1, max=100))
_BYTE = vol.All(vol.Coerce(int), vol.Range(min=0, max=255))

LIGHT_SETTINGS_SCHEMA = vol.Schema(
    {
        vol.Required("state"): vol.Any("on", "off", None),
        vol.Optional("brightness"): _BYTE,
        vol.Optional("rgb_color"): vol.All(
            [_BYTE], vol.Length(min=3, max=3)
        ),
        vol.Optional("color_temp_kelvin"): vol.All(
            vol.Coerce(int), vol.Range(min=1000, max=20000)
        ),
        vol.Optional("candle"): vol.Schema(
            {
                vol.Optional("low"): _PCT,
                vol.Optional("high"): _PCT,
                # Not range-checked: presets saved before 0.0.17 may hold 0.8 s,
                # and the card raises it to today's minimum when applying.
                vol.Optional("interval"): vol.All(
                    vol.Coerce(float), vol.Range(min=0, max=60)
                ),
                vol.Optional("gust"): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=100)
                ),
            }
        ),
    }
)

PRESET_SCHEMA = vol.Schema(
    {
        vol.Required("name"): vol.All(
            str, vol.Strip, vol.Length(min=1, max=PRESET_NAME_MAX)
        ),
        vol.Required("lights"): vol.All(
            vol.Schema({cv.entity_domain("light"): LIGHT_SETTINGS_SCHEMA}),
            vol.Length(min=1, max=MAX_LIGHTS),
        ),
        # When it was first saved; the integration fills it in if missing.
        vol.Optional("saved"): vol.All(str, cv.datetime),
    }
)


class PresetError(Exception):
    """Raised when a preset can't be saved."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize the error."""
        super().__init__(message)
        self.code = code


def _same_name(a: str, b: str) -> bool:
    """Names match ignoring case, as the card compares them."""
    return a.casefold() == b.casefold()


def _normalize(preset: dict[str, Any]) -> dict[str, Any]:
    """Return a validated preset ready to store, with "saved" as ISO text."""
    preset = PRESET_SCHEMA(preset)
    saved: datetime = preset.get("saved") or dt_util.utcnow()
    return {**preset, "saved": saved.isoformat()}


class PresetManager:
    """Store each user's presets and tell their open cards about changes."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the manager."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, PRESET_STORAGE_VERSION, PRESET_STORAGE_KEY, private=True
        )
        # User ID -> presets, sorted by name.
        self._presets: dict[str, list[dict[str, Any]]] = {}
        self._listeners: dict[str, list[PresetListener]] = {}

    async def async_load(self) -> None:
        """Load saved presets and forget those of users who get removed."""
        data = await self._store.async_load()
        if data:
            self._presets = data["users"]
        self.hass.bus.async_listen(EVENT_USER_REMOVED, self._async_user_removed)

    @callback
    def get(self, user_id: str) -> list[dict[str, Any]]:
        """Return a user's presets, sorted by name."""
        return list(self._presets.get(user_id, []))

    @callback
    def find(self, user_id: str, name: str) -> dict[str, Any] | None:
        """Return the user's preset with this name (any case), if there is one."""
        return next(
            (p for p in self._presets.get(user_id, []) if _same_name(p["name"], name)),
            None,
        )

    @callback
    def async_save(self, user_id: str, preset: dict[str, Any]) -> dict[str, Any]:
        """Save a preset, replacing any of the user's with the same name.

        Returns the preset as stored.
        """
        preset = _normalize(preset)
        others = [p for p in self.get(user_id) if not _same_name(p["name"], preset["name"])]
        if len(others) >= MAX_PRESETS:
            raise PresetError(
                "too_many_presets", f"You can save up to {MAX_PRESETS} presets"
            )
        self._set(user_id, [*others, preset])
        return preset

    @callback
    def async_delete(self, user_id: str, name: str) -> bool:
        """Delete a user's preset by name; False if they had none by that name."""
        presets = self.get(user_id)
        kept = [p for p in presets if p["name"] != name]
        if len(kept) == len(presets):
            return False
        self._set(user_id, kept)
        return True

    @callback
    def async_import(self, user_id: str, presets: list[Any]) -> int:
        """Add presets saved elsewhere (e.g. in a browser) to the user's own.

        A preset whose name the user already has is left out, so importing
        the same list twice changes nothing; invalid ones are left out too.
        Returns how many were added.
        """
        current = self.get(user_id)
        added = 0
        for raw in presets:
            if len(current) >= MAX_PRESETS:
                break
            try:
                preset = _normalize(raw)
            except vol.Invalid:
                continue
            if any(_same_name(p["name"], preset["name"]) for p in current):
                continue
            current.append(preset)
            added += 1
        if added:
            self._set(user_id, current)
        return added

    @callback
    def async_add_listener(self, user_id: str, listener: PresetListener) -> CALLBACK_TYPE:
        """Call ``listener`` with the user's presets whenever they change."""
        self._listeners.setdefault(user_id, []).append(listener)

        @callback
        def remove() -> None:
            self._listeners[user_id].remove(listener)
            if not self._listeners[user_id]:
                del self._listeners[user_id]

        return remove

    # ---- internals -------------------------------------------------------

    @callback
    def _set(self, user_id: str, presets: list[dict[str, Any]]) -> None:
        if presets:
            self._presets[user_id] = sorted(presets, key=lambda p: p["name"].casefold())
        else:
            self._presets.pop(user_id, None)
        self._store.async_delay_save(lambda: {"users": self._presets}, 1)
        for listener in list(self._listeners.get(user_id, [])):
            listener(self.get(user_id))

    @callback
    def _async_user_removed(self, event: Event) -> None:
        user_id = event.data["user_id"]
        if user_id in self._presets:
            self._set(user_id, [])


# Why a light in a preset wasn't applied.
SKIP_NOT_INCLUDED = "not_included"  # left out by the caller (not on the card)
SKIP_NOT_FOUND = "not_found"  # removed from Home Assistant
SKIP_UNAVAILABLE = "unavailable"  # unavailable now, or when the preset was saved


async def async_apply_preset(
    hass: HomeAssistant,
    preset: dict[str, Any],
    entity_ids: list[str] | None = None,
    context: Context | None = None,
) -> dict[str, Any]:
    """Put each of a preset's lights back as it was saved.

    With ``entity_ids``, only those of the preset's lights are changed.
    Lights that are missing or unavailable are skipped. A light that fails
    doesn't stop the rest. Returns ``{"applied": [...], "skipped": {entity_id:
    reason}, "failed": {entity_id: message}}``.
    """
    candles = hass.data[DATA_CANDLES]
    lights: dict[str, dict[str, Any]] = preset["lights"]
    skipped: dict[str, str] = {}
    failed: dict[str, str] = {}
    usable: list[str] = []
    for entity_id, light in lights.items():
        state = hass.states.get(entity_id)
        if entity_ids is not None and entity_id not in entity_ids:
            skipped[entity_id] = SKIP_NOT_INCLUDED
        elif state is None:
            skipped[entity_id] = SKIP_NOT_FOUND
        elif light["state"] is None or state.state == STATE_UNAVAILABLE:
            skipped[entity_id] = SKIP_UNAVAILABLE
        else:
            usable.append(entity_id)

    async def attempt(entity_id: str, coro: Coroutine[Any, Any, Any]) -> None:
        try:
            await coro
        except (HomeAssistantError, vol.Invalid) as err:
            failed.setdefault(entity_id, str(err) or type(err).__name__)

    # 1. Stop candle effects the preset doesn't have; this restores brightness.
    await asyncio.gather(
        *(
            candles.async_stop(entity_id)
            for entity_id in usable
            if candles.is_active(entity_id) and not lights[entity_id].get("candle")
        )
    )

    # 2. On/off, brightness and color.
    def light_call(entity_id: str) -> Coroutine[Any, Any, Any]:
        light = lights[entity_id]
        data: dict[str, Any] = {ATTR_ENTITY_ID: entity_id}
        if light["state"] == "off":
            service = SERVICE_TURN_OFF
        else:
            service = SERVICE_TURN_ON
            if light.get("brightness") is not None:
                data[ATTR_BRIGHTNESS] = light["brightness"]
            if light.get("color_temp_kelvin") is not None:
                data[ATTR_COLOR_TEMP_KELVIN] = light["color_temp_kelvin"]
            elif light.get("rgb_color"):
                data[ATTR_RGB_COLOR] = light["rgb_color"]
        return hass.services.async_call(
            LIGHT_DOMAIN, service, data, blocking=True, context=context
        )

    await asyncio.gather(
        *(attempt(entity_id, light_call(entity_id)) for entity_id in usable)
    )

    # 3. Candle effects.
    for entity_id in usable:
        if not (candle := lights[entity_id].get("candle")):
            continue
        low, high = candle.get("low"), candle.get("high")
        if low is None or high is None:
            low = high = None
        interval = candle.get("interval")
        try:
            candles.async_start(
                entity_id,
                low,
                high,
                # Presets saved before 0.0.17 may hold 0.8 s.
                interval=None if interval is None else max(MIN_INTERVAL, interval),
                gust=candle.get("gust"),
            )
        except CandleError as err:
            failed.setdefault(entity_id, str(err))

    return {
        "applied": [eid for eid in usable if eid not in failed],
        "skipped": skipped,
        "failed": failed,
    }
