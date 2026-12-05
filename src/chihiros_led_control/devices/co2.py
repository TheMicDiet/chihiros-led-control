"""CO2 controller family driver."""

from __future__ import annotations

import asyncio
import datetime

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


__all__ = ["ChihirosCo2Controller"]
