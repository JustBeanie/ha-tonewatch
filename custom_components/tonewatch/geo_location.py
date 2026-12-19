"""Agency locations for active ToneWatch calls."""

from __future__ import annotations

from typing import Any, cast

from homeassistant.components.geo_location import GeolocationEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .api import ToneWatchCoordinator
from .const import DOMAIN
from .entity import ToneWatchEntity

PARALLEL_UPDATES = 0
SOURCE = DOMAIN
_ATTRIBUTES = ("call_id", "source_id", "agency_id", "agency_name", "agency_kind", "test", "drill")


def _active_calls(coordinator: ToneWatchCoordinator) -> dict[str, dict[str, Any]]:
    calls = coordinator.latest_state.get("active_calls")
    return cast("dict[str, dict[str, Any]]", calls) if isinstance(calls, dict) else {}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[dict[str, object]], async_add_entities: Any
) -> None:
    coordinator = cast("ToneWatchCoordinator", entry.runtime_data)
    registry = er.async_get(hass)
    # Entities only live for the length of a call. Drop any left behind by a shutdown
    # that happened while a call was open.
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if item.domain == "geo_location":
            registry.async_remove(item.entity_id)
    current: dict[str, ToneWatchAgencyLocation] = {}

    @callback
    def update() -> None:
        calls = _active_calls(coordinator)
        for call_id in [call_id for call_id in current if call_id not in calls]:
            entity = current.pop(call_id)
            hass.async_create_task(entity.async_remove(force_remove=True))
        new = [
            ToneWatchAgencyLocation(coordinator, call_id, call)
            for call_id, call in calls.items()
            if call_id not in current
        ]
        for entity in new:
            current[entity.call_id] = entity
        if new:
            async_add_entities(new)

    entry.async_on_unload(coordinator.async_add_listener(update))
    update()


class ToneWatchAgencyLocation(ToneWatchEntity, GeolocationEvent):
    """The responding agency's own coordinates while a call is active.

    Only the agency location is used. Incident addresses never reach this entity.
    """

    _attr_translation_key = "agency_location"
    _attr_icon = "mdi:map-marker-radius"

    def __init__(
        self, coordinator: ToneWatchCoordinator, call_id: str, call: dict[str, Any]
    ) -> None:
        super().__init__(coordinator, "geo_location", call_id)
        self.call_id = call_id
        self._call = dict(call)
        self._attr_translation_placeholders = {
            "name": str(call.get("agency_name") or call.get("agency_id") or call_id)
        }
        self._point = (float(call["latitude"]), float(call["longitude"]))
        self._attr_latitude, self._attr_longitude = self._point

    @property
    def source(self) -> str:
        return SOURCE

    @property
    def distance(self) -> float | None:
        """Return the distance from home in the configured length unit."""
        return self.hass.config.distance(*self._point)

    @property
    def unit_of_measurement(self) -> str:
        return str(self.hass.config.units.length_unit)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {key: self._call[key] for key in _ATTRIBUTES if key in self._call}

    async def async_will_remove_from_hass(self) -> None:
        """Remove the registry entry too, so finished calls leave nothing behind."""
        await super().async_will_remove_from_hass()
        registry = er.async_get(self.hass)
        if self.entity_id in registry.entities:
            registry.async_remove(self.entity_id)
        # The entry is gone now. Clearing it makes Home Assistant drop the state instead
        # of leaving a restored "unavailable" placeholder behind after an unload.
        self.registry_entry = None
