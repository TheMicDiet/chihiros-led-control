"""CO2 controller family driver."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Sequence

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from ..models import DeviceModel
from ..protocol import co2 as commands
from ..registry import CO2_CONTROLLER
from ..transport import ChihirosTransport
from .base import BaseChihirosDevice, DeviceClock

# The reference implementation paces CO2 frames 200 ms apart.
CO2_FRAME_DELAY = 0.2


class ChihirosCo2Controller(BaseChihirosDevice):
    """BLE client for a Chihiros CO2 controller.

    The controller reports nothing back, so the schedule is write-only. The
    connection prelude (authentication and clock sync) keeps the device clock
    in step with Home Assistant each time a schedule is written.
    """

    def __init__(
        self,
        ble_device: BLEDevice,
        model: DeviceModel = CO2_CONTROLLER,
        advertisement_data: AdvertisementData | None = None,
        *,
        transport: ChihirosTransport | None = None,
        clock: DeviceClock | None = None,
    ) -> None:
        """Create a CO2 controller client."""
        super().__init__(ble_device, model, advertisement_data, transport=transport, clock=clock)
        self._lock = asyncio.Lock()

    async def set_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Open the valve daily at ``start`` and close it at ``end``."""
        if start.replace(second=0, microsecond=0) == end.replace(second=0, microsecond=0):
            raise ValueError("CO2 start and end time must differ")
        await self._write_slots(start, commands.CO2_SLOT_ON, end, commands.CO2_SLOT_OFF)

    async def clear_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Mark both slots unused so the valve stays closed."""
        await self._write_slots(start, commands.CO2_SLOT_EMPTY, end, commands.CO2_SLOT_EMPTY)

    async def set_periods(
        self,
        periods: Sequence[tuple[datetime.time, datetime.time]],
        *,
        clear: Sequence[datetime.time] = (),
    ) -> None:
        """Open the valve in each ``(start, end)`` period daily, like the app's work durations.

        Slots are keyed by time, so ``clear`` lists times of earlier slots to mark
        unused (the app does this when a duration is removed). An empty
        ``periods`` with ``clear`` leaves the valve closed.
        """
        slots = co2_period_slots(periods)
        cleared = [at for at in dict.fromkeys(_minute(at) for at in clear) if at not in slots]
        frames = [commands.create_evaluate_schedule_command(self.get_next_msg_id())]
        frames.extend(
            commands.create_schedule_slot_command(self.get_next_msg_id(), at, commands.CO2_SLOT_EMPTY) for at in cleared
        )
        frames.extend(
            commands.create_schedule_slot_command(self.get_next_msg_id(), at, value) for at, value in slots.items()
        )
        async with self._lock:
            for frame in frames:
                await self._send_command(frame, 3)
                await asyncio.sleep(CO2_FRAME_DELAY)

    async def query_status(self) -> None:
        """Do nothing: the controller has no status readback."""

    async def _write_slots(self, start: datetime.time, start_value: int, end: datetime.time, end_value: int) -> None:
        frames = [
            commands.create_evaluate_schedule_command(self.get_next_msg_id()),
            commands.create_schedule_slot_command(self.get_next_msg_id(), start, start_value),
            commands.create_schedule_slot_command(self.get_next_msg_id(), end, end_value),
        ]
        async with self._lock:
            for frame in frames:
                await self._send_command(frame, 3)
                await asyncio.sleep(CO2_FRAME_DELAY)


def _minute(at: datetime.time) -> datetime.time:
    return at.replace(second=0, microsecond=0)


def _period_minutes(start: datetime.time, end: datetime.time) -> tuple[int, int]:
    if start == end:
        raise ValueError("CO2 start and end time must differ")
    begin = start.hour * 60 + start.minute
    finish = end.hour * 60 + end.minute
    return begin, finish if finish > begin else finish + 24 * 60


def co2_period_slots(periods: Sequence[tuple[datetime.time, datetime.time]]) -> dict[datetime.time, int]:
    """Return the on/off slots of daily periods, rejecting empty, shared-time or overlapping ones."""
    minimal = [(_minute(start), _minute(end)) for start, end in periods]
    spans = sorted(_period_minutes(start, end) for start, end in minimal)
    # Each period must end before the next starts, the last one also before the first starts the next day.
    following = [start for start, _ in spans[1:]] + [spans[0][0] + 24 * 60] if spans else []
    if any(end >= next_start for (_, end), next_start in zip(spans, following, strict=True)):
        raise ValueError("CO2 periods must not overlap or touch")
    slots: dict[datetime.time, int] = {}
    for start, end in minimal:
        slots[start] = commands.CO2_SLOT_ON
        slots[end] = commands.CO2_SLOT_OFF
    return slots


__all__ = ["ChihirosCo2Controller", "co2_period_slots"]
