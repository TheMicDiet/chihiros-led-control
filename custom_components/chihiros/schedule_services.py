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
from .lib.chihiros_led_control.devices.led import LedSchedule
from .lib.chihiros_led_control.models import LedControllerMode, LedSpec
from .lib.chihiros_led_control.protocol.led import AUTO_POINT_MAX_MINUTES
from .lib.chihiros_led_control.schedule_validation import (
    find_duplicate_schedule_weekdays,
    normalize_schedule_weekdays,
)
from .lib.chihiros_led_control.weekday_encoding import WeekdaySelect
from .models import ChihirosData, LedChihirosData, ha_led_level
from .service_utils import DEVICE_SELECTOR_SCHEMA, async_require_light_control, resolve_service_device

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_SET_AUTO_CURVE = "set_auto_curve"
SERVICE_RESET_AUTO_CURVE = "reset_auto_curve"

ATTR_BRIGHTNESS = "brightness"
ATTR_CURVE = "curve"
ATTR_END = "end"
ATTR_LEVELS = "levels"
ATTR_PERIODS = "periods"
ATTR_RAMP_UP_MINUTES = "ramp_up_minutes"
ATTR_START = "start"
ATTR_WEEKDAYS = "weekdays"

WEEKDAY_VALUES = [weekday.value for weekday in WeekdaySelect]
BRIGHTNESS_VALUE_SCHEMA = vol.All(vol.Coerce(int), vol.Range(min=0, max=254))
LEVELS_SCHEMA = {str: BRIGHTNESS_VALUE_SCHEMA}
SCHEDULE_PERIOD_SCHEMA = {
    vol.Required(ATTR_START): str,
    vol.Required(ATTR_END): str,
    vol.Optional(ATTR_BRIGHTNESS, default=100): vol.Any(BRIGHTNESS_VALUE_SCHEMA, LEVELS_SCHEMA),
    vol.Optional(ATTR_LEVELS): LEVELS_SCHEMA,
    vol.Optional(ATTR_RAMP_UP_MINUTES, default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
    vol.Optional(ATTR_WEEKDAYS): vol.All(list, [vol.In(WEEKDAY_VALUES)]),
}
SET_SCHEDULE_SCHEMA = vol.Schema(
    {**DEVICE_SELECTOR_SCHEMA, vol.Required(ATTR_PERIODS): vol.All(list, [vol.Schema(SCHEDULE_PERIOD_SCHEMA)])}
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
            raise HomeAssistantError("End Temporary light before clearing the schedule")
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


async def _async_set_schedule_service(call: ServiceCall) -> None:
    """Replace or clear the full schedule of the selected light."""
    await async_apply_schedule(await _async_resolve_light(call), call.data[ATTR_PERIODS])


async def async_apply_schedule(data: LedChihirosData, periods: list[dict[str, Any]]) -> None:
    """Validate and replace the schedule from an action or card save; ``[]`` clears it."""
    if not periods:
        spec = data.device.model.spec
        firmware = data.device.firmware_version
        supports_scenes = (
            isinstance(spec, LedSpec)
            and spec.scene_min_firmware is not None
            and (firmware is None or firmware >= spec.scene_min_firmware)
        )
        controller_mode = (
            (data.light_schedule.auto_controller or LedControllerMode.SCENE)
            if supports_scenes
            else LedControllerMode.CUSTOM_CURVE
        )
        async with _explicit_schedule(data, saved_kind="cleared"):
            try:
                await data.device.reset_settings(controller_mode=controller_mode)
            except ValueError as ex:
                raise HomeAssistantError(str(ex)) from ex
            _record_write(data, SERVICE_SET_SCHEDULE, periods=[])
        await async_refresh_status(data)
        return
    validate_schedule_periods(data, periods)
    accepted = [_period_details(period) for period in periods]
    async with _explicit_schedule(data, replacement=True, baseline=accepted, saved_kind="scene"):
        await _async_replace_schedule(data, periods)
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
    await async_apply_auto_curve(await _async_resolve_light(call), call.data[ATTR_CURVE])


async def async_apply_auto_curve(data: LedChihirosData, curve: dict[int, list[list[int]]]) -> None:
    """Validate and replace the whole curve from an action or card save."""
    validate_auto_curve(data, curve)
    spec = cast(LedSpec, data.device.model.spec)
    power_limited = data.device.power_profile is not None
    points = [
        (channel, minutes, ha_led_level(spec, channel, level, power_limited=power_limited))
        for channel, channel_points in curve.items()
        for minutes, level in channel_points
    ]
    async with _explicit_schedule(data, replacement=True, saved_kind="curve"):
        await _async_write_auto_curve(data, points)
        accepted = {str(channel): channel_points for channel, channel_points in curve.items()}
        _record_write(data, SERVICE_SET_AUTO_CURVE, curve=accepted)
    await async_refresh_status(data)


def _finalize_auto_curve_reset(data: LedChihirosData, *, previous: str, revision: int, completed: bool) -> None:
    """Update schedule tracking after a custom-curve reset without touching scenes."""
    store = data.light_schedule
    changed = data.device.schedule_revision != revision
    if not changed:
        store.saved_kind = previous
    else:
        store.saved_kind = ("cleared" if previous == "curve" else previous) if completed else "partial"
        store.managed_periods = None
        if previous == "curve":
            store.auto_controller = LedControllerMode.CUSTOM_CURVE if completed else None
        elif not completed:
            store.auto_controller = None
        store.acclimation.cancel()
        if completed:
            _record_write(data, SERVICE_RESET_AUTO_CURVE)
    store.async_changed()
    data.coordinator.async_update_listeners()


async def _async_reset_auto_curve_service(call: ServiceCall) -> None:
    """Clear only custom points, leaving scene programming and drafts intact."""
    data = await _async_resolve_light(call)
    _validate_curve_channels(data, {})
    store = data.light_schedule
    async with data.coordinator.async_device_command():
        if store.temporary.active:
            raise HomeAssistantError("End Temporary light before clearing the auto curve")
        previous = store.saved_kind
        revision = data.device.schedule_revision
        # A known scene remains authoritative: the custom reset does not touch it.
        if previous != "scene":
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
            await data.device.reset_auto_curve()
            completed = True
        except Exception as ex:
            raise HomeAssistantError(
                f"Failed to reset the auto curve for {data.device.name}; "
                "if the reset was sent, the previous curve may be lost."
            ) from ex
        finally:
            if previous != "scene":
                _finalize_auto_curve_reset(data, previous=previous, revision=revision, completed=completed)
                await store.async_flush()
    await async_refresh_status(data)


_SCHEDULE_SERVICE_REGISTRATIONS = (
    (SERVICE_SET_SCHEDULE, _async_set_schedule_service, SET_SCHEDULE_SCHEMA),
    (SERVICE_SET_AUTO_CURVE, _async_set_auto_curve_service, AUTO_CURVE_SCHEMA),
    (SERVICE_RESET_AUTO_CURVE, _async_reset_auto_curve_service, vol.Schema(DEVICE_SELECTOR_SCHEMA)),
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


async def _async_resolve_light(call: ServiceCall) -> LedChihirosData:
    data = resolve_service_device(call.hass, call.data)
    if not isinstance(data, LedChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a light")
    await async_require_light_control(call, data)
    return data


def _record_write(data: LedChihirosData, operation: str, **details: Any) -> None:
    data.light_schedule.async_record_write(operation, **details)


def _period_details(period: dict[str, Any]) -> dict[str, Any]:
    weekdays = period.get(ATTR_WEEKDAYS)
    return {
        ATTR_START: parse_schedule_time(period[ATTR_START]).strftime("%H:%M"),
        ATTR_END: parse_schedule_time(period[ATTR_END]).strftime("%H:%M"),
        ATTR_RAMP_UP_MINUTES: period[ATTR_RAMP_UP_MINUTES],
        ATTR_WEEKDAYS: [WeekdaySelect.everyday.value] if weekdays is None else weekdays,
        ATTR_BRIGHTNESS: brightness_from_service_data(period),
    }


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


def _validate_channel_level(chihiros_data: ChihirosData, channel: int, level: int, *, kind: str) -> None:
    spec = cast(LedSpec, chihiros_data.device.model.spec)
    maximum = spec.max_level(channel) if chihiros_data.device.power_profile is not None else 100
    if not 0 <= level <= maximum:
        raise HomeAssistantError(f"{kind} level must be between 0 and {maximum} for {chihiros_data.device.name}")


def _validate_power_levels(chihiros_data: ChihirosData, levels: dict[int, int]) -> None:
    if (profile := chihiros_data.device.power_profile) is None:
        return
    full = {**dict.fromkeys(chihiros_data.device.colors.values(), 0), **levels}
    try:
        profile.validate_levels(full)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex


def validate_schedule_brightness(chihiros_data: ChihirosData, data: dict[str, Any]) -> None:
    """Validate schedule channel levels against the device model."""
    supported = set(chihiros_data.device.colors)
    brightness = brightness_from_service_data(data)
    if isinstance(brightness, int):
        if not supported:
            raise HomeAssistantError(f"{chihiros_data.device.name} does not expose any controllable channels")
        channel = chihiros_data.device.colors[_primary_channel(chihiros_data.device.colors)]
        _validate_channel_level(chihiros_data, channel, brightness, kind="Schedule")
        _validate_power_levels(chihiros_data, {channel: brightness})
        return
    if not brightness:
        raise HomeAssistantError("Schedule levels must contain at least one channel")
    if unsupported := set(brightness) - supported:
        raise HomeAssistantError(
            f"Channel {', '.join(sorted(unsupported))} is not supported by {chihiros_data.device.name}. "
            f"Supported channels: {', '.join(sorted(supported))}"
        )
    for color, level in brightness.items():
        _validate_channel_level(chihiros_data, chihiros_data.device.colors[color], level, kind="Schedule")
    _validate_power_levels(
        chihiros_data, {chihiros_data.device.colors[color]: level for color, level in brightness.items()}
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
    """Validate minutes and model-specific channel levels."""
    _validate_curve_point_count(chihiros_data, channel, points)
    for minutes, level in points:
        if not 0 <= minutes <= AUTO_POINT_MAX_MINUTES:
            raise HomeAssistantError(
                f"Auto curve point minutes must be between 0 and {AUTO_POINT_MAX_MINUTES} for "
                f"{chihiros_data.device.name}"
            )
        _validate_channel_level(chihiros_data, channel, level, kind="Auto curve point")


def validate_auto_curve(chihiros_data: ChihirosData, curve: dict[int, list[list[int]]]) -> None:
    """Validate auto-curve points before any destructive writes."""
    if not curve:
        raise HomeAssistantError("Auto curve must contain at least one channel with at least one point")
    _validate_curve_channels(chihiros_data, curve)
    for channel, points in curve.items():
        _validate_curve_channel_points(chihiros_data, channel, points)
    if (profile := chihiros_data.device.power_profile) is not None:
        all_points = [
            (channel, minutes, level) for channel, channel_points in curve.items() for minutes, level in channel_points
        ]
        try:
            profile.validate_curve(all_points)
        except ValueError as ex:
            raise HomeAssistantError(str(ex)) from ex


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
    """Return service brightness or channel levels."""
    if ATTR_LEVELS in data:
        return dict(data[ATTR_LEVELS])
    brightness = data[ATTR_BRIGHTNESS]
    return dict(brightness) if isinstance(brightness, dict) else brightness


def _primary_channel(channels: dict[str, int]) -> str:
    return "white" if "white" in channels else min(channels, key=channels.__getitem__)


def model_brightness_from_service_data(chihiros_data: ChihirosData, data: dict[str, Any]) -> int | dict[str, int]:
    """Convert non-dynamic percentages; retain dynamic model units unchanged."""
    brightness = brightness_from_service_data(data)
    channels = chihiros_data.device.colors
    spec = cast(LedSpec, chihiros_data.device.model.spec)
    power_limited = chihiros_data.device.power_profile is not None
    if isinstance(brightness, int):
        primary = _primary_channel(channels)
        return ha_led_level(spec, channels[primary], brightness, power_limited=power_limited)
    return {
        color: ha_led_level(spec, channels[color], level, power_limited=power_limited)
        for color, level in brightness.items()
    }


def parse_weekdays(value: list[str] | None) -> list[WeekdaySelect] | None:
    """Parse service weekday strings."""
    return None if value is None else [WeekdaySelect(weekday) for weekday in value]


async def async_refresh_status(chihiros_data: ChihirosData) -> None:
    """Refresh schedule sensors after a schedule write."""
    try:
        await chihiros_data.coordinator.async_request_status()
    except Exception:
        _LOGGER.debug("Failed to refresh Chihiros status after schedule write", exc_info=True)
