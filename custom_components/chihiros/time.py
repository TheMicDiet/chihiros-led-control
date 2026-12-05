"""Time platform for Chihiros CO2 controller schedules."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .co2 import co2_times
from .const import DOMAIN
from .container import container_entities
from .heater_schedule import heater_schedule_entities
from .led_controls import light_control_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up time entities for the configured Chihiros device."""
    data = hass.data[DOMAIN][entry.entry_id]
    if entities := [
        *co2_times(data),
        *light_control_entities(data, "time"),
        *container_entities(data, "time"),
        *heater_schedule_entities(data, "time"),
    ]:
        async_add_entities(entities)
