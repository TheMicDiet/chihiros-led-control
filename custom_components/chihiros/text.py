"""Text platform for Chihiros dosing pump liquid names."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .container import container_entities
from .stirrer import stirrer_text_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up dosing pump liquid names and magnetic stirrer channel names."""
    data = hass.data[DOMAIN][entry.entry_id]
    entities = [*container_entities(data, "text"), *stirrer_text_entities(data)]
    if entities:
        async_add_entities(entities)
