"""Passive notification value objects and the ParsedNotification union."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class RuntimeNotification:
    """Parsed LED runtime/status notification."""

    firmware_version: int
    runtime_minutes: int
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class FanStatusNotification:
    """Parsed fan-equipped LED status notification."""

    firmware_version: int
    fan_rpm: int
    temperature_celsius: int
    raw: bytes = field(default=b"", compare=False)
    fan_present: bool | None = None


@dataclass(frozen=True, slots=True)
class SchedulePoint:
    """Parsed auto schedule point."""

    hour: int
    minute: int
    levels: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class ScheduleSnapshotNotification:
    """Parsed auto schedule/status snapshot notification."""

    firmware_version: int
    points: tuple[SchedulePoint, ...]
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class DosingModesNotification:
    """Schedule modes read back from the four legacy DYDOSE channels."""

    modes: tuple[str | None, ...]
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class DosingTotalsNotification:
    """Per-channel lifetime dosed volumes reported by a dosing pump."""

    total_dosed_ul: tuple[int, ...]
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class DosingDailyNotification:
    """Per-channel ``dosed today`` volumes reported by a dosing pump."""

    dose_use_in_day_ul: tuple[int, ...]
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class HeaterTemperatureNotification:
    """Measured power and water temperature pushed by a Chihiros heater."""

    measured_power_watts: int
    current_temperature_celsius: float
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class HeaterPowerNotification:
    """Configured power and lifetime heating time reported by a heater."""

    power_watts: int
    heating_time_seconds: int
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class HeaterStatusNotification:
    """Runtime/alarm status pushed by a Chihiros heater."""

    work_time_hours: int
    alarms: int
    raw: bytes = field(default=b"", compare=False)


@dataclass(frozen=True, slots=True)
class FanTemperatureNotification:
    """Live telemetry reported by a standalone cooling fan (``0x5B / 0x25``)."""

    humidity_percent: float
    ambient_temperature_celsius: float
    water_temperature_celsius: float
    raw: bytes = field(default=b"", compare=False)


ParsedNotification = (
    RuntimeNotification
    | FanStatusNotification
    | FanTemperatureNotification
    | ScheduleSnapshotNotification
    | DosingModesNotification
    | DosingTotalsNotification
    | DosingDailyNotification
    | HeaterTemperatureNotification
    | HeaterPowerNotification
    | HeaterStatusNotification
)
