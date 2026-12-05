"""Text platform for Chihiros dosing pump liquid names."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .container import container_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the liquid name of each dosing pump channel."""
    if entities := container_entities(hass.data[DOMAIN][entry.entry_id], "text"):
        async_add_entities(entities)
