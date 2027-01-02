"""Home Assistant entities for standalone Chihiros cooling fans (DYFAN / DYNFAN)."""

# Standard Home Assistant entity overrides keep self-explanatory signatures.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio
import datetime
import functools
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberExtraStoredData,
    NumberMode,
    RestoreNumber,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.restore_state import async_get as async_get_restore_state
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .entity import ChihirosCoordinatorEntity, chihiros_unique_id
from .lib.chihiros_led_control.exceptions import CharacteristicMissingError
from .lib.chihiros_led_control.protocol.fan import (
    FAN_DEFAULT_SCHEDULE_TEMP_C,
    FanSchedulePeriod,
    validate_fan_schedule_periods,
)
from .models import ChihirosData, FanChihirosData
from .service_utils import (
    DEVICE_SELECTOR_SCHEMA,
    async_require_device_control,
    finite_float,
    parse_start_minutes,
    resolve_service_device,
)

SERVICE_SET_FAN_SCHEDULE = "set_fan_schedule"
SERVICE_SET_FAN_THRESHOLDS = "set_fan_thresholds"
FAN_PRESET_MANUAL = "Manual"
FAN_PRESET_AUTO = "Auto"
FAN_PRESET_TIMED = "Timed"
FAN_PRESET_MODES = [FAN_PRESET_MANUAL, FAN_PRESET_AUTO, FAN_PRESET_TIMED]
FAN_MAX_SCHEDULE_PERIODS = 5
_FAN_WRITE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError, ValueError)


def _validate_fan_time(value: Any) -> str:
    try:
        total = parse_start_minutes(value)
    except (HomeAssistantError, TypeError, ValueError, vol.Invalid) as ex:
        raise vol.Invalid(str(ex)) from ex
    return f"{total // 60:02d}:{total % 60:02d}"


def _validate_fan_period(period: dict[str, Any]) -> dict[str, Any]:
    if period["start"] == period["end"] or (period["start"], period["end"]) == ("23:59", "00:00"):
        raise vol.Invalid("Fan schedule start and end times must differ")
    return period


_FAN_PERIOD_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("start"): _validate_fan_time,
            vol.Required("end"): _validate_fan_time,
            vol.Required("speed"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            vol.Optional("temperature_c", default=FAN_DEFAULT_SCHEDULE_TEMP_C): vol.All(
                vol.Coerce(int), vol.Range(min=0, max=100)
            ),
            vol.Optional("weekdays", default=127): vol.All(vol.Coerce(int), vol.Range(min=1, max=127)),
        }
    ),
    _validate_fan_period,
)


_FAN_EXPECTED_PERIODS_SCHEMA = vol.All(list, vol.Length(max=FAN_MAX_SCHEDULE_PERIODS), [_FAN_PERIOD_SCHEMA])


def _validate_fan_period_overlaps(periods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        validate_fan_schedule_periods(_schedule_periods(periods))
    except ValueError as ex:
        raise vol.Invalid(str(ex)) from ex
    return periods


_FAN_PERIODS_SCHEMA = vol.All(_FAN_EXPECTED_PERIODS_SCHEMA, _validate_fan_period_overlaps)
FAN_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required("periods"): _FAN_PERIODS_SCHEMA,
        vol.Optional("expected"): _FAN_EXPECTED_PERIODS_SCHEMA,
    }
)


def _validate_thresholds(data: dict[str, Any]) -> dict[str, Any]:
    low, high = data["stop_c"], data["start_c"]
    if not (0 <= low < high <= 100 and low.is_integer() and high.is_integer()):
        raise vol.Invalid("Stop and start temperatures must be whole degrees Celsius, with 0 <= stop < start <= 100")
    return data


_FAN_THRESHOLDS_SCHEMA = vol.All(
    vol.Schema(
        {
            **DEVICE_SELECTOR_SCHEMA,
            vol.Required("stop_c"): finite_float,
            vol.Required("start_c"): finite_float,
        }
    ),
    _validate_thresholds,
)


def fan_schedule_store(hass: HomeAssistant, address: str) -> Store[Any]:
    """Return the persistent store for one standalone cooling fan's mode and schedule."""
    safe = address.lower().replace(":", "_")
    return Store(hass, 1, f"{DOMAIN}.fan_schedule.{safe}", atomic_writes=True)


def _normalize_stored_period(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        return _FAN_PERIOD_SCHEMA(raw)
    except vol.Invalid:
        return None


def _normalize_stored_periods(raw_periods: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_periods, list):
        return []
    return [period for item in raw_periods if (period := _normalize_stored_period(item)) is not None]


class FanScheduleStore:
    """Own persisted schedule/mode state and command serialization for one standalone fan."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        self._store = fan_schedule_store(hass, address)
        self.lock = asyncio.Lock()
        self.periods: list[dict[str, Any]] = []
        self.mode: str = FAN_PRESET_MANUAL
        self.schedule_uncertain = False
        self.temp_pair: dict[str, int | None] = {"low": None, "high": None}
        self.has_temp_pair = False
        self.temp_pair_confirmed = False
        self.temp_pair_legacy = False

    async def async_load(self) -> None:
        """Load persisted periods and mode, ignoring malformed records."""
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self.periods = _normalize_stored_periods(stored.get("periods"))
            self.schedule_uncertain = stored.get("schedule_uncertain") is True
            mode = stored.get("mode")
            if mode in FAN_PRESET_MODES and (mode != FAN_PRESET_TIMED or self.periods):
                self.mode = mode
            self._load_temp_pair(stored.get("temp_pair"), confirmed=stored.get("temp_pair_confirmed"))
        elif isinstance(stored, list):
            self.periods = _normalize_stored_periods(stored)
            if self.periods:
                self.mode = FAN_PRESET_TIMED

    def _load_temp_pair(self, pair: Any, *, confirmed: Any) -> None:
        if not isinstance(pair, dict):
            return
        low, high = pair.get("low"), pair.get("high")
        if (low is None or type(low) is int and 0 <= low <= 99) and (
            high is None or type(high) is int and 1 <= high <= 100
        ):
            if low is not None and high is not None and low >= high:
                return
            self.temp_pair = {"low": low, "high": high}
            self.has_temp_pair = low is not None or high is not None
            # Older stores did not distinguish migrated pairs from successful writes.
            complete = low is not None and high is not None
            self.temp_pair_confirmed = complete and confirmed is True
            self.temp_pair_legacy = self.has_temp_pair and confirmed is not True

    @staticmethod
    def _legacy_thresholds(hass: HomeAssistant, address: str) -> dict[str, int]:
        registry = er.async_get(hass)
        restore = async_get_restore_state(hass)
        # Older HA releases index retained states directly by entity ID.
        stored_state = getattr(restore, "async_get_stored_state", None)
        lookup = stored_state if stored_state is not None else restore.last_states.get
        values: dict[str, int] = {}
        for key, lower, upper in (("low", 0, 99), ("high", 1, 100)):
            unique_id = chihiros_unique_id(address, f"fan_{key}_temp")
            entity_id = registry.async_get_entity_id("number", DOMAIN, unique_id)
            if entity_id is None:
                continue
            stored = lookup(entity_id)
            if stored is None or stored.extra_data is None:
                continue
            number = NumberExtraStoredData.from_dict(stored.extra_data.as_dict())
            value = number.native_value if number is not None else None
            if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
                values[key] = max(lower, min(upper, round(value)))
        return values

    async def async_migrate_temp_pair(self, hass: HomeAssistant, address: str) -> None:
        """Recover legacy number values for display only until explicitly confirmed."""
        if self.has_temp_pair or not (values := self._legacy_thresholds(hass, address)):
            return
        low, high = values.get("low"), values.get("high")
        if low is not None and high is not None and low >= high:
            return
        self.temp_pair = {"low": low, "high": high}
        self.has_temp_pair = True
        self.temp_pair_confirmed = False
        self.temp_pair_legacy = True
        await self.async_save()

    async def async_save(self) -> None:
        """Persist the current periods, operating mode, and last accepted thresholds."""
        record: dict[str, Any] = {
            "periods": self.periods,
            "mode": self.mode,
            "schedule_uncertain": self.schedule_uncertain,
        }
        if self.has_temp_pair:
            record["temp_pair"] = self.temp_pair
            if self.temp_pair_confirmed or self.temp_pair_legacy:
                record["temp_pair_confirmed"] = self.temp_pair_confirmed
        await self._store.async_save(record)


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
                temperature_c=int(raw.get("temperature_c", FAN_DEFAULT_SCHEDULE_TEMP_C)),
            )
        )
    return periods


async def _async_fan_write(data: FanChihirosData, operation: Callable[[], Awaitable[None]], label: str) -> None:
    """Serialize a fan command under the fan lock and translate write errors."""
    async with data.fan_store.lock:
        try:
            async with data.coordinator.async_device_command():
                await operation()
        except _FAN_WRITE_ERRORS as ex:
            raise HomeAssistantError(f"Could not {label}: {ex}") from ex


async def _async_replace_fan_schedule(
    data: FanChihirosData, periods: list[FanSchedulePeriod], saved: list[dict[str, Any]]
) -> None:
    """Journal a reset before submission and retain uncertainty after an ambiguous failure."""
    store = data.fan_store
    previous_uncertain = store.schedule_uncertain
    store.schedule_uncertain = True
    try:
        await store.async_save()
    except BaseException:
        store.schedule_uncertain = previous_uncertain
        raise

    submitted = False

    def mark_uncertain() -> None:
        nonlocal submitted
        submitted = True

    remove_callback = data.device.add_mode_uncertainty_callback(mark_uncertain)
    try:
        if periods:
            await data.device.set_schedule(periods)
        else:
            await data.device.clear_schedule()
    except BaseException:
        store.schedule_uncertain = previous_uncertain or submitted
        raise
    else:
        store.periods = saved
        store.mode = FAN_PRESET_TIMED if saved else FAN_PRESET_MANUAL
        store.schedule_uncertain = False
    finally:
        remove_callback()
        try:
            await store.async_save()
        except BaseException:
            store.schedule_uncertain = True
            raise
        finally:
            data.coordinator.async_update_listeners()


class _StandaloneFanBase(ChihirosCoordinatorEntity):
    def __init__(self, data: FanChihirosData, suffix: str, translation_key: str) -> None:
        super().__init__(data, suffix)
        self._fan_data = data
        self._attr_translation_key = translation_key


@dataclass
class _StandaloneFanExtraData(ExtraStoredData):
    """Persist standalone fan speed across offline restarts."""

    percentage: int

    def as_dict(self) -> dict[str, Any]:
        """Serialize speed."""
        return {"percentage": self.percentage}


class ChihirosStandaloneFanEntity(_StandaloneFanBase, FanEntity, RestoreEntity):
    """Manual, auto-temperature, and timed schedule control for a standalone cooling fan."""

    _attr_supported_features = (
        FanEntityFeature.SET_SPEED | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF | FanEntityFeature.PRESET_MODE
    )
    _attr_preset_modes = FAN_PRESET_MODES

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan", "fan")
        self._percentage = 0

    @property
    def is_on(self) -> bool | None:
        if self._fan_data.fan_store.schedule_uncertain:
            return None
        if self._fan_data.fan_store.mode in (FAN_PRESET_AUTO, FAN_PRESET_TIMED):
            return True
        return self._percentage > 0

    @property
    def percentage(self) -> int:
        return self._percentage

    @property
    def preset_mode(self) -> str | None:
        store = self._fan_data.fan_store
        return None if store.schedule_uncertain else store.mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        store = self._fan_data.fan_store
        return {
            "saved_fan_schedule": list(store.periods),
            "fan_thresholds": dict(store.temp_pair),
            "fan_thresholds_confirmed": store.temp_pair_confirmed,
            "fan_schedule_uncertain": store.schedule_uncertain,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._restore_last_state()

    @property
    def extra_restore_state_data(self) -> _StandaloneFanExtraData:
        """Persist manual speed even when the fan is unavailable."""
        return _StandaloneFanExtraData(self._percentage)

    async def _restore_last_state(self) -> None:
        if (extra := await self.async_get_last_extra_data()) is not None:
            percentage = extra.as_dict().get("percentage")
            if isinstance(percentage, int | float) and not isinstance(percentage, bool):
                self._percentage = max(0, min(100, int(percentage)))
                return
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        percentage = last_state.attributes.get("percentage")
        if isinstance(percentage, int | float) and not isinstance(percentage, bool):
            self._percentage = max(0, min(100, int(percentage)))

    async def _apply_preset_command(self, preset_mode: str) -> None:
        if preset_mode == FAN_PRESET_TIMED:
            store = self._fan_data.fan_store
            if store.schedule_uncertain:
                raise ServiceValidationError("Replace the fan schedule using chihiros.set_fan_schedule first")
            if not store.periods:
                raise HomeAssistantError("Save a timed schedule before selecting Timed mode")
            await _async_replace_fan_schedule(self._fan_data, _schedule_periods(store.periods), store.periods)
            return
        if preset_mode == FAN_PRESET_AUTO:
            await self._apply_auto_thresholds()
            return
        await self._fan_data.device.set_speed(self._percentage)

    async def _apply_auto_thresholds(self) -> None:
        store = self._fan_data.fan_store
        pair = store.temp_pair
        low, high = pair["low"], pair["high"]
        if not store.temp_pair_confirmed or low is None or high is None:
            raise ServiceValidationError(
                "Set both fan thresholds using chihiros.set_fan_thresholds before selecting Auto"
            )
        await self._fan_data.device.set_temperature_range(low, high)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in FAN_PRESET_MODES:
            raise HomeAssistantError(f"Unsupported fan mode: {preset_mode}")

        async def apply() -> None:
            await self._apply_preset_command(preset_mode)
            if preset_mode == FAN_PRESET_TIMED:
                return
            store = self._fan_data.fan_store
            store.mode = preset_mode
            store.schedule_uncertain = False
            await store.async_save()

        await _async_fan_write(self._fan_data, apply, f"set fan mode to {preset_mode}")
        if preset_mode != FAN_PRESET_TIMED:
            self._fan_data.coordinator.async_update_listeners()

    async def async_set_percentage(self, percentage: int) -> None:
        clamped = max(0, min(100, int(percentage)))

        async def apply() -> None:
            await self._fan_data.device.set_speed(clamped)
            self._percentage = clamped
            store = self._fan_data.fan_store
            store.mode = FAN_PRESET_MANUAL
            store.schedule_uncertain = False
            await store.async_save()

        await _async_fan_write(self._fan_data, apply, "set fan speed")
        self._fan_data.coordinator.async_update_listeners()

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs: Any) -> None:
        if preset_mode in (FAN_PRESET_AUTO, FAN_PRESET_TIMED):
            await self.async_set_preset_mode(preset_mode)
            return
        if preset_mode == FAN_PRESET_MANUAL and percentage is None:
            await self.async_set_percentage(self._percentage or 50)
            return
        if preset_mode is not None and preset_mode not in FAN_PRESET_MODES:
            raise HomeAssistantError(f"Unsupported fan mode: {preset_mode}")
        target = self._percentage or 50 if percentage is None else percentage
        await self.async_set_percentage(target)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_percentage(0)


class _StandaloneFanTempNumber(_StandaloneFanBase, NumberEntity):
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, data: FanChihirosData, suffix: str, translation_key: str, initial: int | None) -> None:
        super().__init__(data, suffix, translation_key)
        self._value = float(initial) if initial is not None else None

    @property
    def native_value(self) -> float | None:
        return self._value


class _StandaloneFanRestoredTempNumber(_StandaloneFanTempNumber, RestoreNumber):
    _attr_assumed_state = True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            value = float(last.native_value)
            if math.isfinite(value) and self._attr_native_min_value <= value <= self._attr_native_max_value:
                self._value = value


async def _async_store_temp_pair(data: FanChihirosData, low: int, high: int) -> None:
    await data.device.set_temperature_range(low, high)
    store = data.fan_store
    store.temp_pair.update(low=low, high=high)
    store.has_temp_pair = True
    store.temp_pair_confirmed = True
    store.temp_pair_legacy = False
    store.mode = FAN_PRESET_AUTO
    store.schedule_uncertain = False
    await store.async_save()


async def _async_apply_temp_pair(data: FanChihirosData, threshold: str, value: int) -> None:
    async def apply() -> None:
        store = data.fan_store
        if not store.temp_pair_confirmed:
            raise ServiceValidationError("Set both fan thresholds using chihiros.set_fan_thresholds")
        pair = store.temp_pair
        low = value if threshold == "low" else pair["low"]
        high = value if threshold == "high" else pair["high"]
        if low is None or high is None:
            raise ServiceValidationError("Set both fan thresholds using chihiros.set_fan_thresholds")
        if not 0 <= low < high <= 100:
            raise ServiceValidationError("Fan stop temperature must be lower than start temperature")
        await _async_store_temp_pair(data, low, high)

    await _async_fan_write(data, apply, "set fan temperature range")
    data.coordinator.async_update_listeners()


class ChihirosStandaloneFanLowTempNumber(_StandaloneFanTempNumber):
    """Auto-mode low threshold (°C)."""

    _attr_native_min_value = 0
    _attr_native_max_value = 99

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_low_temp", "fan_stop_temperature", data.fan_store.temp_pair["low"])

    @property
    def native_value(self) -> float | None:
        value = self._fan_data.fan_store.temp_pair["low"]
        return float(value) if value is not None else None

    async def async_set_native_value(self, value: float) -> None:
        await _async_apply_temp_pair(self._fan_data, "low", round(value))


class ChihirosStandaloneFanHighTempNumber(_StandaloneFanTempNumber):
    """Auto-mode high threshold (°C)."""

    _attr_native_min_value = 1
    _attr_native_max_value = 100

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_high_temp", "fan_start_temperature", data.fan_store.temp_pair["high"])

    @property
    def native_value(self) -> float | None:
        value = self._fan_data.fan_store.temp_pair["high"]
        return float(value) if value is not None else None

    async def async_set_native_value(self, value: float) -> None:
        await _async_apply_temp_pair(self._fan_data, "high", round(value))


class ChihirosStandaloneFanAlertTempNumber(_StandaloneFanRestoredTempNumber):
    """Over-temperature alert threshold (°C)."""

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_alert_temp", "fan_alert_temperature", None)

    async def async_set_native_value(self, value: float) -> None:
        temp = max(0, min(100, round(value)))

        async def apply() -> None:
            await self._fan_data.device.set_alert_temperature(temp)
            self._value = float(temp)

        await _async_fan_write(self._fan_data, apply, "set fan alert temperature")
        self.async_write_ha_state()


class ChihirosStandaloneFanCalibrateNumber(_StandaloneFanRestoredTempNumber):
    """Reference probe calibration temperature (°C)."""

    _attr_native_step = 0.1

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_calibrate_temp", "fan_calibration_temperature", None)

    async def async_set_native_value(self, value: float) -> None:
        temp = max(0.0, min(100.0, round(float(value), 1)))

        async def apply() -> None:
            await self._fan_data.device.calibrate_temperature(temp)
            self._value = temp

        await _async_fan_write(self._fan_data, apply, "calibrate fan temperature")
        self.async_write_ha_state()


class ChihirosStandaloneFanEcoSwitch(_StandaloneFanBase, SwitchEntity, RestoreEntity):
    """Eco mode switch for standalone cooling fans."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_assumed_state = True

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_eco_mode", "fan_eco_mode")
        self._is_on: bool | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ("on", "off"):
            self._is_on = last_state.state == "on"

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        async def apply() -> None:
            await self._fan_data.device.set_eco_mode(True)
            self._is_on = True

        await _async_fan_write(self._fan_data, apply, "enable fan eco mode")
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        async def apply() -> None:
            await self._fan_data.device.set_eco_mode(False)
            self._is_on = False

        await _async_fan_write(self._fan_data, apply, "disable fan eco mode")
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


def _fan_for_call(hass: HomeAssistant, call: ServiceCall) -> FanChihirosData:
    data = resolve_service_device(hass, call.data)
    if not isinstance(data, FanChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a standalone cooling fan")
    return data


async def _async_set_fan_thresholds(hass: HomeAssistant, call: ServiceCall) -> None:
    data = _fan_for_call(hass, call)
    await async_require_device_control(call, data, [("fan", "fan")])
    low, high = int(call.data["stop_c"]), int(call.data["start_c"])

    async def apply() -> None:
        await _async_store_temp_pair(data, low, high)

    await _async_fan_write(data, apply, "set fan temperature range")
    data.coordinator.async_update_listeners()


async def _async_set_fan_schedule(hass: HomeAssistant, call: ServiceCall) -> None:
    """Replace or clear a standalone cooling fan's timed schedule."""
    data = _fan_for_call(hass, call)
    await async_require_device_control(call, data, [("fan", "fan")])
    saved = call.data["periods"]
    periods = _schedule_periods(saved)
    expected = call.data.get("expected")

    async def apply() -> None:
        if expected is not None and expected != data.fan_store.periods:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="fan_schedule_stale")
        await _async_replace_fan_schedule(data, periods, saved)

    await _async_fan_write(data, apply, "update fan schedule")


def async_register_fan_service(hass: HomeAssistant) -> None:
    """Register standalone fan services."""
    for service, handler, schema in (
        (SERVICE_SET_FAN_SCHEDULE, _async_set_fan_schedule, FAN_SCHEDULE_SCHEMA),
        (SERVICE_SET_FAN_THRESHOLDS, _async_set_fan_thresholds, _FAN_THRESHOLDS_SCHEMA),
    ):
        if not hass.services.has_service(DOMAIN, service):
            hass.services.async_register(DOMAIN, service, functools.partial(handler, hass), schema=schema)


def async_remove_fan_service(hass: HomeAssistant) -> None:
    """Remove standalone fan services."""
    for service in (SERVICE_SET_FAN_SCHEDULE, SERVICE_SET_FAN_THRESHOLDS):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
