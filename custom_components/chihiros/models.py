"""Typed data records used by the Chihiros integration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .coordinator import ChihirosDataUpdateCoordinator
from .dosing import DosingCalibrationTracker, DosingDailyTotals, DosingProgrammingTracker
from .runtime import (
    BaseChihirosClient,
    Co2ChihirosClient,
    DosingChihirosClient,
    FanChihirosClient,
    LedChihirosClient,
    StirrerChihirosClient,
)
from .vendor.chihiros_led_control.protocol.stirrer import STIRRER_SPEED_DEFAULT

if TYPE_CHECKING:
    from .co2 import Co2Schedule
    from .container import DosingContainerTracker
    from .heater_schedule import HeaterScheduleStore
    from .led_controls import LightScheduleStore
    from .standalone_fan import FanScheduleStore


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
class PendingDosingWrite:
    """Post-write work still owed for an accepted channel program."""

    setup: dict[str, Any]
    storage: bool
    stirrers: set[str]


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


@dataclass
class Co2ChihirosData(ChihirosData):
    """Data held for a CO2 controller entry."""

    device: Co2ChihirosClient
    co2_schedule: Co2Schedule


@dataclass
class HeaterChihirosData(ChihirosData):
    """Data held for a heater entry."""

    heater_schedule: HeaterScheduleStore


@dataclass
class LedChihirosData(ChihirosData):
    """Data held for an LED entry."""

    device: LedChihirosClient
    light_schedule: LightScheduleStore


@dataclass
class FanChihirosData(ChihirosData):
    """Data held for a standalone cooling fan entry."""

    device: FanChihirosClient
    fan_store: FanScheduleStore

    @property
    def fan_temp_pair(self) -> dict[str, int | None]:
        """Return the stored or legacy-restored temperature thresholds."""
        return self.fan_store.temp_pair

    @property
    def fan_schedule(self) -> list[dict[str, Any]]:
        """Return the persisted timed schedule periods."""
        return self.fan_store.periods

    @fan_schedule.setter
    def fan_schedule(self, value: list[dict[str, Any]]) -> None:
        self.fan_store.periods = value

    @property
    def fan_mode(self) -> str:
        """Return the persisted fan operating mode."""
        return self.fan_store.mode

    @fan_mode.setter
    def fan_mode(self, value: str) -> None:
        self.fan_store.mode = value
