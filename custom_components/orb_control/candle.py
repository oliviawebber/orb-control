"""Candle effect: randomly raise and lower a light's brightness.

The effect runs in Home Assistant, not the browser, so it keeps going with
the dashboard closed and resumes after a restart. Each light flickers
between a low and a high brightness (percent of full brightness), which can
be changed at any time, even while the effect runs or before it starts.
The same goes for how often the brightness changes (the interval) and how
often a gust dips the flame (the gust chance).

Other code in the integration can control it through ``hass.data``::

    from .candle import DATA_CANDLES

    candles = hass.data[DATA_CANDLES]
    candles.async_start("light.lamp")                 # remembered or default range
    candles.async_start("light.lamp", low=20, high=60)
    candles.async_set_range("light.lamp", 10, 40)     # takes effect immediately
    candles.get_range("light.lamp")                   # (10, 40), or None
    candles.async_set_flicker("light.lamp", interval=2.0, gust=25)
    candles.get_flicker("light.lamp")                 # (2.0, 25), or None
    await candles.async_stop("light.lamp")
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

# Range used for a light with no range of its own: the high end is the
# light's brightness when the effect starts (or DEFAULT_HIGH if it is off),
# and the low end is DEFAULT_LOW_FRACTION of that.
DEFAULT_HIGH = 70
DEFAULT_LOW_FRACTION = 0.45
# Average seconds between brightness changes. Each step waits a random time
# between half and one and a half times this, and fades over the same time.
# Many lights (especially Zigbee and cloud lights) cope badly with faster updates.
DEFAULT_INTERVAL = 1.0
MIN_INTERVAL = 1.0
MAX_INTERVAL = 10.0
# Percent chance, at each step, of a dip into the bottom quarter of the
# range, like a draught catching the flame.
DEFAULT_GUST = 10
# Seconds to wait before trying again after the light fails to respond.
RETRY_DELAY = 5.0

CandleListener = Callable[[list[str]], None]


class CandleError(Exception):
    """Raised when the effect can't run on a light or a range is invalid."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize the error."""
        super().__init__(message)
        self.code = code


def _pct_to_brightness(pct: float) -> int:
    return max(1, min(255, round(pct * 255 / 100)))


def _default_range(brightness: int | None) -> tuple[int, int]:
    high = round(brightness * 100 / 255) if brightness else DEFAULT_HIGH
    high = max(2, min(100, high))
    low = min(high - 1, max(1, round(high * DEFAULT_LOW_FRACTION)))
    return low, high


def validate_range(low: int, high: int) -> None:
    if not 1 <= low < high <= 100:
        raise CandleError(
            "invalid_range",
            f"Low ({low}) must be below high ({high}), both between 1 and 100",
        )


def validate_flicker(interval: float | None, gust: int | None) -> None:
    if interval is not None and not MIN_INTERVAL <= interval <= MAX_INTERVAL:
        raise CandleError(
            "invalid_flicker",
            f"Interval ({interval}) must be between {MIN_INTERVAL} and "
            f"{MAX_INTERVAL} seconds",
        )
    if gust is not None and not 0 <= gust <= 100:
        raise CandleError(
            "invalid_flicker", f"Gust chance ({gust}) must be between 0 and 100"
        )


class _CandleStore(Store[dict[str, Any]]):
    """Store that upgrades data saved by older versions."""

    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: dict[str, Any],
    ) -> dict[str, Any]:
        if old_major_version == 1:
            # Version 1 saved one brightness per light and flickered between
            # 45% and 100% of it. Keep that as the light's range.
            candles = {eid: int(b) for eid, b in old_data.get("candles", {}).items()}
            old_data = {
                "candles": candles,
                "ranges": {
                    eid: dict(zip(("low", "high"), _default_range(b), strict=True))
                    for eid, b in candles.items()
                },
            }
        return old_data


@dataclass
class _Running:
    task: asyncio.Task[None]
    unsub_state: CALLBACK_TYPE


class CandleManager:
    """Start, stop and persist candle effects."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the manager."""
        self.hass = hass
        self._store = _CandleStore(hass, CANDLE_STORAGE_VERSION, CANDLE_STORAGE_KEY)
        # Lights with the effect on -> brightness (0-255) to restore on stop.
        self._active: dict[str, int] = {}
        # Light -> (low, high) brightness percent. Kept after the effect stops,
        # so the next start uses the same range.
        self._ranges: dict[str, tuple[int, int]] = {}
        # Light -> (interval seconds, gust chance percent). Kept like ranges.
        self._flicker: dict[str, tuple[float, int]] = {}
        self._running: dict[str, _Running] = {}
        self._listeners: list[CandleListener] = []
        # Marks our own service calls in the logbook and state history.
        self._context = Context()

    async def async_load(self) -> None:
        """Load saved effects and ranges."""
        data = await self._store.async_load()
        if data:
            self._active = {eid: int(b) for eid, b in data["candles"].items()}
            self._ranges = {
                eid: (int(r["low"]), int(r["high"]))
                for eid, r in data["ranges"].items()
            }
            # Added in 0.0.9 without a storage version change: older data
            # simply has no flicker settings. Before 0.0.17 the shortest
            # interval was 0.8 seconds; raise anything below today's minimum.
            self._flicker = {
                eid: (max(MIN_INTERVAL, float(f["interval"])), int(f["gust"]))
                for eid, f in data.get("flicker", {}).items()
            }

    @callback
    def active(self) -> list[str]:
        """Return the lights with the effect on."""
        return sorted(self._active)

    @callback
    def is_active(self, entity_id: str) -> bool:
        """Return whether a light has the effect on."""
        return entity_id in self._active

    @callback
    def get_range(self, entity_id: str) -> tuple[int, int] | None:
        """Return a light's (low, high) brightness percent, if it has one."""
        return self._ranges.get(entity_id)

    @callback
    def ranges(self) -> dict[str, tuple[int, int]]:
        """Return the range of every light that has one."""
        return dict(self._ranges)

    @callback
    def async_set_range(self, entity_id: str, low: int, high: int) -> None:
        """Set the brightness percent a light flickers between.

        Applies at the next flicker if the effect is on, otherwise the next
        time it starts.
        """
        validate_range(low, high)
        if self._ranges.get(entity_id) == (low, high):
            return
        self._ranges[entity_id] = (low, high)
        self._save()
        self._notify()

    @callback
    def get_flicker(self, entity_id: str) -> tuple[float, int] | None:
        """Return a light's (interval seconds, gust chance percent), if set."""
        return self._flicker.get(entity_id)

    @callback
    def flicker(self) -> dict[str, tuple[float, int]]:
        """Return the flicker settings of every light that has them."""
        return dict(self._flicker)

    @callback
    def async_set_flicker(
        self,
        entity_id: str,
        interval: float | None = None,
        gust: int | None = None,
    ) -> None:
        """Set how often a light's brightness changes and how often it gusts.

        Leave either out to keep its current (or default) value. Applies at
        the next flicker if the effect is on, otherwise the next time it starts.
        """
        validate_flicker(interval, gust)
        if not self._update_flicker(entity_id, interval, gust):
            return
        self._save()
        self._notify()

    @callback
    def async_start(
        self,
        entity_id: str,
        low: int | None = None,
        high: int | None = None,
        *,
        interval: float | None = None,
        gust: int | None = None,
    ) -> None:
        """Turn the effect on for a light, turning the light on if needed.

        Pass ``low`` and ``high`` to set the range; otherwise the light's
        saved range is used, or one based on its current brightness. Pass
        ``interval`` or ``gust`` to change those; otherwise the saved or
        default values are used.
        """
        if (low is None) != (high is None):
            raise CandleError("invalid_range", "Give both low and high, or neither")
        if low is not None and high is not None:
            validate_range(low, high)
        validate_flicker(interval, gust)

        state = self.hass.states.get(entity_id)
        if entity_id not in self._active:
            if state is None:
                raise CandleError("not_found", f"{entity_id} does not exist")
            if not brightness_supported(
                state.attributes.get(ATTR_SUPPORTED_COLOR_MODES)
            ):
                raise CandleError(
                    "not_supported", f"{entity_id} does not support brightness"
                )

        if low is not None and high is not None:
            self._ranges[entity_id] = (low, high)
        self._update_flicker(entity_id, interval, gust)
        if entity_id in self._active:
            self._save()
            self._notify()
            return

        assert state is not None
        brightness = (
            state.attributes.get(ATTR_BRIGHTNESS) if state.state == STATE_ON else None
        )
        if entity_id not in self._ranges:
            self._ranges[entity_id] = _default_range(brightness)
        self._active[entity_id] = brightness or _pct_to_brightness(
            self._ranges[entity_id][1]
        )
        self._save()
        self._run(entity_id)
        self._notify()

    async def async_stop(self, entity_id: str, *, restore: bool = True) -> None:
        """Turn the effect off for a light.

        With ``restore``, a light that is still on goes back to the
        brightness it had when the effect started.
        """
        restore_to = self._active.pop(entity_id, None)
        if restore_to is None:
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
                    {ATTR_ENTITY_ID: entity_id, ATTR_BRIGHTNESS: restore_to},
                    blocking=True,
                    context=self._context,
                )
            except HomeAssistantError as err:
                _LOGGER.warning("Couldn't restore brightness of %s: %s", entity_id, err)

    @callback
    def async_resume(self) -> None:
        """Run the effect on every light that had it on (e.g. after a restart)."""
        for entity_id in self._active:
            if entity_id not in self._running:
                self._run(entity_id)

    @callback
    def async_pause(self) -> None:
        """Stop flickering without forgetting which lights have the effect on."""
        for entity_id in list(self._running):
            self._halt(entity_id)

    @callback
    def async_add_listener(self, listener: CandleListener) -> CALLBACK_TYPE:
        """Call ``listener`` with the active lights when they or a setting change."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    # ---- internals -------------------------------------------------------

    @callback
    def _update_flicker(
        self, entity_id: str, interval: float | None, gust: int | None
    ) -> bool:
        """Store flicker settings, filling gaps with defaults; True if changed."""
        old = self._flicker.get(entity_id)
        cur_interval, cur_gust = old or (DEFAULT_INTERVAL, DEFAULT_GUST)
        new = (
            float(interval) if interval is not None else cur_interval,
            int(gust) if gust is not None else cur_gust,
        )
        if new == old:
            return False
        self._flicker[entity_id] = new
        return True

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
        level: float | None = None  # brightness percent
        while True:
            state = self.hass.states.get(entity_id)
            if state is None or state.state == STATE_UNAVAILABLE:
                await asyncio.sleep(RETRY_DELAY)
                continue

            # Read the settings every step so changes apply straight away.
            low, high = self._ranges[entity_id]
            avg_interval, gust = self._flicker.get(
                entity_id, (DEFAULT_INTERVAL, DEFAULT_GUST)
            )
            if random.random() * 100 < gust:
                target = random.uniform(low, low + (high - low) / 4)
            else:
                target = random.uniform(low, high)
            # Move part of the way to the target so the flame wavers, not jumps.
            level = target if level is None else (level + target) / 2
            level = min(max(level, low), high)
            interval = random.uniform(avg_interval / 2, avg_interval * 1.5)

            try:
                await self.hass.services.async_call(
                    LIGHT_DOMAIN,
                    SERVICE_TURN_ON,
                    {
                        ATTR_ENTITY_ID: entity_id,
                        ATTR_BRIGHTNESS: _pct_to_brightness(level),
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
        self._store.async_delay_save(self._data_to_save, 1)

    @callback
    def _data_to_save(self) -> dict[str, Any]:
        return {
            "candles": self._active,
            "ranges": {
                eid: {"low": low, "high": high}
                for eid, (low, high) in self._ranges.items()
            },
            "flicker": {
                eid: {"interval": interval, "gust": gust}
                for eid, (interval, gust) in self._flicker.items()
            },
        }

    @callback
    def _notify(self) -> None:
        active = self.active()
        for listener in list(self._listeners):
            listener(active)
