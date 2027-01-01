"""Typed data records used by the Chihiros integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .coordinator import ChihirosDataUpdateCoordinator
from .dosing import DosingCalibrationTracker, DosingDailyTotals, DosingProgrammingTracker
from .runtime import (
    BaseChihirosClient,
    Co2ChihirosClient,
    DosingChihirosClient,
    FanChihirosClient,
    HeaterChihirosClient,
    LedChihirosClient,
    StirrerChihirosClient,
)

if TYPE_CHECKING:
    from .co2 import Co2Schedule
    from .container import DosingContainerTracker
    from .heater_schedule import HeaterScheduleStore
    from .led_controls import LightScheduleStore
    from .lib.chihiros_led_control.models import LedSpec
    from .light import ChihirosRGBLightEntity
    from .number import FanTemperaturePair
    from .periodic_sync import PeriodicSyncScheduler
    from .standalone_fan import FanScheduleStore


def ha_led_level(spec: LedSpec, channel: int, percent: int, *, power_limited: bool) -> int:
    """Convert HA percentages to raw levels without exposing dynamic overdrive."""
    return percent if power_limited else spec.percent_to_level(channel, percent)


@dataclass
class StirrerChannelState:
    """Locally tracked state of one magnetic-stirrer channel."""

    speed: int | None = None
    pre_seconds: int | None = None
    running: bool = False
    name: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class ChihirosData:
    """Common data held for every configured device."""

    title: str
    device: BaseChihirosClient
    coordinator: ChihirosDataUpdateCoordinator
    periodic_sync: PeriodicSyncScheduler | None = field(default=None, init=False, repr=False)


@dataclass
class PendingDosingWrite:
    """Post-write work still owed for an accepted channel program."""

    setup: dict[str, Any]
    storage: bool
    stirrers: set[str]
    schedule_request: Mapping[str, Any] | None = None


@dataclass
class DosingChihirosData(ChihirosData):
    """Data held for a dosing-pump entry."""

    device: DosingChihirosClient
    dosing_totals: DosingDailyTotals
    dosing_volumes: list[float]
    dosing_programming: DosingProgrammingTracker
    dosing_calibration: DosingCalibrationTracker
    pending_writes: dict[int, PendingDosingWrite] = field(default_factory=dict)

    @property
    def containers(self) -> DosingContainerTracker:
        """Return the container levels saved with this pump's dose totals."""
        return self.dosing_totals.containers


@dataclass
class StirrerChihirosData(ChihirosData):
    """Data held for a magnetic-stirrer entry."""

    device: StirrerChihirosClient
    stirrer_states: list[StirrerChannelState]
    dosing_programming: DosingProgrammingTracker
    mirror_channel_count: int | None = None
    retiring_channel_count: int | None = None

    @property
    def active_channel_count(self) -> int:
        """Return the channels currently safe for ordinary writes."""
        return min(
            count
            for count in (len(self.stirrer_states), self.mirror_channel_count, self.retiring_channel_count)
            if count is not None
        )


@dataclass
class Co2ChihirosData(ChihirosData):
    """Data held for a CO2 controller entry."""

    device: Co2ChihirosClient
    co2_schedule: Co2Schedule


@dataclass
class HeaterChihirosData(ChihirosData):
    """Data held for a heater entry."""

    device: HeaterChihirosClient
    heater_schedule: HeaterScheduleStore


@dataclass
class LedChihirosData(ChihirosData):
    """Data held for an LED entry."""

    device: LedChihirosClient
    light_schedule: LightScheduleStore
    fan_temperature_pair: FanTemperaturePair | None = None
    rgb_light: ChihirosRGBLightEntity | None = None

    def valid_manual_levels(self, levels: Any) -> bool:
        """Only complete, in-range blends within this lamp's budget can be restored."""
        colors = self.device.model.color_channels
        if not isinstance(levels, dict) or not colors or levels.keys() != colors.keys():
            return False
        spec = self.device.model.spec
        if not all(
            type(levels[name]) is int and 0 <= levels[name] <= spec.max_level(ch) for name, ch in colors.items()
        ):
            return False
        profile = self.device.power_profile
        return profile is None or not profile.exceeds_limit({ch: levels[name] for name, ch in colors.items()})


@dataclass
class FanChihirosData(ChihirosData):
    """Data held for a standalone cooling fan entry."""

    device: FanChihirosClient
    fan_store: FanScheduleStore
