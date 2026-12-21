"""Time platform for Chihiros schedules."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .co2 import async_setup_co2_entities, co2_times
from .const import DOMAIN
from .container import container_entities
from .heater_schedule import heater_schedule_entities
from .led_controls import light_control_entities
from .models import Co2ChihirosData


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up time entities for the configured Chihiros device."""
    data = hass.data[DOMAIN][entry.entry_id]
    if isinstance(data, Co2ChihirosData):
        if not data.device.supports_linked_co2:
            async_setup_co2_entities(data, entry, async_add_entities, co2_times)
        return
    if entities := [
        *light_control_entities(data, "time"),
        *container_entities(data, "time"),
        *heater_schedule_entities(data, "time"),
    ]:
        async_add_entities(entities)
