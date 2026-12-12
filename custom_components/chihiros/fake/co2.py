"""Development fake for write-only CO2 controllers."""

# These fake methods mirror runtime protocols; narrow surfaces intentionally omit docs.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable

from .base import FakeBaseDevice


class FakeCo2Device(FakeBaseDevice):
    """Keep local settings without reporting a physical valve state."""

    def __init__(self, device_info) -> None:
        super().__init__(device_info)
        self.schedule: tuple[datetime.time, datetime.time] | None = None
        self.last_clock_sync: datetime.datetime | None = None

    def add_schedule_interruption_callback(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        # Fake writes cannot be interrupted after reaching hardware.
        return lambda: None

    async def sync_clock(self) -> None:
        await asyncio.sleep(0)
        self.last_clock_sync = datetime.datetime.now()

    async def set_schedule(self, start: datetime.time, end: datetime.time) -> None:
        start = start.replace(second=0, microsecond=0)
        end = end.replace(second=0, microsecond=0)
        if start == end:
            raise ValueError("CO2 start and end time must differ")
        await self.sync_clock()
        self.schedule = start, end

    async def clear_schedule(self, start: datetime.time, end: datetime.time) -> None:
        await self.sync_clock()
        self.schedule = None

    async def query_status(self) -> None:
        """Do not publish status; the real controller has no readback."""


__all__ = ["FakeCo2Device"]
