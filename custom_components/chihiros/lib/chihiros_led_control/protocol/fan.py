"""Standalone cooling fan (DYFAN / DYNFAN) command and notification codec."""

from __future__ import annotations

import datetime
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

from .frame import create_command_encoding
from .led import create_add_auto_setting_command, create_reset_scene_settings_command
from .notifications import FanTemperatureNotification

FAN_MIN_SPEED = 0
FAN_MAX_SPEED = 100
FAN_MAX_TEMP_C = 100
FAN_DEFAULT_SCHEDULE_TEMP_C = 25
FAN_DEFAULT_NORMAL_MODE_TEMP = 0xFF
FAN_ECO_ON_SUBCOMMAND = 0x22
FAN_ECO_OFF_SUBCOMMAND = 0x23
FAN_NOTIFY_HEADER = 0x5B
FAN_NOTIFY_TEMPS_MODE = 0x25


@dataclass(frozen=True, slots=True)
class FanSchedulePeriod:
    """One timed fan speed period encoded with ``setLedNewScene`` (``0xA5, 25``)."""

    start: datetime.time
    end: datetime.time
    speed: int
    weekdays: int = 127
    ramp_up_minutes: int = 0
    temperature_c: int = FAN_DEFAULT_SCHEDULE_TEMP_C


def _validate_speed(speed: int) -> None:
    if not FAN_MIN_SPEED <= speed <= FAN_MAX_SPEED:
        raise ValueError(f"Fan speed must be between {FAN_MIN_SPEED} and {FAN_MAX_SPEED}")


def _validate_temp(temp_c: int, name: str) -> None:
    if not 0 <= temp_c <= FAN_MAX_TEMP_C:
        raise ValueError(f"{name} must be between 0 and {FAN_MAX_TEMP_C} °C")


def validate_fan_manual_speed(speed: int, normal_mode_temp: int = FAN_DEFAULT_NORMAL_MODE_TEMP) -> None:
    """Validate manual fan speed inputs without building a frame."""
    _validate_speed(speed)
    if normal_mode_temp != FAN_DEFAULT_NORMAL_MODE_TEMP:
        _validate_temp(normal_mode_temp, "Normal mode temperature")


def create_fan_manual_speed_command(
    msg_id: tuple[int, int],
    speed: int,
    normal_mode_temp: int = FAN_DEFAULT_NORMAL_MODE_TEMP,
) -> bytearray:
    """Encode ``setManualFanCode`` (``0x5A, 7, [normal_mode_temp, speed]``)."""
    validate_fan_manual_speed(speed, normal_mode_temp)
    return create_command_encoding(0x5A, 7, msg_id, [normal_mode_temp, speed])


def validate_fan_temperature_range(low_temp_c: int, high_temp_c: int) -> None:
    """Validate auto-mode thresholds."""
    _validate_temp(low_temp_c, "Low temperature")
    _validate_temp(high_temp_c, "High temperature")
    if low_temp_c >= high_temp_c:
        raise ValueError("Low temperature must be below high temperature")


def create_fan_temperature_command(msg_id: tuple[int, int], low_temp_c: int, high_temp_c: int) -> bytearray:
    """Encode ``setFanTemperature`` (``0xA5, 33, [low, high, 255]``)."""
    validate_fan_temperature_range(low_temp_c, high_temp_c)
    return create_command_encoding(0xA5, 33, msg_id, [low_temp_c, high_temp_c, 0xFF])


def validate_fan_alert(alert_temp_c: int) -> None:
    """Validate an over-temperature alert threshold."""
    _validate_temp(alert_temp_c, "Alert temperature")


def create_fan_alert_command(msg_id: tuple[int, int], alert_temp_c: int) -> bytearray:
    """Encode ``setFanAlert`` (``0x5A, 40, [temp, 0]``)."""
    validate_fan_alert(alert_temp_c)
    return create_command_encoding(0x5A, 40, msg_id, [alert_temp_c, 0])


def validate_fan_calibration(temp_c: float) -> None:
    """Validate a calibration reference temperature."""
    if not 0.0 <= temp_c <= FAN_MAX_TEMP_C:
        raise ValueError(f"Calibration temperature must be between 0 and {FAN_MAX_TEMP_C} °C")


def create_fan_calibrate_command(msg_id: tuple[int, int], temp_c: float) -> bytearray:
    """Encode fan temperature calibration (``0x5A, 47, [temp_int, temp_dec]``)."""
    validate_fan_calibration(temp_c)
    tenths = round(temp_c * 10)
    return create_command_encoding(0x5A, 47, msg_id, [tenths // 10, tenths % 10])


def create_fan_eco_command(msg_id: tuple[int, int], *, enabled: bool) -> bytearray:
    """Encode ``setFanEco`` (``0x5A, 5, [0x22|0x23, 255, 255]``)."""
    subcommand = FAN_ECO_ON_SUBCOMMAND if enabled else FAN_ECO_OFF_SUBCOMMAND
    return create_command_encoding(0x5A, 5, msg_id, [subcommand, 0xFF, 0xFF])


def validate_fan_schedule_period(period: FanSchedulePeriod) -> None:
    """Validate one timed period; the wire format has minute resolution."""
    _validate_speed(period.speed)
    _validate_temp(period.temperature_c, "Target temperature")
    if not 1 <= period.weekdays <= 127:
        raise ValueError("Fan schedule weekdays bitmask must be between 1 and 127")
    start = (period.start.hour, period.start.minute)
    end = (period.end.hour, period.end.minute)
    if start == end or (start == (23, 59) and end == (0, 0)):
        raise ValueError("Fan schedule start and end times must differ")
    if not 0 <= period.ramp_up_minutes <= 255:
        raise ValueError("Fan schedule ramp_up_minutes must be between 0 and 255")


def _weekly_fan_intervals(period: FanSchedulePeriod) -> Iterator[tuple[int, int]]:
    day_minutes = 24 * 60
    week_minutes = 7 * day_minutes
    start = period.start.hour * 60 + period.start.minute
    end = (period.end.hour * 60 + period.end.minute) or (day_minutes - 1)
    duration = (end - start) % day_minutes
    for day in range(7):
        if period.weekdays & (0x40 >> day):
            begin = day * day_minutes + start
            finish = begin + duration
            yield begin, min(finish, week_minutes)
            if finish > week_minutes:
                yield 0, finish - week_minutes


def validate_fan_schedule_periods(periods: Sequence[FanSchedulePeriod]) -> None:
    """Validate every period and reject overlapping intervals, including overnight rollover."""
    for period in periods:
        validate_fan_schedule_period(period)
    intervals = sorted(interval for period in periods for interval in _weekly_fan_intervals(period))
    for (_, end), (start, _) in pairwise(intervals):
        if start < end:
            raise ValueError("Fan schedule periods overlap")


def create_fan_schedule_command(msg_id: tuple[int, int], period: FanSchedulePeriod) -> bytearray:
    """Encode one timed fan schedule period using ``0xA5, 25``."""
    validate_fan_schedule_period(period)
    return create_add_auto_setting_command(
        msg_id,
        period.start,
        period.end,
        [period.speed, period.temperature_c],
        period.ramp_up_minutes,
        period.weekdays,
    )


def create_fan_reset_schedule_command(msg_id: tuple[int, int]) -> bytearray:
    """Clear timed fan schedules using ``0x5A, 5, [0x28, 255, 255]``."""
    return create_reset_scene_settings_command(msg_id)


def parse_notification(data: bytes | bytearray) -> FanTemperatureNotification | None:
    """Parse standalone fan live telemetry frames (``0x5B / 0x25``)."""
    if len(data) < 12 or data[0] != FAN_NOTIFY_HEADER or data[5] != FAN_NOTIFY_TEMPS_MODE:
        return None
    humidity = ((data[6] << 8) | data[7]) / 100
    ambient_temp = ((data[8] << 8) | data[9]) / 100
    water_temp = ((data[10] << 8) | data[11]) / 10
    return FanTemperatureNotification(
        humidity_percent=humidity,
        ambient_temperature_celsius=ambient_temp,
        water_temperature_celsius=water_temp,
        raw=bytes(data),
    )


__all__ = [
    "FAN_DEFAULT_NORMAL_MODE_TEMP",
    "FAN_DEFAULT_SCHEDULE_TEMP_C",
    "FAN_ECO_OFF_SUBCOMMAND",
    "FAN_ECO_ON_SUBCOMMAND",
    "FAN_MAX_SPEED",
    "FAN_MAX_TEMP_C",
    "FAN_MIN_SPEED",
    "FanSchedulePeriod",
    "FanTemperatureNotification",
    "create_fan_alert_command",
    "create_fan_calibrate_command",
    "create_fan_eco_command",
    "create_fan_manual_speed_command",
    "create_fan_reset_schedule_command",
    "create_fan_schedule_command",
    "create_fan_temperature_command",
    "parse_notification",
    "validate_fan_alert",
    "validate_fan_calibration",
    "validate_fan_manual_speed",
    "validate_fan_schedule_period",
    "validate_fan_schedule_periods",
    "validate_fan_temperature_range",
]
