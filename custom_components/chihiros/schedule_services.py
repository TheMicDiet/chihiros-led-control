"""Home Assistant schedule services."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any, cast

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

from .co2_linking import async_propagate_light_to_linked_co2
from .const import DOMAIN
from .coordinator import MODE_AUTO
from .models import ChihirosData, LedChihirosData
from .service_utils import DEVICE_SELECTOR_SCHEMA, resolve_service_device
from .vendor.chihiros_led_control.devices.led import LedSchedule
from .vendor.chihiros_led_control.models import LedControllerMode, LedSpec
from .vendor.chihiros_led_control.protocol.led import AUTO_POINT_MAX_MINUTES
from .vendor.chihiros_led_control.schedule_validation import (
    find_duplicate_schedule_weekdays,
    normalize_schedule_weekdays,
)
from .vendor.chihiros_led_control.weekday_encoding import WeekdaySelect

_LOGGER = logging.getLogger(__name__)

SERVICE_ADD_SCHEDULE = "add_schedule"
SERVICE_REMOVE_SCHEDULE = "remove_schedule"
SERVICE_RESET_SCHEDULE = "reset_schedule"
SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_SET_AUTO_CURVE = "set_auto_curve"
SERVICE_UPDATE_LIGHT_DRAFT = "update_light_draft"
SERVICE_UPDATE_LIGHT_CURVE_DRAFT = "update_light_curve_draft"

ATTR_BRIGHTNESS = "brightness"
ATTR_CURVE = "curve"
ATTR_END = "end"
ATTR_LEVELS = "levels"
ATTR_PERIODS = "periods"
ATTR_RAMP_UP_MINUTES = "ramp_up_minutes"
ATTR_START = "start"
ATTR_WEEKDAYS = "weekdays"

WEEKDAY_VALUES = [weekday.value for weekday in WeekdaySelect]
BRIGHTNESS_VALUE_SCHEMA = vol.All(vol.Coerce(int), vol.Range(min=0, max=100))
LEVELS_SCHEMA = {str: BRIGHTNESS_VALUE_SCHEMA}
SCHEDULE_PERIOD_SCHEMA = {
    vol.Required(ATTR_START): str,
    vol.Required(ATTR_END): str,
    vol.Optional(ATTR_BRIGHTNESS, default=100): vol.Any(BRIGHTNESS_VALUE_SCHEMA, LEVELS_SCHEMA),
    vol.Optional(ATTR_LEVELS): LEVELS_SCHEMA,
    vol.Optional(ATTR_RAMP_UP_MINUTES, default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
    vol.Optional(ATTR_WEEKDAYS): vol.All(list, [vol.In(WEEKDAY_VALUES)]),
}
ADD_SCHEDULE_SCHEMA = vol.Schema({**DEVICE_SELECTOR_SCHEMA, **SCHEDULE_PERIOD_SCHEMA})
REMOVE_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_START): str,
        vol.Required(ATTR_END): str,
        vol.Optional(ATTR_RAMP_UP_MINUTES, default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional(ATTR_WEEKDAYS): vol.All(list, [vol.In(WEEKDAY_VALUES)]),
    }
)
RESET_SCHEDULE_SCHEMA = vol.Schema(DEVICE_SELECTOR_SCHEMA)
SET_SCHEDULE_SCHEMA = vol.Schema(
    {**DEVICE_SELECTOR_SCHEMA, vol.Required(ATTR_PERIODS): vol.All(list, [vol.Schema(SCHEDULE_PERIOD_SCHEMA)])}
)
UPDATE_LIGHT_DRAFT_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_PERIODS): vol.All(list, vol.Length(min=1, max=7), [vol.Schema(SCHEDULE_PERIOD_SCHEMA)]),
    }
)
# Auto-curve points are per-channel [minutes, level] pairs; minutes are since midnight.
AUTO_CURVE_MAX_POINTS_PER_CHANNEL = 1440
AUTO_CURVE_POINT_SCHEMA = vol.All([vol.Coerce(int)], vol.Length(min=2, max=2))
AUTO_CURVE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_CURVE): {
            vol.Coerce(int): vol.All(
                list, vol.Length(min=1, max=AUTO_CURVE_MAX_POINTS_PER_CHANNEL), [AUTO_CURVE_POINT_SCHEMA]
            )
        },
    }
)


def _finalize_explicit_schedule(
    data: LedChihirosData,
    *,
    previous: str,
    revision: int,
    completed: bool,
    replacement: bool,
    baseline: list[dict[str, Any]] | None,
    saved_kind: str,
) -> bool:
    store = data.light_schedule
    store.saved_kind = previous
    if data.device.schedule_revision == revision:
        return False
    store.saved_kind = saved_kind if completed else "partial"
    store.managed_periods = baseline if completed else None
    store.auto_controller = data.device.controller_mode if completed else None
    store.acclimation.cancel()
    if replacement:
        store.temporary.cancel()
        store.manual_levels.clear()
        if completed:
            data.coordinator.async_record_mode(MODE_AUTO)
    return completed


@asynccontextmanager
async def _explicit_schedule(
    data: LedChihirosData,
    *,
    replacement: bool = False,
    baseline: list[dict[str, Any]] | None = None,
    saved_kind: str = "partial",
) -> AsyncIterator[None]:
    """Never let an older plan overwrite a newer or partially written schedule."""
    store = data.light_schedule
    async with data.coordinator.async_device_command():
        if not replacement and store.temporary.active:
            raise HomeAssistantError("End Temporary light before editing individual scenes or resetting the schedule")
        revision = data.device.schedule_revision
        previous = store.saved_kind
        completed = False
        # The reset must not be sent unless uncertainty is durable.
        store.saved_kind = "writing"
        store.async_changed()
        try:
            await store.async_flush()
        except BaseException:
            store.saved_kind = previous
            store.async_changed()
            raise
        try:
            yield
            completed = True
        finally:
            propagate = _finalize_explicit_schedule(
                data,
                previous=previous,
                revision=revision,
                completed=completed,
                replacement=replacement,
                baseline=baseline,
                saved_kind=saved_kind,
            )
            store.async_changed()
            data.coordinator.async_update_listeners()
            await store.async_flush()
            if propagate:
                data.coordinator.hass.async_create_task(
                    async_propagate_light_to_linked_co2(data.coordinator.hass, data)
                )


async def _async_add_schedule_service(call: ServiceCall) -> None:
    """Add one schedule period to the selected light."""
    data = _resolve_light(call)
    period = dict(call.data)
    if period.get(ATTR_WEEKDAYS) == []:
        period[ATTR_WEEKDAYS] = None
    validate_schedule_period(data, period)
    async with _explicit_schedule(data):
        await data.device.add_setting(
            parse_schedule_time(period[ATTR_START]),
            parse_schedule_time(period[ATTR_END]),
            max_brightness=model_brightness_from_service_data(data, period),
            ramp_up_in_minutes=period[ATTR_RAMP_UP_MINUTES],
            weekdays=parse_weekdays(period.get(ATTR_WEEKDAYS)),
        )
        _record_write(data, SERVICE_ADD_SCHEDULE, period=_period_details(period))
    await async_refresh_status(data)


async def _async_remove_schedule_service(call: ServiceCall) -> None:
    """Remove one schedule period from the selected light."""
    data = _resolve_light(call)
    period = dict(call.data)
    if period.get(ATTR_WEEKDAYS) == []:
        period[ATTR_WEEKDAYS] = None
    start = parse_schedule_time(period[ATTR_START])
    end = parse_schedule_time(period[ATTR_END])
    validate_time_range(start, end)
    async with _explicit_schedule(data):
        await data.device.remove_setting(
            start,
            end,
            ramp_up_in_minutes=period[ATTR_RAMP_UP_MINUTES],
            weekdays=parse_weekdays(period.get(ATTR_WEEKDAYS)),
        )
        _record_write(data, SERVICE_REMOVE_SCHEDULE, period=_period_details(period, include_brightness=False))
    await async_refresh_status(data)


async def _async_reset_schedule_service(call: ServiceCall) -> None:
    """Remove all schedule periods from the selected light."""
    data = _resolve_light(call)
    async with _explicit_schedule(data, saved_kind="cleared"):
        await data.device.reset_settings()
        _record_write(data, SERVICE_RESET_SCHEDULE)
    await async_refresh_status(data)


async def _async_set_schedule_service(call: ServiceCall) -> None:
    """Replace the full schedule of the selected light."""
    await async_apply_schedule(_resolve_light(call), call.data[ATTR_PERIODS])


async def _async_update_light_draft_service(call: ServiceCall) -> None:
    """Replace the local editor draft without sending any device command."""
    data = _resolve_light(call)
    periods = [_period_details(period) for period in call.data[ATTR_PERIODS]]
    if not data.device.supports_weekdays:
        if len(periods) != 1 or len(_validated_weekdays(periods[0][ATTR_WEEKDAYS])) != 7:
            raise HomeAssistantError(f"{data.device.name} requires one daily period")
    for period in periods:
        validate_schedule_brightness(data, period)
    primary = _primary_channel(data.device.colors)
    data.light_schedule.set_draft_periods(periods, primary)
    await data.light_schedule.async_flush()


async def async_apply_schedule(data: LedChihirosData, periods: list[dict[str, Any]]) -> None:
    """Validate and replace the schedule from an action or an explicit editor save."""
    validate_schedule_periods(data, periods)
    accepted = [_period_details(period) for period in periods]
    async with _explicit_schedule(data, replacement=True, baseline=accepted, saved_kind="scene"):
        await _async_replace_schedule(data, periods)
        data.light_schedule.scene_baseline = accepted
        _record_write(data, SERVICE_SET_SCHEDULE, periods=accepted)
    await async_refresh_status(data)


async def async_write_managed_schedule(data: LedChihirosData, periods: list[dict[str, Any]]) -> None:
    """Apply one acclimatization step while holding the caller's command lock."""
    validate_schedule_periods(data, periods)
    store = data.light_schedule
    previous = store.saved_kind
    revision = data.device.schedule_revision
    store.saved_kind = "writing"
    store.async_changed()
    try:
        await store.async_flush()
    except BaseException:
        store.saved_kind = previous
        store.async_changed()
        raise
    completed = False
    try:
        await _async_replace_schedule(data, periods)
        store.auto_controller = LedControllerMode.SCENE
        data.coordinator.async_record_mode(MODE_AUTO)
        _record_write(data, SERVICE_SET_SCHEDULE, periods=periods)
        completed = True
    finally:
        store.saved_kind = (
            previous if data.device.schedule_revision == revision else ("scene" if completed else "partial")
        )
        store.async_changed()
        await store.async_flush()


async def _async_write_auto_curve(data: ChihirosData, points: list[tuple[int, int, int]]) -> None:
    """Write auto curve points; the driver clears failed partial replacements."""
    try:
        await data.device.set_auto_curve(points)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    except Exception as ex:
        raise HomeAssistantError(
            f"Failed to write auto curve for {data.device.name}; "
            "if the reset was sent, the previous curve may be lost. Check the device schedule."
        ) from ex


async def _async_set_auto_curve_service(call: ServiceCall) -> None:
    """Replace the device's auto curve with 0x5A/0x06 points (app format)."""
    await async_apply_auto_curve(_resolve_light(call), call.data[ATTR_CURVE])


async def _async_update_light_curve_draft_service(call: ServiceCall) -> None:
    """Stage custom points in Home Assistant without sending BLE commands."""
    data = _resolve_light(call)
    curve = call.data[ATTR_CURVE]
    if curve:
        validate_auto_curve(data, curve)
    data.light_schedule.draft_curve = {str(channel): points for channel, points in curve.items()}
    data.light_schedule.async_changed()
    await data.light_schedule.async_flush()


async def async_apply_auto_curve(data: LedChihirosData, curve: dict[int, list[list[int]]]) -> None:
    """Validate and replace the whole curve from an action or a native editor save."""
    validate_auto_curve(data, curve)
    points = [
        (channel, minutes, cast(LedSpec, data.device.model.spec).percent_to_level(channel, level))
        for channel, channel_points in curve.items()
        for minutes, level in channel_points
    ]
    async with _explicit_schedule(data, replacement=True, saved_kind="curve"):
        await _async_write_auto_curve(data, points)
        accepted = {str(channel): channel_points for channel, channel_points in curve.items()}
        if data.light_schedule.draft_curve is None:
            data.light_schedule.draft_curve = accepted
        data.light_schedule.curve_baseline = accepted
        _record_write(data, SERVICE_SET_AUTO_CURVE, curve=accepted)
    await async_refresh_status(data)


_SCHEDULE_SERVICE_REGISTRATIONS = (
    (SERVICE_ADD_SCHEDULE, _async_add_schedule_service, ADD_SCHEDULE_SCHEMA),
    (SERVICE_REMOVE_SCHEDULE, _async_remove_schedule_service, REMOVE_SCHEDULE_SCHEMA),
    (SERVICE_RESET_SCHEDULE, _async_reset_schedule_service, RESET_SCHEDULE_SCHEMA),
    (SERVICE_SET_SCHEDULE, _async_set_schedule_service, SET_SCHEDULE_SCHEMA),
    (SERVICE_SET_AUTO_CURVE, _async_set_auto_curve_service, AUTO_CURVE_SCHEMA),
    (SERVICE_UPDATE_LIGHT_DRAFT, _async_update_light_draft_service, UPDATE_LIGHT_DRAFT_SCHEMA),
    (SERVICE_UPDATE_LIGHT_CURVE_DRAFT, _async_update_light_curve_draft_service, AUTO_CURVE_SCHEMA),
)


def async_register_schedule_services(hass: HomeAssistant) -> None:
    """Register schedule services for configured light devices."""
    for service, handler, schema in _SCHEDULE_SERVICE_REGISTRATIONS:
        if not hass.services.has_service(DOMAIN, service):
            hass.services.async_register(DOMAIN, service, handler, schema=schema)


def async_remove_schedule_services(hass: HomeAssistant) -> None:
    """Remove all registered schedule services."""
    for service, _, _ in _SCHEDULE_SERVICE_REGISTRATIONS:
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)


def _resolve_light(call: ServiceCall) -> LedChihirosData:
    data = resolve_service_device(call.hass, call.data)
    if not isinstance(data, LedChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a light")
    return data


def _record_write(data: LedChihirosData, operation: str, **details: Any) -> None:
    data.light_schedule.async_record_write(operation, **details)


def _period_details(period: dict[str, Any], *, include_brightness: bool = True) -> dict[str, Any]:
    weekdays = period.get(ATTR_WEEKDAYS)
    details = {
        ATTR_START: parse_schedule_time(period[ATTR_START]).strftime("%H:%M"),
        ATTR_END: parse_schedule_time(period[ATTR_END]).strftime("%H:%M"),
        ATTR_RAMP_UP_MINUTES: period[ATTR_RAMP_UP_MINUTES],
        ATTR_WEEKDAYS: [WeekdaySelect.everyday.value] if weekdays is None else weekdays,
    }
    if include_brightness:
        details[ATTR_BRIGHTNESS] = brightness_from_service_data(period)
    return details


def validate_schedule_periods(chihiros_data: ChihirosData, periods: list[dict[str, Any]]) -> None:
    """Validate a full replacement schedule before writing anything."""
    if not periods:
        raise HomeAssistantError("Schedule must contain at least one period")
    validated = [validate_schedule_period(chihiros_data, period) for period in periods]
    if duplicate := find_duplicate_schedule_weekdays([period["weekdays"] for period in validated]):
        weekdays = ", ".join(weekday.value for weekday in duplicate.weekdays)
        raise HomeAssistantError(
            f"{chihiros_data.device.name} stores only one schedule period per weekday; "
            f"periods {duplicate.first_index + 1} and {duplicate.second_index + 1} both target {weekdays}"
        )


def validate_schedule_period(chihiros_data: ChihirosData, data: dict[str, Any]) -> dict[str, Any]:
    """Validate one schedule period against the selected device."""
    start = parse_schedule_time(data[ATTR_START])
    end = parse_schedule_time(data[ATTR_END])
    validate_time_range(start, end, data[ATTR_RAMP_UP_MINUTES])
    validate_schedule_brightness(chihiros_data, data)
    weekdays = _validated_weekdays(data.get(ATTR_WEEKDAYS))
    device = chihiros_data.device
    if not device.supports_weekdays and len(weekdays) != 7:
        raise HomeAssistantError(f"{device.name} does not support weekday selection")
    return {"weekdays": weekdays}


def _validated_weekdays(values: list[str] | None) -> frozenset[WeekdaySelect]:
    selected = parse_weekdays(values)
    if selected == []:
        raise HomeAssistantError("A schedule period must select at least one weekday")
    if selected and (
        len(selected) != len(set(selected)) or (WeekdaySelect.everyday in selected and len(selected) != 1)
    ):
        raise HomeAssistantError("A weekday may only be selected once")
    return normalize_schedule_weekdays(selected)


def validate_time_range(start: datetime, end: datetime, ramp_minutes: int = 0) -> None:
    """Check that both transitions fit the window the lamp actually receives."""
    if start == end:
        raise HomeAssistantError("Set different start and end times before replacing the light schedule")
    effective_end = end.replace(hour=23, minute=59) if end.hour == 0 and end.minute == 0 else end
    if start >= effective_end:
        raise HomeAssistantError("Schedule start time must be before end time")
    if 2 * ramp_minutes > (effective_end - start).total_seconds() // 60:
        raise HomeAssistantError("The ramp up and ramp down must fit within the schedule period")


def _validate_schedule_percentages(brightness: int | dict[str, int]) -> None:
    """Keep percentage service inputs separate from raw model-unit limits."""
    percentages = [brightness] if isinstance(brightness, int) else brightness.values()
    if any(not 0 <= level <= 100 for level in percentages):
        raise HomeAssistantError("Schedule brightness percentages must be between 0 and 100")


def validate_schedule_brightness(chihiros_data: ChihirosData, data: dict[str, Any]) -> None:
    """Validate schedule channel levels against the device model."""
    supported = set(chihiros_data.device.colors)
    brightness = brightness_from_service_data(data)
    _validate_schedule_percentages(brightness)
    if isinstance(brightness, int):
        if not supported:
            raise HomeAssistantError(f"{chihiros_data.device.name} does not expose any controllable channels")
        return
    if not brightness:
        raise HomeAssistantError("Schedule levels must contain at least one channel")
    if unsupported := set(brightness) - supported:
        raise HomeAssistantError(
            f"Channel {', '.join(sorted(unsupported))} is not supported by {chihiros_data.device.name}. "
            f"Supported channels: {', '.join(sorted(supported))}"
        )


async def _async_replace_schedule(chihiros_data: LedChihirosData, periods: list[dict[str, Any]]) -> None:
    """Replace a schedule and clear any partial replacement after failure."""
    settings = [
        LedSchedule(
            sunrise=parse_schedule_time(period[ATTR_START]),
            sunset=parse_schedule_time(period[ATTR_END]),
            max_brightness=model_brightness_from_service_data(chihiros_data, period),
            ramp_up_in_minutes=period[ATTR_RAMP_UP_MINUTES],
            weekdays=parse_weekdays(period.get(ATTR_WEEKDAYS)),
        )
        for period in periods
    ]
    try:
        await chihiros_data.device.replace_settings(settings)
    except ValueError as ex:
        # Validation failed before any device mutation; never clear an unknown schedule.
        raise HomeAssistantError(str(ex)) from ex
    except Exception as ex:
        raise HomeAssistantError(
            f"Failed to replace the schedule for {chihiros_data.device.name}; "
            "if the reset was sent, the previous schedule may be lost. Check the device schedule."
        ) from ex


def _validate_curve_channels(chihiros_data: ChihirosData, curve: dict[int, list[list[int]]]) -> None:
    """Validate that every curve channel is controllable."""
    channels = chihiros_data.device.colors
    if not channels:
        raise HomeAssistantError(f"{chihiros_data.device.name} does not expose any controllable channels")
    if unsupported := sorted(set(curve) - set(channels.values())):
        raise HomeAssistantError(
            f"Channel {', '.join(str(channel) for channel in unsupported)} is not supported by "
            f"{chihiros_data.device.name}; supported channel ids: "
            f"{', '.join(str(i) for i in sorted(channels.values()))}"
        )


def _validate_curve_point_count(chihiros_data: ChihirosData, channel: int, points: list[list[int]]) -> None:
    """Reject empty or oversized per-channel auto-curve point lists."""
    if not points:
        raise HomeAssistantError(
            f"Auto curve channel {channel} for {chihiros_data.device.name} must contain at least one point"
        )
    if len(points) > AUTO_CURVE_MAX_POINTS_PER_CHANNEL:
        raise HomeAssistantError(
            f"Auto curve channel {channel} for {chihiros_data.device.name} supports at most "
            f"{AUTO_CURVE_MAX_POINTS_PER_CHANNEL} points"
        )


def _validate_curve_channel_points(chihiros_data: ChihirosData, channel: int, points: list[list[int]]) -> None:
    """Validate minutes and percentage levels (not raw model units)."""
    _validate_curve_point_count(chihiros_data, channel, points)
    for minutes, level in points:
        if not 0 <= minutes <= AUTO_POINT_MAX_MINUTES:
            raise HomeAssistantError(
                f"Auto curve point minutes must be between 0 and {AUTO_POINT_MAX_MINUTES} for "
                f"{chihiros_data.device.name}"
            )
        if not 0 <= level <= 100:
            raise HomeAssistantError(
                f"Auto curve point level must be between 0 and 100 for {chihiros_data.device.name}"
            )


def validate_auto_curve(chihiros_data: ChihirosData, curve: dict[int, list[list[int]]]) -> None:
    """Validate percentage auto-curve points before any destructive writes."""
    if not curve:
        raise HomeAssistantError("Auto curve must contain at least one channel with at least one point")
    _validate_curve_channels(chihiros_data, curve)
    for channel, points in curve.items():
        _validate_curve_channel_points(chihiros_data, channel, points)


def parse_schedule_time(value: str) -> datetime:
    """Parse a minute-aligned time using a stable date."""
    try:
        parsed_time = datetime.strptime(value, "%H:%M:%S" if value.count(":") == 2 else "%H:%M").time()
        if parsed_time.second:
            raise ValueError("Seconds must be zero")
    except ValueError as ex:
        raise HomeAssistantError(f"Invalid schedule time {value!r}; expected HH:MM or HH:MM:00") from ex
    return datetime.combine(date(2000, 1, 1), parsed_time)


def brightness_from_service_data(data: dict[str, Any]) -> int | dict[str, int]:
    """Return existing service brightness/levels as percentages, not raw model units."""
    if ATTR_LEVELS in data:
        return dict(data[ATTR_LEVELS])
    brightness = data[ATTR_BRIGHTNESS]
    return dict(brightness) if isinstance(brightness, dict) else brightness


def _primary_channel(channels: dict[str, int]) -> str:
    return "white" if "white" in channels else min(channels, key=channels.__getitem__)


def model_brightness_from_service_data(chihiros_data: ChihirosData, data: dict[str, Any]) -> int | dict[str, int]:
    """Convert service percentages channel-wise to the public driver's raw units."""
    brightness = brightness_from_service_data(data)
    channels = chihiros_data.device.colors
    spec = cast(LedSpec, chihiros_data.device.model.spec)
    if isinstance(brightness, int):
        primary = _primary_channel(channels)
        return spec.percent_to_level(channels[primary], brightness)
    return {color: spec.percent_to_level(channels[color], level) for color, level in brightness.items()}


def parse_weekdays(value: list[str] | None) -> list[WeekdaySelect] | None:
    """Parse service weekday strings."""
    return None if value is None else [WeekdaySelect(weekday) for weekday in value]


async def async_refresh_status(chihiros_data: ChihirosData) -> None:
    """Refresh schedule sensors after a schedule write."""
    try:
        await chihiros_data.coordinator.async_request_status()
    except Exception:
        _LOGGER.debug("Failed to refresh Chihiros status after schedule write", exc_info=True)
