"""Typed data records used by the Chihiros integration."""

from __future__ import annotations

import asyncio
import datetime
from dataclasses import dataclass, field

from .container import DosingContainerTracker
from .coordinator import ChihirosDataUpdateCoordinator
from .dosing import DosingCalibrationTracker, DosingDailyTotals, DosingProgrammingTracker
from .heater_schedule import HeaterScheduleStore
from .led_controls import LightControls
from .runtime import BaseChihirosClient, DosingChihirosClient, StirrerChihirosClient
from .vendor.chihiros_led_control.protocol.stirrer import STIRRER_SPEED_DEFAULT


@dataclass
class StirrerChannelState:
    """Locally tracked state of one magnetic-stirrer channel."""

    speed: int = STIRRER_SPEED_DEFAULT
    pre_seconds: int = 0
    running: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class ChihirosData:
    """Common data held for every configured device."""

    title: str
    device: BaseChihirosClient
    coordinator: ChihirosDataUpdateCoordinator


@dataclass
class DosingChihirosData(ChihirosData):
    """Data held for a dosing-pump entry."""

    device: DosingChihirosClient
    dosing_totals: DosingDailyTotals
    dosing_volumes: list[float]
    dosing_programming: DosingProgrammingTracker
    dosing_calibration: DosingCalibrationTracker
    containers: DosingContainerTracker | None = None


@dataclass
class StirrerChihirosData(ChihirosData):
    """Data held for a magnetic-stirrer entry."""

    device: StirrerChihirosClient
    stirrer_states: list[StirrerChannelState]
    dosing_programming: DosingProgrammingTracker


CO2_PERIOD_COUNT = 4


@dataclass
class Co2ScheduleState:
    """Schedule written to a CO2 controller through Home Assistant."""

    enabled: bool | None = None
    # Daily valve periods; a period whose start equals its end is unused.
    periods: list[tuple[datetime.time, datetime.time]] = field(
        default_factory=lambda: (
            [(datetime.time(9, 0), datetime.time(17, 0))]
            + [(datetime.time(0, 0), datetime.time(0, 0))] * (CO2_PERIOD_COUNT - 1)
        )
    )
    # Slot times last written to the controller, cleared when they are no longer used.
    written: frozenset[datetime.time] = frozenset()
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def active_periods(self) -> list[tuple[datetime.time, datetime.time]]:
        """Return the used periods."""
        return [(start, end) for start, end in self.periods if start != end]


@dataclass
class HeaterChihirosData(ChihirosData):
    """Data held for a heater entry: the schedule written by Home Assistant."""

    heater_schedule: HeaterScheduleStore | None = None


@dataclass
class Co2ChihirosData(ChihirosData):
    """Data held for a CO2 controller entry."""

    co2_schedule: Co2ScheduleState = field(default_factory=Co2ScheduleState)


@dataclass
class LedChihirosData(ChihirosData):
    """Data held for an LED entry: Home Assistant-side light features."""

    fade_tasks: set[asyncio.Task[None]] = field(default_factory=set)
    light_controls: LightControls | None = None

    def cancel_fades(self) -> None:
        """Stop running brightness transitions before another command takes over."""
        for task in tuple(self.fade_tasks):
            task.cancel()
        self.fade_tasks.clear()
