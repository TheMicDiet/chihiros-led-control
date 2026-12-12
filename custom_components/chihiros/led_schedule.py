"""The lamp's schedule as one switch: on runs the schedule, off keeps manual levels.

On lamps that store scene schedules, Home Assistant writes the schedule from the
``Schedule …`` settings and rewrites it every night; other lamps run the schedule
they already store. Home Assistant is the source of truth: turning the switch on
replaces a schedule set in the vendor app.
"""

from __future__ import annotations

import logging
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
from .led_controls import LightControls, daily_schedule
from .models import LedChihirosData
from .names import set_entity_name
from .runtime import LedChihirosClient

_LOGGER = logging.getLogger(__name__)

# Entities the schedule switch replaces: (platform, unique id suffix).
REPLACED_ENTITIES = (("switch", "auto_mode"), ("switch", "light_schedule"), ("select", "led_mode"))


@callback
def async_remove_replaced_mode_entities(hass: HomeAssistant, entry: ConfigEntry, address: str) -> None:
    """Drop the registry entries of the mode entities the schedule switch replaces."""
    registry = er.async_get(hass)
    for platform, suffix in REPLACED_ENTITIES:
        if entity_id := registry.async_get_entity_id(platform, DOMAIN, chihiros_unique_id(address, suffix)):
            registry.async_remove(entity_id)


def led_schedule_entities(data: object) -> list[SwitchEntity]:
    """Build the schedule switch of an LED entry."""
    if not isinstance(data, LedChihirosData):
        return []
    return [ChihirosLedScheduleSwitch(data)]


class ChihirosLedScheduleSwitch(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator], SwitchEntity):
    """Run the lamp's schedule, or keep its manual levels.

    The lamp does not report its mode, so this shows the last mode Home Assistant
    commanded, restored across restarts.
    """

    _attr_should_poll = False
    # A plain on/off toggle in the UI instead of separate on and off buttons.
    _attr_assumed_state = False
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, data: LedChihirosData) -> None:
        """Initialize the switch."""
        coordinator = data.coordinator
        super().__init__(coordinator)
        self._device: LedChihirosClient = data.device
        self._cancel_fades = data.cancel_fades
        self._controls: LightControls | None = data.light_controls
        set_entity_name(self, "Schedule")
        self._attr_unique_id = chihiros_unique_id(coordinator.address, "led_schedule")
        self._attr_device_info = chihiros_device_info(self._device, coordinator.address)

    @property
    def available(self) -> bool:
        """Return whether the lamp is reachable (or faked)."""
        if self.coordinator.always_available:
            return True
        return super().available

    @property
    def is_on(self) -> bool | None:
        """Return whether the schedule runs, or None if never commanded."""
        mode = self.coordinator.commanded_mode
        return None if mode is None else mode == MODE_AUTO

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Show today's schedule written by Home Assistant."""
        if self._controls is None or not self._controls.settings.schedule:
            return None
        plan = daily_schedule(self.hass, self._controls.settings, dt_util.now().date())
        return {
            "on_today": plan.on.isoformat(timespec="minutes"),
            "off_today": plan.off.isoformat(timespec="minutes"),
            "brightness_today": plan.brightness,
            "ramp_minutes_today": plan.ramp_minutes,
        }

    def _prepare(self) -> None:
        self._cancel_fades()
        if self._controls is not None and self._controls.feeding_until is not None:
            self._controls.discard_feeding()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write and run the schedule."""
        self._prepare()
        if self._controls is not None:
            await self._controls.async_set("schedule", True)
            return
        await self._async_command(MODE_AUTO)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Keep the current levels in manual mode."""
        self._prepare()
        await self._async_command(MODE_MANUAL)
        if self._controls is not None and self._controls.settings.schedule:
            await self._controls.async_set("schedule", False)

    async def _async_command(self, mode: str) -> None:
        try:
            async with self.coordinator.async_mode_command(mode):
                if mode == MODE_MANUAL:
                    await self._device.set_manual_mode()
                else:
                    await self._device.enable_auto_mode(dt_util.now())
        except Exception as ex:
            raise HomeAssistantError(f"Failed to switch the schedule of {self._device.name}") from ex
        _LOGGER.debug("Switched %s to %s", self._device.name, mode)
