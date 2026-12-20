"""Standalone cooling fan (DYFAN / DYNFAN) command and notification codec."""

from __future__ import annotations

from dataclasses import dataclass

from .frame import create_command_encoding

FAN_MIN_SPEED = 0
FAN_MAX_SPEED = 100
FAN_MAX_TEMP_C = 100
FAN_DEFAULT_NORMAL_MODE_TEMP = 0xFF
FAN_ECO_ON_SUBCOMMAND = 0x22
FAN_ECO_OFF_SUBCOMMAND = 0x23
FAN_NOTIFY_HEADER = 0x5B
FAN_NOTIFY_TEMPS_MODE = 0x25


@dataclass(frozen=True, slots=True)
class FanTemperatureNotification:
    """Three live temperatures reported by ``0x5B / 0x25``."""

    t1_c: float
    t2_c: float
    t3_c: float
    raw: bytes


def _validate_speed(speed: int) -> None:
    if not FAN_MIN_SPEED <= speed <= FAN_MAX_SPEED:
        raise ValueError(f"Fan speed must be between {FAN_MIN_SPEED} and {FAN_MAX_SPEED}")


def _validate_temp(temp_c: int, name: str) -> None:
    if not 0 <= temp_c <= FAN_MAX_TEMP_C:
        raise ValueError(f"{name} must be between 0 and {FAN_MAX_TEMP_C} °C")


def create_fan_manual_speed_command(
    msg_id: tuple[int, int],
    speed: int,
    normal_mode_temp: int = FAN_DEFAULT_NORMAL_MODE_TEMP,
) -> bytearray:
    """Encode ``setManualFanCode`` (``0x5A, 7, [normal_mode_temp, speed]``)."""
    _validate_speed(speed)
    if normal_mode_temp != FAN_DEFAULT_NORMAL_MODE_TEMP:
        _validate_temp(normal_mode_temp, "Normal mode temperature")
    return create_command_encoding(0x5A, 7, msg_id, [normal_mode_temp, speed])


def create_fan_temperature_command(msg_id: tuple[int, int], low_temp_c: int, high_temp_c: int) -> bytearray:
    """Encode ``setFanTemperature`` (``0xA5, 33, [low, high, 255]``)."""
    _validate_temp(low_temp_c, "Low temperature")
    _validate_temp(high_temp_c, "High temperature")
    if low_temp_c >= high_temp_c:
        raise ValueError("Low temperature must be below high temperature")
    return create_command_encoding(0xA5, 33, msg_id, [low_temp_c, high_temp_c, 0xFF])


def create_fan_alert_command(msg_id: tuple[int, int], alert_temp_c: int) -> bytearray:
    """Encode ``setFanAlert`` (``0x5A, 40, [temp, 0]``)."""
    _validate_temp(alert_temp_c, "Alert temperature")
    return create_command_encoding(0x5A, 40, msg_id, [alert_temp_c, 0])


def create_fan_eco_command(msg_id: tuple[int, int], *, enabled: bool) -> bytearray:
    """Encode ``setFanEco`` (``0x5A, 5, [0x22|0x23, 255, 255]``)."""
    subcommand = FAN_ECO_ON_SUBCOMMAND if enabled else FAN_ECO_OFF_SUBCOMMAND
    return create_command_encoding(0x5A, 5, msg_id, [subcommand, 0xFF, 0xFF])


def parse_notification(data: bytes | bytearray) -> FanTemperatureNotification | None:
    """Parse standalone fan live temperature frames (``0x5B / 0x25``)."""
    if len(data) < 12 or data[0] != FAN_NOTIFY_HEADER or data[5] != FAN_NOTIFY_TEMPS_MODE:
        return None
    t1 = ((data[6] << 8) | data[7]) / 100
    t2 = ((data[8] << 8) | data[9]) / 100
    t3 = ((data[10] << 8) | data[11]) / 10
    return FanTemperatureNotification(t1_c=t1, t2_c=t2, t3_c=t3, raw=bytes(data))


__all__ = [
    "FAN_DEFAULT_NORMAL_MODE_TEMP",
    "FAN_ECO_OFF_SUBCOMMAND",
    "FAN_ECO_ON_SUBCOMMAND",
    "FAN_MAX_SPEED",
    "FAN_MAX_TEMP_C",
    "FAN_MIN_SPEED",
    "FanTemperatureNotification",
    "create_fan_alert_command",
    "create_fan_eco_command",
    "create_fan_manual_speed_command",
    "create_fan_temperature_command",
    "parse_notification",
]
