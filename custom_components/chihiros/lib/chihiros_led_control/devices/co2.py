"""CO2 controller family driver."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING

from ..models import Co2ControllerSpec, DeviceModel
from ..protocol import co2 as commands
from ..protocol.frame import create_command_encoding, encode_timestamp
from ..registry import CO2_CONTROLLER
from ..transport import ChihirosTransport, UnsupportedWriteBoundary, WriteBoundary, finish_shielded_cleanup
from .base import BaseChihirosDevice, DeviceClock

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData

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

    def _clock_frame(self, message_id: tuple[int, int], timestamp: datetime.datetime | None = None) -> bytes:
        encoded = self._encode_device_timestamp() if timestamp is None else encode_timestamp(timestamp)
        return bytes(create_command_encoding(90, 9, message_id, encoded))

    async def sync_clock(self, timestamp: datetime.datetime | None = None) -> None:
        """Synchronize the controller clock without modifying its schedule."""
        async with self._lock:
            message_id = self.get_next_msg_id()
            boundary = WriteBoundary(
                0,
                lambda: None,
                self._connection_prelude,
                CO2_FRAME_DELAY,
                lambda: self._clock_frame(message_id, timestamp),
            )
            await self._send_command([], 3, notification_wait=0, boundary=boundary)

    async def set_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Open the valve daily at ``start`` and close it later the same day at ``end``."""
        await self.replace_schedule(((start, end),))

    async def clear_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Clear both timed output changes and disable the window."""
        await self.replace_schedule((), disabled=((start, end),))

    async def replace_schedule(
        self, windows: Sequence[commands.Co2Window], *, disabled: Sequence[commands.Co2Window] = ()
    ) -> None:
        """Replace the complete schedule, explicitly disabling the supplied windows first."""
        if self.supports_linked_co2:
            raise ValueError("Classic CO2 schedules are not supported on DYNCO2 / DYNSCO2 controllers")
        enabled_windows = tuple(windows)
        disabled_windows = tuple(disabled)
        commands.validate_schedule_windows(enabled_windows)
        for start, end in disabled_windows:
            commands.validate_schedule_window(start, end)
        await self._write_schedule(enabled_windows, disabled_windows)

    async def query_status(self) -> None:
        """Do nothing: the controller has no status readback."""

    @property
    def supports_temporary_override(self) -> bool:
        """Return whether this controller supports APRO temporary override frames."""
        return (isinstance(self.model.spec, Co2ControllerSpec) and self.model.spec.supports_temporary_override) or (
            self.name or ""
        ).upper().startswith("DYAPRCO2")

    def _require_temporary_override(self) -> None:
        if not self.supports_temporary_override:
            raise ValueError("Temporary override is only supported on APRO CO2 controllers (DYAPRCO2)")

    async def set_temporary_override(self, duration_minutes: int, *, on: bool, duration_seconds: int = 0) -> None:
        """Start an APRO CO2 temporary override (1-180 min)."""
        self._require_temporary_override()
        commands.validate_temporary_override(duration_minutes, duration_seconds)
        async with self._lock:
            frame = commands.create_temporary_override_command(
                self.get_next_msg_id(), duration_minutes, on=on, duration_seconds=duration_seconds
            )
            await self._send_command([bytes(frame)], 1, notification_wait=0)

    async def cancel_temporary_override(self) -> None:
        """Cancel an active APRO CO2 temporary override."""
        self._require_temporary_override()
        async with self._lock:
            frame = commands.create_cancel_override_command(self.get_next_msg_id())
            await self._send_command([bytes(frame)], 1, notification_wait=0)

    @property
    def supports_linked_co2(self) -> bool:
        """Return whether this controller supports New/Smart CO2 linked commands."""
        return (isinstance(self.model.spec, Co2ControllerSpec) and self.model.spec.supports_linked_co2) or (
            self.name or ""
        ).upper().startswith(("DYNCO2", "DYNSCO2"))

    def _require_linked_co2(self) -> None:
        if not self.supports_linked_co2:
            raise ValueError("Linked CO2 commands are only supported on DYNCO2 / DYNSCO2 controllers")

    async def set_linked_manual(self, *, on: bool) -> None:
        """Send the New/Smart CO2 manual toggle frame (``0x5A, 0x27``)."""
        self._require_linked_co2()
        async with self._lock:
            frame = commands.create_new_co2_manual_command(self.get_next_msg_id(), on=on)
            await self._send_command([bytes(frame)], 1, notification_wait=0)

    async def set_linked_scene(
        self,
        start: datetime.time,
        end: datetime.time,
        weekdays: int = 0x7F,
        *,
        cancel: bool = False,
        offset_minutes: int = 0,
    ) -> None:
        """Send a New/Smart CO2 linked-master scene frame (``0xA5, 0x26``)."""
        self._require_linked_co2()
        if not cancel:
            commands.validate_linked_scene(start, end, weekdays, offset_minutes=offset_minutes)
        async with self._lock:
            frame = commands.create_linked_scene_command(
                self.get_next_msg_id(), start, end, weekdays, cancel=cancel, offset_minutes=offset_minutes
            )
            if cancel:
                await self._send_command([bytes(frame)], 1, notification_wait=0)
                return
            clock_id = self.get_next_msg_id()
            boundary = WriteBoundary(
                0, lambda: None, self._connection_prelude, CO2_FRAME_DELAY, lambda: self._clock_frame(clock_id)
            )
            try:
                await self._send_command([bytes(frame)], 1, notification_wait=0, boundary=boundary)
            except UnsupportedWriteBoundary:
                # The basic transport contract still supports a clock and scene batch.
                await self._send_command([self._clock_frame(clock_id), bytes(frame)], 1, notification_wait=0)

    def _schedule_frames(self, windows: Sequence[commands.Co2Window], *, enabled: bool) -> Iterator[bytearray]:
        start_value, end_value = (
            (commands.CO2_SLOT_ON, commands.CO2_SLOT_OFF)
            if enabled
            else (commands.CO2_SLOT_EMPTY, commands.CO2_SLOT_EMPTY)
        )
        for start, end in windows:
            yield commands.create_schedule_slot_command(self.get_next_msg_id(), start, start_value)
            yield commands.create_schedule_slot_command(self.get_next_msg_id(), end, end_value)
            yield commands.create_schedule_window_command(self.get_next_msg_id(), start, end, enabled=enabled)

    async def _clear_partial_schedule(self, windows: Sequence[commands.Co2Window]) -> bool:
        """Best-effort clear a possibly incomplete schedule."""
        try:
            frames = [
                commands.create_reset_schedule_command(self.get_next_msg_id()),
                *self._schedule_frames(windows, enabled=False),
            ]
            boundary = WriteBoundary(0, lambda: None, self._connection_prelude, CO2_FRAME_DELAY)
            await self._send_command(frames, 3, notification_wait=0, boundary=boundary)
        except Exception:
            self._logger.exception("%s: Failed to clear a partial CO2 schedule", self.name)
            return False
        return True

    async def _finish_schedule_cleanup(self, windows: Sequence[commands.Co2Window], failure: BaseException) -> None:
        """Finish cleanup and notify subscribers even if cancellation recurs."""
        cleared, cancelled = await finish_shielded_cleanup(self._clear_partial_schedule(windows))
        self._notify_schedule_interruption(cleared)
        if cancelled:
            raise asyncio.CancelledError from failure

    def _notify_schedule_interruption(self, cleared: bool) -> None:
        for callback in tuple(self._schedule_interruption_callbacks):
            try:
                callback(cleared)
            except Exception:
                self._logger.exception("Schedule interruption callback failed for %s", self.name)

    async def _write_schedule(
        self, windows: tuple[commands.Co2Window, ...], disabled: tuple[commands.Co2Window, ...]
    ) -> None:
        async with self._lock:
            started = False

            def before_reset() -> None:
                nonlocal started
                started = True

            clock_id = self.get_next_msg_id()
            frames = [
                commands.create_reset_schedule_command(self.get_next_msg_id()),
                *self._schedule_frames(disabled, enabled=False),
                *self._schedule_frames(windows, enabled=True),
            ]
            boundary = WriteBoundary(
                0, before_reset, self._connection_prelude, CO2_FRAME_DELAY, lambda: self._clock_frame(clock_id)
            )
            try:
                await self._send_command(frames, 3, notification_wait=0, boundary=boundary)
            except (Exception, asyncio.CancelledError) as ex:
                if started:
                    await self._finish_schedule_cleanup(disabled + windows, ex)
                raise


__all__ = ["ChihirosCo2Controller"]
