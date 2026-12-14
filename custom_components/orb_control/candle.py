"""Candle effect: randomly raise and lower a light's brightness.

The effect runs in Home Assistant, not the browser, so it keeps going with
the dashboard closed and resumes after a restart. Other code in the
integration can control it through ``hass.data``::

    from .candle import DATA_CANDLES

    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp")
    await candles.async_stop("light.lamp")
    candles.is_active("light.lamp")
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
import random
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_SUPPORTED_COLOR_MODES,
    ATTR_TRANSITION,
    DOMAIN as LIGHT_DOMAIN,
    brightness_supported,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import CANDLE_STORAGE_KEY, CANDLE_STORAGE_VERSION, DOMAIN

_LOGGER = logging.getLogger(__name__)

DATA_CANDLES: HassKey[CandleManager] = HassKey(f"{DOMAIN}_candles")

# Brightness to flicker around when the light is off as the effect starts.
DEFAULT_BASE_BRIGHTNESS = 180
# Seconds between brightness changes; each change fades over the same time.
# Many lights (especially Zigbee and cloud lights) cope badly with faster updates.
MIN_INTERVAL = 0.4
MAX_INTERVAL = 1.2
# Brightness range as a fraction of the base brightness.
MIN_LEVEL = 0.45
MAX_LEVEL = 1.0
# Chance of a deeper dip on each step, like a draught catching the flame.
GUST_CHANCE = 0.1
# Seconds to wait before trying again after the light fails to respond.
RETRY_DELAY = 5.0

CandleListener = Callable[[list[str]], None]


class CandleError(Exception):
    """Raised when the effect can't run on a light."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize the error."""
        super().__init__(message)
        self.code = code


@dataclass
class _Running:
    task: asyncio.Task[None]
    unsub_state: CALLBACK_TYPE


class CandleManager:
    """Start, stop and persist candle effects."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the manager."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, CANDLE_STORAGE_VERSION, CANDLE_STORAGE_KEY
        )
        # Lights with the effect on, and the brightness each flickers around.
        self._bases: dict[str, int] = {}
        self._running: dict[str, _Running] = {}
        self._listeners: list[CandleListener] = []
        # Marks our own service calls in the logbook and state history.
        self._context = Context()

    async def async_load(self) -> None:
        """Load the lights that had the effect on."""
        data = await self._store.async_load()
        if data:
            self._bases = {
                entity_id: int(base) for entity_id, base in data["candles"].items()
            }

    @callback
    def active(self) -> list[str]:
        """Return the lights with the effect on."""
        return sorted(self._bases)

    @callback
    def is_active(self, entity_id: str) -> bool:
        """Return whether a light has the effect on."""
        return entity_id in self._bases

    @callback
    def async_start(self, entity_id: str) -> None:
        """Turn the effect on for a light, turning the light on if needed."""
        if entity_id in self._bases:
            return
        state = self.hass.states.get(entity_id)
        if state is None:
            raise CandleError("not_found", f"{entity_id} does not exist")
        if not brightness_supported(state.attributes.get(ATTR_SUPPORTED_COLOR_MODES)):
            raise CandleError(
                "not_supported", f"{entity_id} does not support brightness"
            )
        brightness = state.attributes.get(ATTR_BRIGHTNESS)
        self._bases[entity_id] = (
            brightness if state.state == STATE_ON and brightness else DEFAULT_BASE_BRIGHTNESS
        )
        self._save()
        self._run(entity_id)
        self._notify()

    async def async_stop(self, entity_id: str, *, restore: bool = True) -> None:
        """Turn the effect off for a light.

        With ``restore``, a light that is still on goes back to the
        brightness it had when the effect started.
        """
        base = self._bases.pop(entity_id, None)
        if base is None:
            return
        self._save()
        self._halt(entity_id)
        self._notify()

        state = self.hass.states.get(entity_id)
        if restore and state is not None and state.state == STATE_ON:
            try:
                await self.hass.services.async_call(
                    LIGHT_DOMAIN,
                    SERVICE_TURN_ON,
                    {ATTR_ENTITY_ID: entity_id, ATTR_BRIGHTNESS: base},
                    blocking=True,
                    context=self._context,
                )
            except HomeAssistantError as err:
                _LOGGER.warning("Couldn't restore brightness of %s: %s", entity_id, err)

    @callback
    def async_resume(self) -> None:
        """Run the effect on every light that had it on (e.g. after a restart)."""
        for entity_id in self._bases:
            if entity_id not in self._running:
                self._run(entity_id)

    @callback
    def async_pause(self) -> None:
        """Stop flickering without forgetting which lights have the effect on."""
        for entity_id in list(self._running):
            self._halt(entity_id)

    @callback
    def async_add_listener(self, listener: CandleListener) -> CALLBACK_TYPE:
        """Call ``listener`` with the active lights whenever they change."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    # ---- internals -------------------------------------------------------

    @callback
    def _run(self, entity_id: str) -> None:
        task = self.hass.async_create_background_task(
            self._async_flicker(entity_id), f"{DOMAIN} candle {entity_id}"
        )
        unsub = async_track_state_change_event(
            self.hass, [entity_id], self._async_state_changed
        )
        self._running[entity_id] = _Running(task, unsub)

    @callback
    def _halt(self, entity_id: str) -> None:
        if running := self._running.pop(entity_id, None):
            running.task.cancel()
            running.unsub_state()

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        """Blow the candle out when someone turns the light off."""
        old, new = event.data["old_state"], event.data["new_state"]
        if old is not None and new is not None and (old.state, new.state) == (
            STATE_ON,
            STATE_OFF,
        ):
            self.hass.async_create_task(
                self.async_stop(new.entity_id, restore=False),
                f"{DOMAIN} candle out {new.entity_id}",
            )

    async def _async_flicker(self, entity_id: str) -> None:
        level = MAX_LEVEL
        while True:
            state = self.hass.states.get(entity_id)
            if state is None or state.state == STATE_UNAVAILABLE:
                await asyncio.sleep(RETRY_DELAY)
                continue

            target = random.uniform(MIN_LEVEL, MAX_LEVEL)
            if random.random() < GUST_CHANCE:
                target *= random.uniform(0.6, 0.9)
            # Move part of the way to the target so the flame wavers, not jumps.
            level = (level + target) / 2
            brightness = max(1, min(255, round(self._bases[entity_id] * level)))
            interval = random.uniform(MIN_INTERVAL, MAX_INTERVAL)

            try:
                await self.hass.services.async_call(
                    LIGHT_DOMAIN,
                    SERVICE_TURN_ON,
                    {
                        ATTR_ENTITY_ID: entity_id,
                        ATTR_BRIGHTNESS: brightness,
                        ATTR_TRANSITION: round(interval, 1),
                    },
                    blocking=True,
                    context=self._context,
                )
            except HomeAssistantError as err:
                _LOGGER.debug("Candle effect on %s failed, retrying: %s", entity_id, err)
                await asyncio.sleep(RETRY_DELAY)
                continue
            await asyncio.sleep(interval)

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"candles": self._bases}, 1)

    @callback
    def _notify(self) -> None:
        active = self.active()
        for listener in list(self._listeners):
            listener(active)
