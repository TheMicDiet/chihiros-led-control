"""Development fake for write-only CO2 controllers."""

# These fake methods mirror runtime protocols; narrow surfaces intentionally omit docs.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable, Sequence

from ..vendor.chihiros_led_control.protocol.co2 import (
    Co2Window,
    create_cancel_override_command,
    create_linked_scene_command,
    create_new_co2_manual_command,
    create_temporary_override_command,
    validate_schedule_windows,
)
from .base import FakeBaseDevice


class FakeCo2Device(FakeBaseDevice):
    """Keep local settings without reporting a physical valve state."""

    def __init__(self, device_info) -> None:
        super().__init__(device_info)
        self.schedule: tuple[Co2Window, ...] = ()
        self.last_clock_sync: datetime.datetime | None = None
        self.linked_manual_on: bool | None = None
        self.last_linked_scene: dict[str, object] | None = None

    def add_schedule_interruption_callback(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        # Fake writes cannot be interrupted after reaching hardware.
        return lambda: None

    async def sync_clock(self) -> None:
        await asyncio.sleep(0)
        self.last_clock_sync = datetime.datetime.now()

    async def replace_schedule(self, windows: Sequence[Co2Window], *, disabled: Sequence[Co2Window] = ()) -> None:
        validate_schedule_windows(windows)
        schedule = tuple(
            (datetime.time(start.hour, start.minute), datetime.time(end.hour, end.minute)) for start, end in windows
        )
        await self.sync_clock()
        self.schedule = schedule

    async def query_status(self) -> None:
        """Do not publish status; the real controller has no readback."""

    @property
    def supports_temporary_override(self) -> bool:
        return (self.name or "").upper().startswith("DYAPRCO2")

    async def set_temporary_override(self, duration_minutes: int, *, on: bool, duration_seconds: int = 0) -> None:
        if not self.supports_temporary_override:
            raise ValueError("Temporary override is only supported on APRO CO2 controllers (DYAPRCO2)")
        create_temporary_override_command((0, 0), duration_minutes, on=on, duration_seconds=duration_seconds)
        await asyncio.sleep(0)

    async def cancel_temporary_override(self) -> None:
        if not self.supports_temporary_override:
            raise ValueError("Temporary override is only supported on APRO CO2 controllers (DYAPRCO2)")
        create_cancel_override_command((0, 0))
        await asyncio.sleep(0)

    @property
    def supports_linked_co2(self) -> bool:
        return (self.name or "").upper().startswith(("DYNCO2", "DYNSCO2"))

    async def set_linked_manual(self, *, on: bool) -> None:
        if not self.supports_linked_co2:
            raise ValueError("Linked CO2 commands are only supported on DYNCO2 / DYNSCO2 controllers")
        create_new_co2_manual_command((0, 0), on=on)
        await asyncio.sleep(0)
        self.linked_manual_on = on

    async def set_linked_scene(
        self,
        start: datetime.time,
        end: datetime.time,
        weekdays: int = 0x7F,
        *,
        cancel: bool = False,
        offset_minutes: int = 0,
    ) -> None:
        if not self.supports_linked_co2:
            raise ValueError("Linked CO2 commands are only supported on DYNCO2 / DYNSCO2 controllers")
        create_linked_scene_command((0, 0), start, end, weekdays, cancel=cancel, offset_minutes=offset_minutes)
        await asyncio.sleep(0)
        self.last_linked_scene = {
            "start": start,
            "end": end,
            "weekdays": weekdays,
            "cancel": cancel,
            "offset_minutes": offset_minutes,
        }


__all__ = ["FakeCo2Device"]
