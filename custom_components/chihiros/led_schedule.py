"""Lamp Auto Mode runs the stored program without replacing it."""

from __future__ import annotations

from typing import Any

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import MODE_AUTO, MODE_MANUAL, ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .fake import FakeLedDevice
from .models import LedChihirosData


@callback
def async_remove_obsolete_light_entities(hass: HomeAssistant, entry: ConfigEntry, address: str) -> None:
    """Remove superseded lamp controls without touching the original Auto Mode entity."""
    registry = er.async_get(hass)
    obsolete = (
        ("switch", "led_schedule"),
        ("switch", "light_schedule"),
        ("select", "led_mode"),
        ("switch", "light_feeding"),
        ("number", "light_feeding_minutes"),
        ("switch", "light_sun_cycle"),
    )
    for platform, suffix in obsolete:
        entity_id = registry.async_get_entity_id(platform, DOMAIN, chihiros_unique_id(address, suffix))
        if entity_id is not None and registry.async_get(entity_id).config_entry_id == entry.entry_id:
            registry.async_remove(entity_id)


class ChihirosAutoManualSwitch(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator], SwitchEntity):
    """Select automatic or manual mode; the device does not report its mode."""

    _attr_has_entity_name = True
    _attr_translation_key = "auto_mode"
    _attr_should_poll = False
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, data: LedChihirosData) -> None:
        """Keep the original Auto Mode identity."""
        super().__init__(data.coordinator)
        self._device = data.device
        self._data = data
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, "auto_mode")
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    @property
    def available(self) -> bool:
        """Allow commands when the lamp is reachable or simulated."""
        return self.coordinator.always_available or super().available

    @property
    def is_on(self) -> bool | None:
        """Start the toggle off, but don't claim Off after an interrupted mode write."""
        if self.coordinator.mode_uncertain:
            return None
        return self.coordinator.commanded_mode == MODE_AUTO

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Distinguish simulator output from hardware measurements."""
        if isinstance(self._device, FakeLedDevice):
            return {"simulated_levels": self._device.simulated_levels}
        return {}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Run the stored schedule without programming scenes."""
        await self._async_command(MODE_AUTO)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Select manual mode without changing the saved schedule."""
        await self._async_command(MODE_MANUAL)

    def _is_redundant_mode(self, mode: str) -> bool:
        return self.coordinator.commanded_mode == mode and not self._data.light_schedule.temporary.active

    async def _async_command(self, mode: str) -> None:
        try:
            async with self.coordinator.async_mode_command(mode):
                redundant = self._is_redundant_mode(mode)
                if mode == MODE_AUTO:
                    controller = self._data.light_schedule.auto_controller or self._device.controller_mode
                    await self._device.enable_auto_mode(dt_util.now(), controller_mode=controller)
                    self._data.light_schedule.auto_controller = controller
                else:
                    await self._device.set_manual_mode()
                if redundant:
                    return  # A redundant mode selection must not clear acclimatization or manual levels.
                self._data.light_schedule.supersede(self._data)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to switch the schedule of {self._device.name}") from ex
