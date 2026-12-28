"""Switch platform for Chihiros devices."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .co2 import ChihirosCo2ScheduleSwitch, co2_manual_switch
from .const import DOMAIN
from .container import container_entities
from .entity import ChihirosCoordinatorEntity
from .heater import (
    ChihirosHeaterAutomaticPowerSwitch,
    ChihirosHeaterBacklightSwitch,
)
from .led_controls import light_control_entities
from .led_schedule import ChihirosAutoManualSwitch
from .lib.chihiros_led_control.models import LedFeature
from .models import ChihirosData, Co2ChihirosData, HeaterChihirosData, LedChihirosData, StirrerChihirosData
from .runtime import has_led_feature
from .standalone_fan import standalone_fan_entities
from .stirrer import ChihirosStirSwitch

_LOGGER = logging.getLogger(__name__)


def _setup_co2_switches(chihiros_data: Co2ChihirosData, async_add_entities: AddEntitiesCallback) -> None:
    if chihiros_data.device.supports_linked_co2:
        async_add_entities(co2_manual_switch(chihiros_data))
    else:
        async_add_entities([ChihirosCo2ScheduleSwitch(chihiros_data)])


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switch platform for Chihiros LED Control."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    if isinstance(chihiros_data, Co2ChihirosData):
        _setup_co2_switches(chihiros_data, async_add_entities)
        return
    entities = _accessory_switches(chihiros_data)
    entities.extend(container_entities(chihiros_data, "switch"))
    entities.extend(standalone_fan_entities(chihiros_data, "switch"))
    if isinstance(chihiros_data, LedChihirosData):
        entities.append(ChihirosAutoManualSwitch(chihiros_data))
        entities.extend(light_control_entities(chihiros_data, "switch"))
        if has_led_feature(chihiros_data.device, LedFeature.TEMPERATURE_PROTECTION):
            entities.extend(_vivid3_switches(chihiros_data))
        if (profile := chihiros_data.device.power_profile) is not None and profile.supports_lower_power_mode:
            entities.append(ChihirosLowerPowerModeSwitch(chihiros_data))
    if entities:
        async_add_entities(entities)


def _accessory_switches(chihiros_data: ChihirosData) -> list[SwitchEntity]:
    """Build the switches of the stirrer and heater accessories."""
    entities: list[SwitchEntity] = []
    if isinstance(chihiros_data, StirrerChihirosData):
        entities.extend(
            ChihirosStirSwitch(chihiros_data.device, chihiros_data, channel)
            for channel in range(len(chihiros_data.stirrer_states))
        )
    if isinstance(chihiros_data, HeaterChihirosData):
        entities.extend(
            (
                ChihirosHeaterAutomaticPowerSwitch(chihiros_data),
                ChihirosHeaterBacklightSwitch(chihiros_data),
            )
        )
    return entities


def _vivid3_switches(data: LedChihirosData) -> list[SwitchEntity]:
    """Build the VIVID III temperature-protection and indicator-LED switches."""
    device = data.device
    return [
        ChihirosVivid3Switch(data, "temp_protect", device.set_temp_protect, "temperature_protection"),
        ChihirosVivid3Switch(data, "bluetooth_led", device.set_bluetooth_led, "indicator_led"),
    ]


class ChihirosLowerPowerModeSwitch(ChihirosCoordinatorEntity, SwitchEntity, RestoreEntity):
    """Client-side reduced power-limit switch for dual-budget LEDs (e.g. VIVID III)."""

    _attr_has_entity_name = True
    _attr_is_on = False
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "lower_power_mode"

    def __init__(self, data: LedChihirosData) -> None:
        """Initialize the lower-power mode switch."""
        super().__init__(data, "lower_power_mode")
        self._data = data

    def _set_budget(self, enabled: bool) -> None:
        if enabled:
            self._data.light_schedule.temporary.validate_lower_power_restore(self._data)
        self._data.device.set_lower_power_mode(enabled)

    async def async_added_to_hass(self) -> None:
        """Restore the last known state without failing if no prior state exists."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) and last_state.state in (STATE_ON, STATE_OFF):
            enabled = last_state.state == STATE_ON
            try:
                self._set_budget(enabled)
            except ValueError:
                enabled = False
            self._attr_is_on = enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the reduced power budget."""
        try:
            async with self.coordinator.async_device_command():
                self._set_budget(True)
        except ValueError as ex:
            raise HomeAssistantError(str(ex)) from ex
        self._attr_is_on = True
        self.async_write_ha_state()
        self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Restore the full power budget."""
        async with self.coordinator.async_device_command():
            self._set_budget(False)
        self._attr_is_on = False
        self.async_write_ha_state()
        self.coordinator.async_update_listeners()


class ChihirosVivid3Switch(ChihirosCoordinatorEntity, SwitchEntity, RestoreEntity):
    """Optimistic VIVID III switch (temperature protection / indicator LED).

    Restore the last command or display an off toggle without writing a default.
    """

    _attr_has_entity_name = True
    _attr_is_on = False
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        data: LedChihirosData,
        unique_id_suffix: str,
        setter: Callable[[bool], Awaitable[None]],
        translation_key: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(data, unique_id_suffix)
        self._setter = setter
        self._attr_translation_key = translation_key

    async def async_added_to_hass(self) -> None:
        """Restore the last known state."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) and last_state.state in (STATE_ON, STATE_OFF):
            self._attr_is_on = last_state.state == STATE_ON

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the setting on the device."""
        async with self.coordinator.async_device_command():
            await self._setter(True)
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the setting on the device."""
        async with self.coordinator.async_device_command():
            await self._setter(False)
        self._attr_is_on = False
        self.async_write_ha_state()
