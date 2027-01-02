"""Sensor platform for Chihiros notification data."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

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
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .co2 import ChihirosCo2OverrideSensor
from .const import DOMAIN
from .container import container_entities
from .coordinator import (
    ATTR_DOSING_DAILY_UL,
    ATTR_DOSING_LIFETIME_UL,
    ATTR_DOSING_SCHEDULE_MODE,
    ATTR_FAN_AMBIENT_TEMPERATURE_CELSIUS,
    ATTR_FAN_HUMIDITY_PERCENT,
    ATTR_FAN_RPM,
    ATTR_FAN_TEMPERATURE_CELSIUS,
    ATTR_FIRMWARE_VERSION,
    ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS,
    ATTR_HEATER_MEASURED_POWER_WATTS,
    ATTR_HEATER_POWER_WATTS,
    ATTR_HEATER_WORK_TIME_HOURS,
    ATTR_LAST_NOTIFICATION,
    ATTR_SCHEDULE_POINTS,
    MODE_AUTO,
    MODE_MANUAL,
    ChihirosDataUpdateCoordinator,
)
from .dosing import DosingDailyTotals, is_legacy_dosing_pump
from .entity import ChihirosCoordinatorEntity, chihiros_unique_id
from .heater import ChihirosHeaterAlarmSensor
from .lib.chihiros_led_control.models import LedFeature
from .lib.chihiros_led_control.power import PowerEstimate
from .lib.chihiros_led_control.protocol.dosing import DYDOSE_REPORTED_MODES
from .lib.chihiros_led_control.protocol.notifications import (
    DosingDailyNotification,
    DosingModesNotification,
    DosingTotalsNotification,
    FanStatusNotification,
    FanTemperatureNotification,
    HeaterPowerNotification,
    HeaterStatusNotification,
    HeaterTemperatureNotification,
    ParsedNotification,
    RuntimeNotification,
    ScheduleSnapshotNotification,
)
from .models import (
    ChihirosData,
    Co2ChihirosData,
    DosingChihirosData,
    FanChihirosData,
    HeaterChihirosData,
    LedChihirosData,
    StirrerChihirosData,
)
from .runtime import DosingChihirosClient, has_led_feature

_LOGGER = logging.getLogger(__name__)

MAX_SENSOR_STATE_LENGTH = 255


SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_FIRMWARE_VERSION,
        translation_key="firmware_version",
    ),
    SensorEntityDescription(
        key=ATTR_SCHEDULE_POINTS,
        translation_key="schedule",
    ),
    SensorEntityDescription(
        key=ATTR_LAST_NOTIFICATION,
        translation_key="last_notification",
    ),
)

FAN_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_FAN_RPM,
        translation_key="fan_speed",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key=ATTR_FAN_TEMPERATURE_CELSIUS,
        translation_key="fan_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
)

STANDALONE_FAN_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_FAN_TEMPERATURE_CELSIUS,
        translation_key="fan_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key=ATTR_FAN_AMBIENT_TEMPERATURE_CELSIUS,
        translation_key="fan_ambient_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key=ATTR_FAN_HUMIDITY_PERCENT,
        translation_key="fan_humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
)

HEATER_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS,
        translation_key="heater_current_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key=ATTR_HEATER_MEASURED_POWER_WATTS,
        translation_key="heater_measured_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key=ATTR_HEATER_POWER_WATTS,
        translation_key="heater_configured_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SensorEntityDescription(
        key=ATTR_HEATER_WORK_TIME_HOURS,
        translation_key="heater_runtime",
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
)

DOSING_DEVICE_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(
        key=ATTR_DOSING_DAILY_UL,
        translation_key="pump_dosed_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key=ATTR_DOSING_LIFETIME_UL,
        translation_key="pump_total",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
)


DOSING_LOCAL_DESCRIPTIONS = (
    SensorEntityDescription(
        key="dosed_today",
        translation_key="pump_ha_doses_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="total_ml",
        translation_key="pump_ha_dose_total",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="estimated_total",
        translation_key="pump_estimated_total",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key="total_cycles",
        translation_key="pump_ha_dose_cycles",
        native_unit_of_measurement="cycles",
        suggested_display_precision=0,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="last_calibration",
        translation_key="pump_last_calibration",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


DYDOSE_MODE_DESCRIPTION = SensorEntityDescription(
    key=ATTR_DOSING_SCHEDULE_MODE,
    translation_key="pump_schedule_mode",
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
    if isinstance(chihiros_data, Co2ChihirosData):
        if chihiros_data.device.supports_temporary_override:
            async_add_entities([ChihirosCo2OverrideSensor(chihiros_data)])
        return
    if isinstance(chihiros_data, DosingChihirosData):
        _async_setup_dosing_sensors(hass, entry, chihiros_data, async_add_entities)
        return

    skip_led_snapshots = isinstance(chihiros_data, (HeaterChihirosData, FanChihirosData, StirrerChihirosData))
    skipped_keys = HEATER_SKIPPED_SENSOR_KEYS if skip_led_snapshots else ()
    _remove_skipped_sensors(hass, entry, chihiros_data.coordinator.address, skipped_keys)
    async_add_entities(
        [
            *(
                ChihirosNotificationSensor(chihiros_data, description)
                for description in SENSOR_DESCRIPTIONS
                if description.key not in skipped_keys
            ),
            *_accessory_sensors(chihiros_data),
        ]
    )
    if not isinstance(chihiros_data, StirrerChihirosData):
        entry.async_create_background_task(
            hass, _async_request_initial_status(chihiros_data.coordinator), "initial status"
        )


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
    entry: ConfigEntry,
    chihiros_data: DosingChihirosData,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the per-pump sensors of a dosing pump and request its counters."""
    totals = chihiros_data.dosing_totals
    _migrate_local_dosing_categories(hass, chihiros_data.coordinator.address, totals.pump_count)
    entities: list[SensorEntity] = []
    descriptions = _pump_sensor_descriptions(chihiros_data.device)
    for pump_idx in range(totals.pump_count):
        entities.extend(
            ChihirosDosingLocalSensor(chihiros_data, pump_idx, description) for description in DOSING_LOCAL_DESCRIPTIONS
        )
        entities.extend(
            ChihirosDosingDeviceSensor(
                chihiros_data,
                pump_idx,
                description,
                totals if description.key == ATTR_DOSING_DAILY_UL else None,
            )
            for description in descriptions
        )
    entities.extend(container_entities(chihiros_data, "sensor"))
    async_add_entities(entities)
    entry.async_create_background_task(hass, _async_request_initial_status(chihiros_data.coordinator), "initial status")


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
    """Build the lamp write diagnostic and fan or heater sensors."""
    entities: list[SensorEntity] = []
    if isinstance(chihiros_data, LedChihirosData):
        entities.append(ChihirosLastScheduleWriteSensor(chihiros_data))
        if chihiros_data.device.power_profile is not None:
            entities.append(ChihirosLedPowerSensor(chihiros_data))
    if has_led_feature(chihiros_data.device, LedFeature.FAN):
        entities.extend(
            ChihirosNotificationSensor(chihiros_data, description, entity_category=None)
            for description in FAN_SENSOR_DESCRIPTIONS
        )
    elif isinstance(chihiros_data, FanChihirosData):
        entities.extend(
            ChihirosNotificationSensor(chihiros_data, description, entity_category=None)
            for description in STANDALONE_FAN_SENSOR_DESCRIPTIONS
        )
    if isinstance(chihiros_data, HeaterChihirosData):
        entities.extend(
            ChihirosNotificationSensor(chihiros_data, description, entity_category=None)
            for description in HEATER_SENSOR_DESCRIPTIONS
        )
        entities.append(ChihirosHeaterAlarmSensor(chihiros_data))
    return entities


class ChihirosLedPowerSensor(ChihirosCoordinatorEntity, SensorEntity):
    """Estimated wattage sensor for dynamic-power LED models."""

    _attr_has_entity_name = True
    _attr_translation_key = "estimated_power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _notification_types: tuple[type[ParsedNotification], ...] | None = (FanStatusNotification,)

    def __init__(self, data: LedChihirosData) -> None:
        """Initialize the estimated power sensor."""
        super().__init__(data, "estimated_power")
        self._data = data
        self._device = data.device
        self._store = data.light_schedule
        self._scheduled: PowerEstimate | None = None
        self._last_schedule_key: tuple[Any, ...] | None = None
        self._cached_manual_key: tuple[Any, ...] | None = None
        self._cached_manual_estimate: PowerEstimate | None = None

    async def async_added_to_hass(self) -> None:
        """Follow program edits and lamp-local minute boundaries without polling BLE."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._store._signal, self._handle_coordinator_update))
        self.async_on_remove(async_track_time_change(self.hass, self._tick, second=0))
        self._update_schedule(dt_util.now())

    @callback
    def _tick(self, now: datetime) -> None:
        if self.coordinator.commanded_mode == MODE_AUTO:
            previous = self._scheduled
            self._update_schedule(now)
            if previous != self._scheduled:
                self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.active_notification is not None and not isinstance(
            self.coordinator.active_notification, FanStatusNotification
        ):
            return
        self._update_schedule(dt_util.now())
        super()._handle_coordinator_update()

    def _update_schedule(self, now: datetime) -> None:
        if self.coordinator.commanded_mode != MODE_AUTO or self._store.saved_kind not in ("scene", "curve"):
            self._scheduled = None
            self._last_schedule_key = None
            return
        if (write := self._store.last_sent) is None:
            self._scheduled = None
            self._last_schedule_key = None
            return
        levels = write.levels_at(now, self._device.model.color_channels)
        if levels is None:
            self._scheduled = None
            self._last_schedule_key = None
            return
        fan_present = self._device.fan_present
        schedule_key = (tuple(levels.items()), fan_present)
        if schedule_key == self._last_schedule_key:
            return
        profile = self._device.power_profile
        assert profile is not None
        self._scheduled = profile.estimate_power(levels, fan_present=fan_present)
        self._last_schedule_key = schedule_key

    @property
    def _estimate(self) -> PowerEstimate | None:
        if self.coordinator.commanded_mode == MODE_AUTO:
            return self._scheduled
        if self.coordinator.commanded_mode != MODE_MANUAL:
            return None
        if (estimate := self._device.power_estimate) is not None:
            return estimate
        manual_levels = self._store.manual_levels
        if self._store.temporary.active or not manual_levels:
            return None
        fan_present = self._device.fan_present
        cache_key = (tuple(manual_levels.items()), fan_present)
        if cache_key == self._cached_manual_key:
            return self._cached_manual_estimate
        if not self._data.valid_manual_levels(manual_levels):
            self._cached_manual_key = cache_key
            self._cached_manual_estimate = None
            return None
        profile = self._device.power_profile
        assert profile is not None
        levels = {ch: manual_levels[name] for name, ch in self._device.model.color_channels.items()}
        estimate = profile.estimate_power(levels, fan_present=fan_present)
        self._cached_manual_key = cache_key
        self._cached_manual_estimate = estimate
        return estimate

    @property
    def native_value(self) -> int | None:
        """Return the displayed wattage matching the vendor app."""
        estimate = self._estimate
        return None if estimate is None else estimate.display_watts

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return raw, PSU-adjusted, and dynamic per-channel budget details."""
        profile = self._device.power_profile
        assert profile is not None
        basis, display = profile.active_limits(fan_present=self._device.fan_present)
        limits = {"max_power": profile.max_power, "display_basis": basis, "max_show_power": display}
        if profile.lower_power is not None:
            limits["fan_present"] = self._device.fan_present
        estimate = self._estimate
        if estimate is None:
            return limits
        attributes = {
            **limits,
            "source": self._store.saved_kind if self._scheduled is not None else "manual",
            "used_watts": estimate.used_watts,
            "raw_watts": round(estimate.raw_watts, 2),
            "max_led_power": round(estimate.max_led_power, 2),
            "remaining_raw_watts": round(estimate.remaining_raw_watts, 2),
        }
        if self._scheduled is None:
            attributes["available_levels"] = {
                name: estimate.available_levels[ch] for name, ch in self._device.colors.items()
            }
        return attributes


async def _async_request_initial_status(coordinator: ChihirosDataUpdateCoordinator) -> None:
    """Request an initial notification snapshot without blocking setup."""
    try:
        await coordinator.async_request_status()
    except Exception:
        _LOGGER.debug("Failed to request initial Chihiros status", exc_info=True)


class ChihirosLastScheduleWriteSensor(ChihirosCoordinatorEntity, SensorEntity):
    """Timestamp and details of the last successful HA schedule write, not lamp readback."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_schedule_sent"
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, data: LedChihirosData) -> None:
        """Initialize the lamp's local schedule diagnostic."""
        super().__init__(data, "last_schedule_sent")
        self._store = data.light_schedule

    @property
    def available(self) -> bool:
        """Keep local write history available when the lamp is offline."""
        return True

    @property
    def native_value(self) -> datetime | None:
        """Return when Home Assistant last finished writing a schedule."""
        last_sent = self._store.last_sent
        return None if last_sent is None else last_sent.sent_at

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the action and its requested settings."""
        last_sent = self._store.last_sent
        return None if last_sent is None else last_sent.attributes


_SENSOR_NOTIFICATION_TYPES: dict[str, tuple[type[ParsedNotification], ...] | None] = {
    ATTR_FIRMWARE_VERSION: (RuntimeNotification, FanStatusNotification, ScheduleSnapshotNotification),
    ATTR_SCHEDULE_POINTS: (ScheduleSnapshotNotification,),
    ATTR_LAST_NOTIFICATION: None,
    ATTR_FAN_RPM: (FanStatusNotification,),
    ATTR_FAN_TEMPERATURE_CELSIUS: (FanStatusNotification, FanTemperatureNotification),
    ATTR_FAN_AMBIENT_TEMPERATURE_CELSIUS: (FanTemperatureNotification,),
    ATTR_FAN_HUMIDITY_PERCENT: (FanTemperatureNotification,),
    ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS: (HeaterTemperatureNotification,),
    ATTR_HEATER_MEASURED_POWER_WATTS: (HeaterTemperatureNotification,),
    ATTR_HEATER_POWER_WATTS: (HeaterPowerNotification,),
    ATTR_HEATER_WORK_TIME_HOURS: (HeaterStatusNotification,),
}


class ChihirosNotificationSensor(ChihirosCoordinatorEntity, SensorEntity):
    """Sensor backed by parsed Chihiros notification data."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        data: ChihirosData,
        description: SensorEntityDescription,
        entity_category: EntityCategory | None = EntityCategory.DIAGNOSTIC,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(data, description.key)
        self.entity_description = description
        self._device = data.device
        self._attr_entity_category = entity_category
        self._notification_types = _SENSOR_NOTIFICATION_TYPES.get(description.key)
        self._last_sensor_state: tuple[bool, Any, Any] | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Skip state writes when the relevant notification value is unchanged."""
        notification = self.coordinator.active_notification
        if notification is not None:
            types = self._notification_types
            if types is not None and not isinstance(notification, types):
                return
        key = self.entity_description.key
        state = (self.available, self.coordinator.data.get(key))
        if state == self._last_sensor_state:
            return
        self._last_sensor_state = state
        self.async_write_ha_state()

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
        if self.entity_description.key == ATTR_SCHEDULE_POINTS and value is not None:
            return _format_schedule_state(value)
        return value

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


class ChihirosDosingLocalSensor(ChihirosCoordinatorEntity, SensorEntity):
    """A locally tracked dosing value for one channel."""

    _notification_types = (DosingDailyNotification, DosingTotalsNotification)

    def __init__(self, data: DosingChihirosData, pump_idx: int, description: SensorEntityDescription) -> None:
        """Initialize one local counter or calibration sensor."""
        super().__init__(data, f"dosing_pump_{pump_idx + 1}_{description.key}")
        self.entity_description = description
        self._totals = data.dosing_totals
        self._calibration = data.dosing_calibration
        self._pump_idx = pump_idx
        self._last_device_attributes = self.extra_state_attributes
        self._attr_translation_placeholders = {"pump": str(pump_idx + 1)}

    def _handle_coordinator_update(self) -> None:
        """Only device counter changes affect local sensor attributes."""
        notification = self.coordinator.active_notification
        if notification is not None and not isinstance(notification, self._notification_types):
            return
        attributes = self.extra_state_attributes
        if attributes != self._last_device_attributes:
            self._last_device_attributes = attributes
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Subscribe to updates from the relevant local tracker."""
        await super().async_added_to_hass()
        if self.entity_description.key == "last_calibration":
            signal = self._calibration.address_signal
        else:
            signal = self._totals.channel_signal(self._pump_idx)
        self.async_on_remove(async_dispatcher_connect(self.hass, signal, self.async_write_ha_state))

    @property
    def available(self) -> bool:
        """Keep local history available when the pump is offline."""
        return True

    @property
    def native_value(self) -> float | int | datetime | None:
        """Return the locally tracked value for this channel."""
        key = self.entity_description.key
        if key == "dosed_today":
            return self._totals.total_ml(self._pump_idx)
        if key == "total_ml":
            return self._totals.lifetime_ml(self._pump_idx)
        if key == "estimated_total":
            return round(
                self._totals.lifetime_ml(self._pump_idx) + self._totals.scheduled_lifetime_ml(self._pump_idx), 1
            )
        if key == "total_cycles":
            return self._totals.lifetime_cycles(self._pump_idx)
        return self._calibration.calibrated_at(self._pump_idx)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Include device-reported totals alongside corresponding local counters."""
        keys = {
            "dosed_today": (ATTR_DOSING_DAILY_UL, "device_dosed_today_ml"),
            "total_ml": (ATTR_DOSING_LIFETIME_UL, "device_total_ml"),
        }
        pair = keys.get(self.entity_description.key)
        if pair is None:
            return None
        device_value = _dosing_ul_value(self.coordinator.data.get(pair[0]), self._pump_idx)
        return None if device_value is None else {pair[1]: device_value}


class ChihirosDosingDeviceSensor(ChihirosCoordinatorEntity, SensorEntity):
    """Per-channel value reported by the pump, with an HA fallback for today's volume."""

    _notification_types = (DosingDailyNotification, DosingTotalsNotification, DosingModesNotification)

    def __init__(
        self,
        data: DosingChihirosData,
        pump_idx: int,
        description: SensorEntityDescription,
        totals: DosingDailyTotals | None = None,
    ) -> None:
        """Initialize a device-reported channel sensor."""
        pump_number = pump_idx + 1
        super().__init__(data, f"dosing_pump_{pump_number}_{description.key}")
        self.entity_description = description
        self._pump_idx = pump_idx
        self._totals = totals
        self._attr_translation_placeholders = {"pump": str(pump_number)}
        self._last_sensor_state = self._sensor_state()

    def _sensor_state(self) -> tuple[bool, str | float | None, dict[str, Any] | None]:
        return self.available, self.native_value, self.extra_state_attributes

    def _handle_coordinator_update(self) -> None:
        notification = self.coordinator.active_notification
        if notification is not None and not isinstance(notification, self._notification_types):
            return
        state = self._sensor_state()
        if state != self._last_sensor_state:
            self._last_sensor_state = state
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        """Subscribe to local updates when the sensor has a fallback."""
        await super().async_added_to_hass()
        if self._totals is not None:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass, self._totals.channel_signal(self._pump_idx), self._handle_totals_update
                )
            )

    @callback
    def _handle_totals_update(self) -> None:
        """Refresh only when the device has not reported its own daily counter."""
        if self._reported() is None:
            self._handle_coordinator_update()

    def _reported(self) -> float | None:
        return _dosing_ul_value(self.coordinator.data.get(self.entity_description.key), self._pump_idx)

    def _counted_today(self) -> float | None:
        if self._totals is None:
            return None
        return round(self._totals.total_ml(self._pump_idx) + self._totals.scheduled_ml(self._pump_idx), 1)

    @property
    def available(self) -> bool:
        """Keep retained totals and local fallback values available offline."""
        if self.entity_description.key == ATTR_DOSING_LIFETIME_UL or self.coordinator.always_available:
            return True
        if self._totals is not None and self._reported() is None:
            return True
        return super().available

    @property
    def native_value(self) -> str | float | None:
        """Return the reported value or the local daily estimate."""
        if self.entity_description.key == ATTR_DOSING_SCHEDULE_MODE:
            values = self.coordinator.data.get(self.entity_description.key)
            return values[self._pump_idx] if values is not None else None
        reported = self._reported()
        return reported if reported is not None else self._counted_today()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Identify the source of the displayed volume."""
        if self.entity_description.key == ATTR_DOSING_SCHEDULE_MODE:
            return None
        if self._reported() is not None:
            return {"source": "pump"}
        return {"source": "home_assistant"} if self._totals is not None else None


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
