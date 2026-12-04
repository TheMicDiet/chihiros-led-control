"""Time platform for Chihiros CO2 controller schedules."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .co2 import co2_times
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up time entities for the configured Chihiros device."""
    if entities := co2_times(hass.data[DOMAIN][entry.entry_id]):
        async_add_entities(entities)
