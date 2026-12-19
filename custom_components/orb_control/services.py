"""Actions (services) that scripts and automations use to control candle effects."""

from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.service import async_extract_referenced_entity_ids

from .candle import DATA_CANDLES, CandleError, validate_range
from .const import (
    ATTR_GUST,
    ATTR_HIGH,
    ATTR_INTERVAL,
    ATTR_LOW,
    ATTR_RESTORE,
    DOMAIN,
    SERVICE_START_CANDLE,
    SERVICE_STOP_CANDLE,
)
from .websocket import BRIGHTNESS_PCT, GUST_PCT, INTERVAL

_LOGGER = logging.getLogger(__name__)

START_CANDLE_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Inclusive(ATTR_LOW, "range"): BRIGHTNESS_PCT,
        vol.Inclusive(ATTR_HIGH, "range"): BRIGHTNESS_PCT,
        vol.Optional(ATTR_INTERVAL): INTERVAL,
        vol.Optional(ATTR_GUST): GUST_PCT,
    }
)

STOP_CANDLE_SCHEMA = cv.make_entity_service_schema(
    {vol.Optional(ATTR_RESTORE, default=True): cv.boolean}
)


def _target_lights(hass: HomeAssistant, call: ServiceCall) -> list[str]:
    """Return the lights an action targets, by entity, device, area, floor or label."""
    selected = async_extract_referenced_entity_ids(hass, call)
    return sorted(
        entity_id
        for entity_id in selected.referenced | selected.indirectly_referenced
        if split_entity_id(entity_id)[0] == LIGHT_DOMAIN
    )


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the Orb Control actions."""

    async def start_candle(call: ServiceCall) -> ServiceResponse:
        """Start the candle effect, or change its settings where it runs.

        Lights that can't run it (missing or not dimmable) are skipped and
        returned in the response, so one on/off-only light in an area doesn't
        stop the rest. If none of the lights could start, it is an error.
        """
        low, high = call.data.get(ATTR_LOW), call.data.get(ATTR_HIGH)
        if low is not None and high is not None:
            try:
                validate_range(low, high)
            except CandleError as err:
                raise ServiceValidationError(
                    str(err),
                    translation_domain=DOMAIN,
                    translation_key="invalid_range",
                    translation_placeholders={"low": str(low), "high": str(high)},
                ) from err

        lights = _target_lights(hass, call)
        if not lights:
            raise ServiceValidationError(
                "No lights targeted",
                translation_domain=DOMAIN,
                translation_key="no_lights",
            )

        candles = hass.data[DATA_CANDLES]
        skipped: dict[str, str] = {}
        for entity_id in lights:
            try:
                candles.async_start(
                    entity_id,
                    low,
                    high,
                    interval=call.data.get(ATTR_INTERVAL),
                    gust=call.data.get(ATTR_GUST),
                )
            except CandleError as err:
                skipped[entity_id] = err.code

        if len(skipped) == len(lights):
            raise ServiceValidationError(
                f"None of the lights can run the candle effect: {', '.join(skipped)}",
                translation_domain=DOMAIN,
                translation_key="none_started",
                translation_placeholders={"entities": ", ".join(skipped)},
            )
        if skipped:
            _LOGGER.warning(
                "Skipped lights that can't run the candle effect: %s",
                ", ".join(f"{eid} ({code})" for eid, code in skipped.items()),
            )
        return {
            "started": [eid for eid in lights if eid not in skipped],
            "skipped": skipped,
        }

    async def stop_candle(call: ServiceCall) -> None:
        """Stop the candle effect, by default restoring each light's brightness."""
        candles = hass.data[DATA_CANDLES]
        await asyncio.gather(
            *(
                candles.async_stop(entity_id, restore=call.data[ATTR_RESTORE])
                for entity_id in _target_lights(hass, call)
            )
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_START_CANDLE,
        start_candle,
        schema=START_CANDLE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_STOP_CANDLE, stop_candle, schema=STOP_CANDLE_SCHEMA
    )
