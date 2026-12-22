"""Dosing pump and heater button controls."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .co2_linked_entities import co2_linked_entities
from .const import DOMAIN
from .container import container_entities
from .dosing_services import async_trigger_dose_ml
from .entity import ChihirosCoordinatorEntity, chihiros_device_info, chihiros_unique_id
from .heater import ChihirosHeaterResetWorkTimeButton
from .heater_schedule import heater_schedule_entities
from .led_controls import light_control_entities
from .led_curve import light_curve_entities
from .models import ChihirosData, DosingChihirosData, HeaterChihirosData


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up dosing pump and heater buttons."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    entities: list[ButtonEntity] = []
    if isinstance(chihiros_data, DosingChihirosData):
        entities.extend(
            ChihirosDosingButton(chihiros_data, pump_idx) for pump_idx in range(chihiros_data.dosing_totals.pump_count)
        )
        entities.append(ChihirosCalibrationButton(chihiros_data))
        entities.extend(container_entities(chihiros_data, "button"))
    if isinstance(chihiros_data, HeaterChihirosData):
        entities.append(ChihirosHeaterResetWorkTimeButton(chihiros_data))
    entities.extend(heater_schedule_entities(chihiros_data, "button"))
    entities.extend(light_control_entities(chihiros_data, "button"))
    entities.extend(light_curve_entities(chihiros_data, "button"))
    entities.extend(co2_linked_entities(chihiros_data, entry, "button"))
    if entities:
        async_add_entities(entities)


class ChihirosDosingButton(ChihirosCoordinatorEntity, ButtonEntity):
    """Button entity for a one-shot manual dose."""

    _attr_translation_key = "pump_dose"

    def __init__(self, chihiros_data: DosingChihirosData, pump_idx: int) -> None:
        """Initialize the dosing button."""
        pump_number = pump_idx + 1
        super().__init__(chihiros_data, f"dosing_pump_{pump_number}_dose")
        self._chihiros_data = chihiros_data
        self._pump_idx = pump_idx
        self._attr_translation_placeholders = {"pump": str(pump_number)}

    async def async_press(self) -> None:
        """Trigger a manual dose using this pump's configured volume."""
        await async_trigger_dose_ml(
            self.hass, self._chihiros_data, self._pump_idx, self._chihiros_data.dosing_volumes[self._pump_idx]
        )


class ChihirosCalibrationButton(ButtonEntity):
    """Button entity that opens the dosing pump calibration wizard."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, chihiros_data: DosingChihirosData) -> None:
        """Initialize the calibration wizard button."""
        self._chihiros_data = chihiros_data
        self._attr_has_entity_name = True
        self._attr_translation_key = "calibrate_pump"
        self._attr_unique_id = chihiros_unique_id(chihiros_data.device.address, "dosing_pump_calibrate")
        self._attr_device_info = chihiros_device_info(chihiros_data.device, chihiros_data.device.address)

    async def async_press(self) -> None:
        """Start the per-channel calibration wizard."""
        from .calibration_flow import async_start_calibration_issue

        async_start_calibration_issue(self.hass, self._chihiros_data)
