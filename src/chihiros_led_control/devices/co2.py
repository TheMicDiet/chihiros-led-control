"""CO2 controller family driver."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable, Sequence

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from ..models import DeviceModel
from ..protocol import co2 as commands
from ..protocol.frame import create_command_encoding
from ..registry import CO2_CONTROLLER
from ..transport import ChihirosTransport, WriteBoundary
from .base import BaseChihirosDevice, DeviceClock

# The reference implementation paces CO2 frames 200 ms apart.
CO2_FRAME_DELAY = 0.2


class ChihirosCo2Controller(BaseChihirosDevice):
    """BLE client for a Chihiros CO2 controller.

    The controller reports nothing back, so the schedule is write-only. The
    connection prelude authenticates; schedule writes explicitly sync the clock.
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
        self._schedule_interruption_callbacks: set[Callable[[bool], None]] = set()

    def add_schedule_interruption_callback(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Subscribe to interrupted schedule writes and their cleanup outcome."""
        self._schedule_interruption_callbacks.add(callback)

        def remove_callback() -> None:
            self._schedule_interruption_callbacks.discard(callback)

        return remove_callback

    async def _connection_prelude(self) -> Sequence[bytes]:
        """Authenticate without implicitly writing the clock."""
        return [create_command_encoding(90, 4, self.get_next_msg_id(), [1])]

    def _clock_frame(self) -> bytearray:
        return create_command_encoding(90, 9, self.get_next_msg_id(), self._encode_device_timestamp())

    async def sync_clock(self) -> None:
        """Synchronize the controller clock without modifying its schedule."""
        async with self._lock:
            await self._send_command(self._clock_frame(), 3, notification_wait=0)

    async def set_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Open the valve daily at ``start`` and close it at ``end``."""
        if start.replace(second=0, microsecond=0) == end.replace(second=0, microsecond=0):
            raise ValueError("CO2 start and end time must differ")
        await self._write_slots(start, commands.CO2_SLOT_ON, end, commands.CO2_SLOT_OFF)

    async def clear_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Clear both timed output changes."""
        await self._write_slots(start, commands.CO2_SLOT_EMPTY, end, commands.CO2_SLOT_EMPTY)

    async def query_status(self) -> None:
        """Do nothing: the controller has no status readback."""

    def _slot_frames(
        self, start: datetime.time, start_value: int, end: datetime.time, end_value: int
    ) -> list[bytes | bytearray]:
        return [
            commands.create_reset_schedule_command(self.get_next_msg_id()),
            commands.create_schedule_slot_command(self.get_next_msg_id(), start, start_value),
            commands.create_schedule_slot_command(self.get_next_msg_id(), end, end_value),
        ]

    async def _clear_partial_schedule(self, start: datetime.time, end: datetime.time) -> bool:
        """Best-effort clear a possibly incomplete schedule."""
        try:
            frames = self._slot_frames(start, commands.CO2_SLOT_EMPTY, end, commands.CO2_SLOT_EMPTY)
            boundary = WriteBoundary(0, lambda: None, self._connection_prelude, CO2_FRAME_DELAY)
            await self._send_command(frames, 3, notification_wait=0, boundary=boundary)
        except Exception:
            self._logger.exception("%s: Failed to clear a partial CO2 schedule", self.name)
            return False
        return True

    async def _finish_schedule_cleanup(self, start: datetime.time, end: datetime.time, failure: BaseException) -> None:
        """Finish cleanup and notify subscribers even if cancellation recurs."""
        cleanup = asyncio.create_task(self._clear_partial_schedule(start, end))
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        self._notify_schedule_interruption(cleanup.result())
        if cancelled:
            raise asyncio.CancelledError from failure

    def _notify_schedule_interruption(self, cleared: bool) -> None:
        for callback in tuple(self._schedule_interruption_callbacks):
            try:
                callback(cleared)
            except Exception:
                self._logger.exception("Schedule interruption callback failed for %s", self.name)

    async def _write_slots(self, start: datetime.time, start_value: int, end: datetime.time, end_value: int) -> None:
        async with self._lock:
            started = False

            def before_reset() -> None:
                nonlocal started
                started = True

            frames = [self._clock_frame(), *self._slot_frames(start, start_value, end, end_value)]
            boundary = WriteBoundary(1, before_reset, self._connection_prelude, CO2_FRAME_DELAY)
            try:
                await self._send_command(frames, 3, notification_wait=0, boundary=boundary)
            except (Exception, asyncio.CancelledError) as ex:
                if started:
                    await self._finish_schedule_cleanup(start, end, ex)
                raise


__all__ = ["ChihirosCo2Controller"]
