"""Presets: named snapshots of lights, saved per Home Assistant user.

Each user has their own list, so their presets follow them to every device
they log in on, and other users don't see them. The card saves and applies
them; the integration only stores them and tells open cards when they change.

A preset is ``{"name", "saved", "lights": {entity_id: settings}}``, where
settings is ``{"state": "on" | "off" | None, "brightness"?, "rgb_color"?,
"color_temp_kelvin"?, "candle"?: {"low", "high", "interval", "gust"}}``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import voluptuous as vol

from homeassistant.auth import EVENT_USER_REMOVED
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, PRESET_STORAGE_KEY, PRESET_STORAGE_VERSION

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
