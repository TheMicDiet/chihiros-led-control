"""Select platform for Chihiros accessory settings."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .co2_linked_entities import co2_linked_entities
from .const import DOMAIN
from .heater import ChihirosHeaterModeSelect, ChihirosHeaterTemperatureUnitSelect
from .models import ChihirosData, HeaterChihirosData


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the select platform for Chihiros devices."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    entities: list[SelectEntity] = []
    if isinstance(chihiros_data, HeaterChihirosData):
        entities.extend(
            (
                ChihirosHeaterModeSelect(chihiros_data),
                ChihirosHeaterTemperatureUnitSelect(chihiros_data),
            )
        )
    entities.extend(co2_linked_entities(chihiros_data, entry, "select"))
    if entities:
        async_add_entities(entities)
