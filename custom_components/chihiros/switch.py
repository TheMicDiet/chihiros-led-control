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
        await self._async_apply(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the setting on the device."""
        await self._async_apply(False)

    async def _async_apply(self, enabled: bool) -> None:
        try:
            async with self.coordinator.async_device_command():
                await self._async_write_enabled(enabled)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set {self.name}") from ex
        self._attr_is_on = enabled
        self.async_write_ha_state()

    async def _async_write_enabled(self, enabled: bool) -> None:
        await self._setter(enabled)
