"""Sensor platform for Chihiros notification data."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import REVOLUTIONS_PER_MINUTE, UnitOfPower, UnitOfTemperature, UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .container import container_entities
from .coordinator import (
    ATTR_DOSING_DAILY_UL,
    ATTR_DOSING_LIFETIME_UL,
    ATTR_DOSING_SCHEDULE_MODE,
    ATTR_FAN_RPM,
    ATTR_FAN_TEMPERATURE_CELSIUS,
    ATTR_FIRMWARE_VERSION,
    ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS,
    ATTR_HEATER_MEASURED_POWER_WATTS,
    ATTR_HEATER_POWER_WATTS,
    ATTR_HEATER_WORK_TIME_HOURS,
    ATTR_LAST_NOTIFICATION,
    ATTR_SCHEDULE_POINTS,
    ChihirosDataUpdateCoordinator,
)
from .dosing import DosingCalibrationTracker, DosingDailyTotals, is_legacy_dosing_pump
from .entity import chihiros_device_info, chihiros_unique_id
from .heater import ChihirosHeaterAlarmSensor, heater_client, is_heater_capable
from .led_controls import LightControls, daily_schedule
from .models import ChihirosData, DosingChihirosData
from .names import set_entity_name
from .runtime import BaseChihirosClient, DosingChihirosClient, has_led_feature, is_device_kind
from .vendor.chihiros_led_control.models import DeviceKind, LedFeature
from .vendor.chihiros_led_control.protocol.dosing import DYDOSE_REPORTED_MODES

_LOGGER = logging.getLogger(__name__)

MAX_SENSOR_STATE_LENGTH = 255


SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_FIRMWARE_VERSION,
        name="Firmware Version",
    ),
    SensorEntityDescription(
        key=ATTR_SCHEDULE_POINTS,
        name="Schedule",
    ),
    SensorEntityDescription(
        key=ATTR_LAST_NOTIFICATION,
        name="Last Notification",
    ),
)

FAN_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_FAN_RPM,
        name="Fan Speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key=ATTR_FAN_TEMPERATURE_CELSIUS,
        name="Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
)

HEATER_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS,
        name="Current temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key=ATTR_HEATER_MEASURED_POWER_WATTS,
        name="Measured power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key=ATTR_HEATER_POWER_WATTS,
        name="Configured power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key=ATTR_HEATER_WORK_TIME_HOURS,
        name="Heating runtime",
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
)

DOSING_DEVICE_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_DOSING_DAILY_UL,
        name="Dosed today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key=ATTR_DOSING_LIFETIME_UL,
        name="Total ml",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
)


DYDOSE_MODE_DESCRIPTION = SensorEntityDescription(
    key=ATTR_DOSING_SCHEDULE_MODE,
    name="Schedule mode",
    device_class=SensorDeviceClass.ENUM,
    options=list(DYDOSE_REPORTED_MODES),
    entity_category=EntityCategory.DIAGNOSTIC,
)


def _pump_sensor_descriptions(device: DosingChihirosClient) -> tuple[SensorEntityDescription, ...]:
    if is_legacy_dosing_pump(device):
        return (*DOSING_DEVICE_SENSOR_DESCRIPTIONS, DYDOSE_MODE_DESCRIPTION)
    return DOSING_DEVICE_SENSOR_DESCRIPTIONS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up notification sensors for Chihiros LED Control."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    if is_device_kind(chihiros_data.device, DeviceKind.CO2_CONTROLLER):
        return
    if isinstance(chihiros_data, DosingChihirosData):
        _async_setup_dosing_sensors(hass, chihiros_data, async_add_entities)
        return

    skipped_keys = HEATER_SKIPPED_SENSOR_KEYS if is_heater_capable(chihiros_data.device) else ()
    _remove_skipped_sensors(hass, entry, chihiros_data.coordinator.address, skipped_keys)
    controls = getattr(chihiros_data, "light_controls", None)
    async_add_entities(
        ChihirosNotificationSensor(
            chihiros_data.coordinator,
            chihiros_data.device,
            description,
            light_controls=controls if description.key == ATTR_SCHEDULE_POINTS else None,
        )
        for description in SENSOR_DESCRIPTIONS
        if description.key not in skipped_keys
    )
    async_add_entities(_accessory_sensors(chihiros_data))
    hass.async_create_task(_async_request_initial_status(chihiros_data.coordinator))


# Heaters send neither LED firmware nor LED schedule frames, so these would stay unknown forever.
HEATER_SKIPPED_SENSOR_KEYS = (ATTR_FIRMWARE_VERSION, ATTR_SCHEDULE_POINTS)


def _remove_skipped_sensors(hass: HomeAssistant, entry: ConfigEntry, address: str, keys: tuple[str, ...]) -> None:
    """Remove sensors that earlier versions created for a device family that never reports them."""
    registry = er.async_get(hass)
    for key in keys:
        entity_id = registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, chihiros_unique_id(address, key))
        if entity_id is not None and registry.async_get(entity_id).config_entry_id == entry.entry_id:
            registry.async_remove(entity_id)


def _async_setup_dosing_sensors(
    hass: HomeAssistant,
    chihiros_data: DosingChihirosData,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the per-pump sensors of a dosing pump and request its counters."""
    totals = chihiros_data.dosing_totals
    _migrate_local_dosing_categories(hass, chihiros_data.coordinator.address, totals.pump_count)
    entities: list[SensorEntity] = []
    descriptions = _pump_sensor_descriptions(chihiros_data.device)
    for pump_idx in range(totals.pump_count):
        entities.append(
            ChihirosDosingDailyTotalSensor(chihiros_data.coordinator, chihiros_data.device, totals, pump_idx)
        )
        entities.append(
            ChihirosDosingLifetimeTotalSensor(chihiros_data.coordinator, chihiros_data.device, totals, pump_idx)
        )
        entities.extend(
            ChihirosDosingDeviceSensor(chihiros_data.coordinator, chihiros_data.device, pump_idx, description, totals)
            for description in descriptions
        )
        entities.append(
            ChihirosDosingLifetimeCyclesSensor(chihiros_data.coordinator, chihiros_data.device, totals, pump_idx)
        )
        entities.append(
            ChihirosDosingLastCalibrationSensor(
                chihiros_data.coordinator, chihiros_data.device, totals, chihiros_data.dosing_calibration, pump_idx
            )
        )
    entities.extend(container_entities(chihiros_data, "sensor"))
    async_add_entities(entities)
    hass.async_create_task(_async_request_initial_status(chihiros_data.coordinator))


def _migrate_local_dosing_categories(hass: HomeAssistant, address: str, pump_count: int) -> None:
    """Move existing local counters to Diagnostics without changing their entity IDs."""
    registry = er.async_get(hass)
    for pump_number in range(1, pump_count + 1):
        for suffix in ("dosed_today", "total_ml", "total_cycles"):
            unique_id = chihiros_unique_id(address, f"dosing_pump_{pump_number}_{suffix}")
            entity_id = registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id)
            if entity_id is not None and registry.async_get(entity_id).entity_category is None:
                registry.async_update_entity(entity_id, entity_category=EntityCategory.DIAGNOSTIC)


def _accessory_sensors(chihiros_data: ChihirosData) -> list[SensorEntity]:
    """Build the fan and heater sensors of a device."""
    coordinator = chihiros_data.coordinator
    entities: list[SensorEntity] = []
    if has_led_feature(chihiros_data.device, LedFeature.FAN):
        entities.extend(
            ChihirosNotificationSensor(coordinator, chihiros_data.device, description, entity_category=None)
            for description in FAN_SENSOR_DESCRIPTIONS
        )
    if is_heater_capable(chihiros_data.device):
        device = heater_client(chihiros_data.device)
        entities.extend(
            ChihirosNotificationSensor(coordinator, device, description, entity_category=None)
            for description in HEATER_SENSOR_DESCRIPTIONS
        )
        entities.append(ChihirosHeaterAlarmSensor(coordinator, device))
    return entities


async def _async_request_initial_status(coordinator: ChihirosDataUpdateCoordinator) -> None:
    """Request an initial notification snapshot without blocking setup."""
    try:
        await coordinator.async_request_status()
    except Exception:
        _LOGGER.debug("Failed to request initial Chihiros status", exc_info=True)


class ChihirosNotificationSensor(
    PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator],
    SensorEntity,
):
    """Sensor backed by parsed Chihiros notification data."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: BaseChihirosClient,
        description: SensorEntityDescription,
        entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC,
        light_controls: LightControls | None = None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._light_controls = light_controls
        self._device = device
        set_entity_name(self, description.name)
        self._attr_unique_id = chihiros_unique_id(coordinator.address, description.key)
        self._attr_device_info = chihiros_device_info(device, coordinator.address)
        self._attr_device_class = description.device_class
        self._attr_native_unit_of_measurement = description.native_unit_of_measurement
        self._attr_state_class = description.state_class
        self._attr_entity_category = entity_category

    @property
    def available(self) -> bool:
        """Return whether the sensor is available."""
        if self.coordinator.always_available:
            return True
        return super().available

    @property
    def native_value(self) -> int | str | None:
        """Return the current sensor value."""
        value = self.coordinator.data.get(self.entity_description.key)
        if self.entity_description.key == ATTR_LAST_NOTIFICATION:
            if not isinstance(value, dict):
                return None
            return value.get("mode") or value.get("parsed_type")
        if self.entity_description.key == ATTR_SCHEDULE_POINTS:
            return self._schedule_state(value)
        return value

    def _schedule_state(self, value: object) -> str | None:
        controls = self._light_controls
        if controls is not None and controls.settings.schedule:
            # The lamp does not report scene schedules; show the one Home Assistant writes.
            plan = daily_schedule(self.hass, controls.settings, dt_util.now().date())
            return f"{plan.on:%H:%M}–{plan.off:%H:%M}, {plan.brightness}%"
        if value is None:
            return None
        return _format_schedule_state(value)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return detailed notification data."""
        if self.entity_description.key == ATTR_LAST_NOTIFICATION:
            notification = self.coordinator.data.get(ATTR_LAST_NOTIFICATION)
            if not isinstance(notification, dict):
                return None
            return notification
        if self.entity_description.key != ATTR_SCHEDULE_POINTS:
            return None
        points = self.coordinator.data.get(ATTR_SCHEDULE_POINTS)
        if points is None:
            return None
        return {"points": points}

    async def async_update(self) -> None:
        """Ask the device for a fresh status notification."""
        try:
            await self.coordinator.async_request_status()
        except Exception as ex:
            raise HomeAssistantError(f"Failed to request status for {self._device.name}") from ex


class ChihirosDosingSensorBase(
    PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator],
    SensorEntity,
):
    """Shared base for locally tracked dosing counters."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: DosingChihirosClient,
        totals: DosingDailyTotals,
        pump_idx: int,
        unique_id_suffix: str,
        name_suffix: str,
    ) -> None:
        """Initialize the dosing counter sensor."""
        super().__init__(coordinator)
        self._device = device
        self._coordinator = coordinator
        self._totals = totals
        self._pump_idx = pump_idx
        set_entity_name(self, name_suffix)
        self._attr_unique_id = chihiros_unique_id(coordinator.address, unique_id_suffix)
        self._attr_device_info = chihiros_device_info(device, coordinator.address)

    async def async_added_to_hass(self) -> None:
        """Subscribe to the local dosing state updates for this sensor."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._update_signal(), self.async_write_ha_state))

    def _update_signal(self) -> str:
        """Return the dispatcher signal that refreshes this sensor."""
        return self._totals.address_signal

    @property
    def available(self) -> bool:
        """Keep persisted dosing history readable independently of Bluetooth."""
        return True


class ChihirosDosingDailyTotalSensor(ChihirosDosingSensorBase):
    """Sensor for locally tracked manual dosing total for today."""

    _attr_device_class = SensorDeviceClass.VOLUME
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_suggested_display_precision = 1

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: DosingChihirosClient,
        totals: DosingDailyTotals,
        pump_idx: int,
    ) -> None:
        """Initialize the daily dosing total sensor."""
        pump_number = pump_idx + 1
        super().__init__(
            coordinator,
            device,
            totals,
            pump_idx,
            f"dosing_pump_{pump_number}_dosed_today",
            f"Pump {pump_number} HA manual doses today",
        )

    @property
    def native_value(self) -> float:
        """Return today's tracked total."""
        return self._totals.total_ml(self._pump_idx)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the pump-reported dosed-today value when a notification arrived."""
        device_value = _dosing_ul_value(self._coordinator.data.get(ATTR_DOSING_DAILY_UL), self._pump_idx)
        if device_value is None:
            return None
        return {"device_dosed_today_ml": device_value}


class ChihirosDosingLifetimeTotalSensor(ChihirosDosingSensorBase):
    """Sensor for the lifetime dosed volume of one pump."""

    _attr_device_class = SensorDeviceClass.VOLUME
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_suggested_display_precision = 1

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: DosingChihirosClient,
        totals: DosingDailyTotals,
        pump_idx: int,
    ) -> None:
        """Initialize the lifetime dosing volume sensor."""
        pump_number = pump_idx + 1
        super().__init__(
            coordinator,
            device,
            totals,
            pump_idx,
            f"dosing_pump_{pump_number}_total_ml",
            f"Pump {pump_number} HA manual dose total",
        )

    @property
    def native_value(self) -> float:
        """Return the lifetime tracked total volume."""
        return self._totals.lifetime_ml(self._pump_idx)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the pump-reported lifetime total when a notification arrived."""
        device_value = _dosing_ul_value(self._coordinator.data.get(ATTR_DOSING_LIFETIME_UL), self._pump_idx)
        if device_value is None:
            return None
        return {"device_total_ml": device_value}


class ChihirosDosingDeviceSensor(
    PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator],
    SensorEntity,
):
    """Per-channel value the pump reports; without a report, Home Assistant's own count.

    Home Assistant counts its manual doses and the doses of its schedules, so the
    dosed today and dosed in total values are known for pumps that never report them.
    """

    _attr_should_poll = False

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: DosingChihirosClient,
        pump_idx: int,
        description: SensorEntityDescription,
        totals: DosingDailyTotals | None = None,
    ) -> None:
        """Create a device-reported sensor for one pump."""
        super().__init__(coordinator)
        self.entity_description = description
        self._pump_idx = pump_idx
        self._totals = totals
        pump_number = pump_idx + 1
        set_entity_name(self, f"Pump {pump_number} {description.name.lower()}")
        self._attr_unique_id = chihiros_unique_id(coordinator.address, f"dosing_pump_{pump_number}_{description.key}")
        self._attr_device_info = chihiros_device_info(device, coordinator.address)
        self._attr_state_class = description.state_class

    async def async_added_to_hass(self) -> None:
        """Refresh when Home Assistant counts a dose."""
        await super().async_added_to_hass()
        if self._totals is not None:
            self.async_on_remove(
                async_dispatcher_connect(self.hass, self._totals.address_signal, self.async_write_ha_state)
            )

    def _reported(self) -> float | None:
        return _dosing_ul_value(self.coordinator.data.get(self.entity_description.key), self._pump_idx)

    def _counted(self) -> float | None:
        """Return Home Assistant's own count of this volume."""
        if self._totals is None:
            return None
        if self.entity_description.key == ATTR_DOSING_DAILY_UL:
            return round(self._totals.total_ml(self._pump_idx) + self._totals.scheduled_ml(self._pump_idx), 1)
        return round(self._totals.lifetime_ml(self._pump_idx) + self._totals.scheduled_lifetime_ml(self._pump_idx), 1)

    @property
    def available(self) -> bool:
        """Retain lifetime readouts through Bluetooth gaps; daily counters stay live unless counted here."""
        if self.entity_description.key == ATTR_DOSING_LIFETIME_UL or self.coordinator.always_available:
            return True
        if self.entity_description.key == ATTR_DOSING_DAILY_UL and self._reported() is None and self._totals:
            return True
        return super().available

    @property
    def native_value(self) -> str | float | None:
        """Return the reported mode or volume; for volumes not reported, Home Assistant's count."""
        if self.entity_description.key == ATTR_DOSING_SCHEDULE_MODE:
            values = self.coordinator.data.get(self.entity_description.key)
            return values[self._pump_idx] if values is not None else None
        reported = self._reported()
        return reported if reported is not None else self._counted()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Say whether the pump reported the volume or Home Assistant counted it."""
        if self.entity_description.key == ATTR_DOSING_SCHEDULE_MODE:
            return None
        return {"source": "pump" if self._reported() is not None else "home_assistant"}


class ChihirosDosingLifetimeCyclesSensor(ChihirosDosingSensorBase):
    """Sensor for the lifetime dose count of one pump."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = "cycles"
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: DosingChihirosClient,
        totals: DosingDailyTotals,
        pump_idx: int,
    ) -> None:
        """Initialize the lifetime dosing cycles sensor."""
        pump_number = pump_idx + 1
        super().__init__(
            coordinator,
            device,
            totals,
            pump_idx,
            f"dosing_pump_{pump_number}_total_cycles",
            f"Pump {pump_number} HA manual dose cycles",
        )

    @property
    def native_value(self) -> int:
        """Return the lifetime tracked dose count."""
        return self._totals.lifetime_cycles(self._pump_idx)


class ChihirosDosingLastCalibrationSensor(ChihirosDosingSensorBase):
    """Sensor for the time one pump was last calibrated through the wizard."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: DosingChihirosClient,
        totals: DosingDailyTotals,
        calibration: DosingCalibrationTracker,
        pump_idx: int,
    ) -> None:
        """Initialize the last-calibration timestamp sensor."""
        pump_number = pump_idx + 1
        super().__init__(
            coordinator,
            device,
            totals,
            pump_idx,
            f"dosing_pump_{pump_number}_last_calibration",
            f"Pump {pump_number} last calibration",
        )
        self._calibration = calibration

    def _update_signal(self) -> str:
        """Refresh on calibration record updates."""
        return self._calibration.address_signal

    @property
    def native_value(self) -> datetime | None:
        """Return the channel's last calibration timestamp, if recorded."""
        return self._calibration.calibrated_at(self._pump_idx)


def _dosing_ul_value(values: object, pump_idx: int) -> float | None:
    """Return one pump's device-reported microliter counter in mL, if present."""
    if not isinstance(values, (list, tuple)) or pump_idx >= len(values):
        return None
    value = values[pump_idx]
    if not isinstance(value, (int, float)):
        return None
    return round(value / 1000, 1)


def _format_schedule_state(points: tuple[dict[str, Any], ...]) -> str:
    """Return a compact display value for schedule points."""
    if not points:
        return "No schedule"
    formatted_points = [_format_schedule_point(point) for point in points]
    schedule = "; ".join(formatted_points)
    if len(schedule) <= MAX_SENSOR_STATE_LENGTH:
        return schedule
    return f"{len(points)} points"


def _format_schedule_point(point: dict[str, Any]) -> str:
    """Return one compact schedule point."""
    levels = point.get("levels", {})
    if not isinstance(levels, dict) or not levels:
        return str(point.get("time", "unknown"))
    unique_levels = set(levels.values())
    if len(unique_levels) == 1:
        return f"{point.get('time', 'unknown')} {unique_levels.pop()}%"
    level_text = "/".join(f"{color[:1].upper()}{level}" for color, level in levels.items())
    return f"{point.get('time', 'unknown')} {level_text}"
