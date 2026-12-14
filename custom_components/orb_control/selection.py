"""Shared light selections for Orb Control.

The dashboard card reads and writes selections over the websocket API, and
other code in the integration can use them through ``hass.data``::

    from .selection import DATA_SELECTIONS

    manager = hass.data[DATA_SELECTIONS]
    entity_ids = manager.get()            # the "default" selection
    entity_ids = manager.get("bedroom")   # a named selection
    unsub = manager.async_add_listener("default", on_change)
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DEFAULT_SELECTION, DOMAIN, STORAGE_KEY, STORAGE_VERSION

DATA_SELECTIONS: HassKey[SelectionManager] = HassKey(DOMAIN)

SAVE_DELAY = 1  # seconds; batches rapid changes into one disk write

SelectionListener = Callable[[list[str]], None]


class SelectionManager:
    """Keep named sets of light entity IDs and save them to disk."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the manager."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._selections: dict[str, list[str]] = {}
        self._listeners: defaultdict[str, list[SelectionListener]] = defaultdict(list)

    async def async_load(self) -> None:
        """Load saved selections."""
        data = await self._store.async_load()
        if data:
            self._selections = {
                key: list(entity_ids)
                for key, entity_ids in data.get("selections", {}).items()
            }

    @callback
    def get(self, key: str = DEFAULT_SELECTION) -> list[str]:
        """Return the entity IDs in a selection (empty if it doesn't exist)."""
        return list(self._selections.get(key, []))

    @callback
    def keys(self) -> list[str]:
        """Return the names of all non-empty selections."""
        return list(self._selections)

    @callback
    def async_set(self, key: str, entity_ids: Iterable[str]) -> None:
        """Replace a selection and notify listeners."""
        new = list(dict.fromkeys(entity_ids))  # de-duplicate, keep order
        if new == self._selections.get(key, []):
            return
        if new:
            self._selections[key] = new
        else:
            self._selections.pop(key, None)
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)
        for listener in list(self._listeners[key]):
            listener(list(new))

    @callback
    def async_add_listener(
        self, key: str, listener: SelectionListener
    ) -> CALLBACK_TYPE:
        """Call ``listener`` with the new entity IDs whenever ``key`` changes."""
        self._listeners[key].append(listener)

        @callback
        def remove() -> None:
            self._listeners[key].remove(listener)
            if not self._listeners[key]:
                del self._listeners[key]

        return remove

    @callback
    def _data_to_save(self) -> dict[str, Any]:
        return {"selections": self._selections}
