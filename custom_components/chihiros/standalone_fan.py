"""Home Assistant entities for standalone Chihiros cooling fans (DYFAN / DYNFAN)."""

# Standard Home Assistant entity overrides keep self-explanatory signatures.
# ruff: noqa: D102, D107

from __future__ import annotations

import datetime
import functools
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.number import NumberDeviceClass, NumberMode, RestoreNumber
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .models import ChihirosData, FanChihirosData
from .service_utils import DEVICE_SELECTOR_SCHEMA, parse_start_minutes, resolve_service_device
from .vendor.chihiros_led_control.protocol.fan import FanSchedulePeriod

SERVICE_SET_FAN_SCHEDULE = "set_fan_schedule"
FAN_PRESET_MANUAL = "Manual"
FAN_PRESET_AUTO = "Auto"
FAN_PRESET_TIMED = "Timed"
FAN_PRESET_MODES = [FAN_PRESET_MANUAL, FAN_PRESET_AUTO, FAN_PRESET_TIMED]
_FAN_PERIOD_SCHEMA = vol.Schema(
    {
        vol.Required("start"): vol.Any(str, datetime.time),
        vol.Required("end"): vol.Any(str, datetime.time),
        vol.Required("speed"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
        vol.Optional("weekdays", default=127): vol.All(vol.Coerce(int), vol.Range(min=0, max=127)),
    }
)
FAN_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required("periods"): vol.All(list, [_FAN_PERIOD_SCHEMA]),
    }
)


class _StandaloneFanBase(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, data: FanChihirosData, suffix: str, name: str) -> None:
        super().__init__(data.coordinator)
        self._fan_data = data
        self._attr_name = name
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, suffix)
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    @property
    def available(self) -> bool:
        return self.coordinator.always_available or super().available


def _fan_schedule_store(hass: HomeAssistant, address: str) -> Store[Any]:
    safe = address.lower().replace(":", "_")
    return Store(hass, 1, f"{DOMAIN}.fan_schedule.{safe}", atomic_writes=True)


def _schedule_periods(saved: list[dict[str, Any]]) -> list[FanSchedulePeriod]:
    periods: list[FanSchedulePeriod] = []
    for raw in saved:
        start_m = parse_start_minutes(raw["start"])
        end_m = parse_start_minutes(raw["end"])
        periods.append(
            FanSchedulePeriod(
                start=datetime.time(start_m // 60, start_m % 60),
                end=datetime.time(end_m // 60, end_m % 60),
                speed=int(raw["speed"]),
                weekdays=int(raw["weekdays"]),
            )
        )
    return periods


class ChihirosStandaloneFanEntity(_StandaloneFanBase, FanEntity, RestoreEntity):
    """Manual, auto-temperature, and timed schedule control for a standalone cooling fan."""

    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.PRESET_MODE
    )
    _attr_preset_modes = FAN_PRESET_MODES

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan", "Fan")
        self._percentage = 0
        self._is_on = False

    @property
    def is_on(self) -> bool:
        return self._is_on

    @property
    def percentage(self) -> int:
        return self._percentage

    @property
    def preset_mode(self) -> str:
        return self._fan_data.fan_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"saved_fan_schedule": list(self._fan_data.fan_schedule)}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._restore_store()
        await self._restore_last_state()
        self.async_write_ha_state()

    async def _restore_store(self) -> None:
        stored = await _fan_schedule_store(self.hass, self.coordinator.address).async_load()
        if isinstance(stored, dict):
            periods = stored.get("periods")
            mode = stored.get("mode")
            if isinstance(periods, list):
                self._fan_data.fan_schedule = periods
            if mode in FAN_PRESET_MODES:
                self._fan_data.fan_mode = mode
        elif isinstance(stored, list) and stored:
            self._fan_data.fan_schedule = stored
            self._fan_data.fan_mode = FAN_PRESET_TIMED

    async def _restore_last_state(self) -> None:
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        percentage = last_state.attributes.get("percentage")
        if isinstance(percentage, int | float):
            self._percentage = int(percentage)
        if last_state.state in ("on", "off"):
            self._is_on = last_state.state == "on"

    async def _persist_state(self) -> None:
        await _fan_schedule_store(self.hass, self.coordinator.address).async_save(
            {"periods": self._fan_data.fan_schedule, "mode": self._fan_data.fan_mode}
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in FAN_PRESET_MODES:
            raise HomeAssistantError(f"Unsupported fan mode: {preset_mode}")
        if preset_mode == FAN_PRESET_TIMED:
            if not self._fan_data.fan_schedule:
                raise HomeAssistantError("Save a timed schedule before selecting Timed mode")
            await self._fan_data.device.set_schedule(_schedule_periods(self._fan_data.fan_schedule))  # type: ignore[attr-defined]
        elif preset_mode == FAN_PRESET_AUTO:
            pair = self._fan_data.fan_temp_pair
            await self._fan_data.device.set_temperature_range(pair["low"], pair["high"])  # type: ignore[attr-defined]
        else:
            await self._fan_data.device.set_speed(self._percentage)  # type: ignore[attr-defined]
        self._fan_data.fan_mode = preset_mode
        await self._persist_state()
        self.async_write_ha_state()

    async def async_set_percentage(self, percentage: int) -> None:
        await self._fan_data.device.set_speed(percentage)  # type: ignore[attr-defined]
        self._percentage = percentage
        self._is_on = percentage > 0
        self._fan_data.fan_mode = FAN_PRESET_MANUAL
        await self._persist_state()
        self.async_write_ha_state()

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs: Any) -> None:
        if preset_mode is not None:
            await self.async_set_preset_mode(preset_mode)
            if percentage is None:
                self._is_on = True
                self.async_write_ha_state()
                return
        target = self._percentage or 50 if percentage is None else percentage
        await self.async_set_percentage(target)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_percentage(0)


class _StandaloneFanTempNumber(_StandaloneFanBase, RestoreNumber):
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, data: FanChihirosData, suffix: str, name: str, initial: int) -> None:
        super().__init__(data, suffix, name)
        self._value = float(initial)

    @property
    def native_value(self) -> float:
        return self._value

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._value = float(last.native_value)


class ChihirosStandaloneFanLowTempNumber(_StandaloneFanTempNumber):
    """Auto-mode low threshold (°C)."""

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_low_temp", "Fan stop temperature", data.fan_temp_pair["low"])

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._fan_data.fan_temp_pair["low"] = int(self._value)

    @property
    def native_value(self) -> float:
        return float(self._fan_data.fan_temp_pair["low"])

    async def async_set_native_value(self, value: float) -> None:
        low = int(value)
        pair = self._fan_data.fan_temp_pair
        high = max(pair["high"], low + 1)
        await self._fan_data.device.set_temperature_range(low, high)  # type: ignore[attr-defined]
        pair["low"], pair["high"] = low, high
        self._fan_data.coordinator.async_update_listeners()


class ChihirosStandaloneFanHighTempNumber(_StandaloneFanTempNumber):
    """Auto-mode high threshold (°C)."""

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_high_temp", "Fan start temperature", data.fan_temp_pair["high"])

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._fan_data.fan_temp_pair["high"] = int(self._value)

    @property
    def native_value(self) -> float:
        return float(self._fan_data.fan_temp_pair["high"])

    async def async_set_native_value(self, value: float) -> None:
        high = int(value)
        pair = self._fan_data.fan_temp_pair
        low = min(pair["low"], high - 1)
        await self._fan_data.device.set_temperature_range(low, high)  # type: ignore[attr-defined]
        pair["low"], pair["high"] = low, high
        self._fan_data.coordinator.async_update_listeners()


class ChihirosStandaloneFanAlertTempNumber(_StandaloneFanTempNumber):
    """Over-temperature alert threshold (°C)."""

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_alert_temp", "Alert temperature", 35)

    async def async_set_native_value(self, value: float) -> None:
        temp = int(value)
        await self._fan_data.device.set_alert_temperature(temp)  # type: ignore[attr-defined]
        self._value = float(temp)
        self.async_write_ha_state()


class ChihirosStandaloneFanCalibrateNumber(_StandaloneFanTempNumber):
    """Reference probe calibration temperature (°C)."""

    _attr_native_step = 0.1

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_calibrate_temp", "Calibration temperature", 25)

    async def async_set_native_value(self, value: float) -> None:
        temp = round(float(value), 1)
        await self._fan_data.device.calibrate_temperature(temp)  # type: ignore[attr-defined]
        self._value = temp
        self.async_write_ha_state()


class ChihirosStandaloneFanEcoSwitch(_StandaloneFanBase, SwitchEntity, RestoreEntity):
    """Eco mode switch for standalone cooling fans."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_eco_mode", "Eco mode")
        self._is_on = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ("on", "off"):
            self._is_on = last_state.state == "on"

    @property
    def is_on(self) -> bool:
        return self._is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._fan_data.device.set_eco_mode(True)  # type: ignore[attr-defined]
        self._is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._fan_data.device.set_eco_mode(False)  # type: ignore[attr-defined]
        self._is_on = False
        self.async_write_ha_state()


def standalone_fan_entities(data: ChihirosData, platform: str) -> list[Any]:
    """Return standalone fan entities for the requested HA platform."""
    if not isinstance(data, FanChihirosData):
        return []
    if platform == "fan":
        return [ChihirosStandaloneFanEntity(data)]
    if platform == "number":
        return [
            ChihirosStandaloneFanLowTempNumber(data),
            ChihirosStandaloneFanHighTempNumber(data),
            ChihirosStandaloneFanAlertTempNumber(data),
            ChihirosStandaloneFanCalibrateNumber(data),
        ]
    if platform == "switch":
        return [ChihirosStandaloneFanEcoSwitch(data)]
    return []


async def _async_set_fan_schedule(hass: HomeAssistant, call: ServiceCall) -> None:
    """Replace or clear a standalone cooling fan's timed schedule."""
    data = resolve_service_device(hass, call.data)
    if not isinstance(data, FanChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a standalone cooling fan")
    periods: list[FanSchedulePeriod] = []
    saved: list[dict[str, Any]] = []
    for raw in call.data["periods"]:
        start_m = parse_start_minutes(raw["start"])
        end_m = parse_start_minutes(raw["end"])
        start = datetime.time(start_m // 60, start_m % 60)
        end = datetime.time(end_m // 60, end_m % 60)
        speed = int(raw["speed"])
        weekdays = int(raw["weekdays"])
        periods.append(FanSchedulePeriod(start=start, end=end, speed=speed, weekdays=weekdays))
        saved.append(
            {"start": start.strftime("%H:%M"), "end": end.strftime("%H:%M"), "speed": speed, "weekdays": weekdays}
        )
    if periods:
        await data.device.set_schedule(periods)  # type: ignore[attr-defined]
    else:
        await data.device.clear_schedule()  # type: ignore[attr-defined]
    data.fan_schedule = saved
    data.fan_mode = FAN_PRESET_TIMED if saved else FAN_PRESET_MANUAL
    await _fan_schedule_store(hass, data.coordinator.address).async_save(
        {"periods": saved, "mode": data.fan_mode}
    )
    data.coordinator.async_update_listeners()


def async_register_fan_service(hass: HomeAssistant) -> None:
    """Register the standalone fan schedule service."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_FAN_SCHEDULE):
        return
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_FAN_SCHEDULE,
        functools.partial(_async_set_fan_schedule, hass),
        schema=FAN_SCHEDULE_SCHEMA,
    )


def async_remove_fan_service(hass: HomeAssistant) -> None:
    """Remove the standalone fan schedule service."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_FAN_SCHEDULE):
        hass.services.async_remove(DOMAIN, SERVICE_SET_FAN_SCHEDULE)
