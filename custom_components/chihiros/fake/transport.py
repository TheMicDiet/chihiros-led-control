"""In-memory transport and simple responders for development fake devices."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from inspect import isawaitable

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from ..lib.chihiros_led_control.protocol.fan import FAN_NOTIFY_HEADER, FAN_NOTIFY_TEMPS_MODE
from ..lib.chihiros_led_control.protocol.frame import calculate_checksum
from ..lib.chihiros_led_control.transport import PreludeCallback, RawNotificationCallback, WriteBoundary

FrameResponder = Callable[[bytes], Sequence[bytes]]
BatchHook = Callable[[], Sequence[bytes]]


class FakeTransport:
    """In-memory ``ScheduleTransport`` that loops frames through optional responders."""

    def __init__(
        self,
        *,
        on_frame: FrameResponder | None = None,
        after_batch: BatchHook | None = None,
        simulator: object | None = None,
    ) -> None:
        """Create a fake transport with optional frame responder and simulator."""
        self.on_frame = on_frame
        self.after_batch = after_batch
        self.simulator = simulator
        self._notification_callback: RawNotificationCallback | None = None
        self._prelude_callback: PreludeCallback | None = None
        self._connected = False

    def update_device(self, ble_device: BLEDevice, advertisement_data: AdvertisementData | None) -> None:
        """Ignore BLE advertisement refreshes for in-memory fakes."""

    def set_callbacks(
        self,
        *,
        notification_callback: RawNotificationCallback,
        prelude_callback: PreludeCallback,
    ) -> None:
        """Store driver notification and connection-prelude callbacks."""
        self._notification_callback = notification_callback
        self._prelude_callback = prelude_callback

    def push(self, frame: bytes | bytearray) -> None:
        """Deliver a raw notification frame synchronously to the driver."""
        if self._notification_callback is not None:
            self._notification_callback(None, bytearray(frame))

    def _dispatch_frame(self, frame: bytes) -> None:
        if self.on_frame is None:
            return
        for reply in self.on_frame(frame):
            self.push(reply)

    async def _run_prelude(self, boundary: WriteBoundary | None) -> None:
        callback = boundary.prelude if boundary is not None else self._prelude_callback
        if callback is None:
            return
        result = callback()
        frames = await result if isawaitable(result) else result
        for frame in frames:
            self._dispatch_frame(bytes(frame))

    async def send(
        self,
        frames: Sequence[bytes],
        *,
        attempts: int,
        notification_wait: float,
        boundary: WriteBoundary | None = None,
    ) -> None:
        """Execute one batch instantaneously without hardware delays."""
        del attempts, notification_wait
        if not self._connected:
            self._connected = True
            await self._run_prelude(boundary)
        if boundary is not None and boundary.attempt_prefix is not None:
            self._dispatch_frame(bytes(boundary.attempt_prefix()))
        for index, frame in enumerate(frames):
            if boundary is not None and boundary.index == index:
                boundary.before_write()
            self._dispatch_frame(bytes(frame))
        if self.after_batch is not None:
            for reply in self.after_batch():
                self.push(reply)
        await asyncio.sleep(0)

    async def disconnect(self) -> None:
        """Reset the simulated connection flag."""
        self._connected = False
        await asyncio.sleep(0)


class DosingFakeResponder:
    """In-memory counter responder for legacy and modern dosing pumps."""

    def __init__(self, pump_count: int, *, legacy: bool) -> None:
        """Initialize zeroed daily and lifetime counters (0.1 mL units)."""
        self.legacy = legacy
        self.dosed_tenths = [0] * pump_count
        self.lifetime_tenths = [0] * pump_count

    def _counter_frame(self, mode: int, values: Sequence[int]) -> bytes:
        if self.legacy and mode == 0x22:
            padded = list(values[:4]) + [0] * max(0, 4 - len(values))
            body = [
                0x5B,
                0x01,
                0x0A,
                0x00,
                0x01,
                0x22,
                *(byte for value in padded for byte in ((value >> 8) & 0xFF, value & 0xFF)),
            ]
            return bytes([*body, calculate_checksum(body[:11])])
        body = [
            0x5B,
            0x10,
            0x10,
            0x00,
            0x01,
            mode,
            *(byte for value in values for byte in ((value >> 8) & 0xFF, value & 0xFF)),
        ]
        return bytes([*body, calculate_checksum(body)])

    def on_frame(self, frame: bytes) -> Sequence[bytes]:
        """Reply to counter queries, manual doses, and lifetime-total resets."""
        if len(frame) < 7:
            return ()
        cmd, mode, payload = frame[0], frame[5], frame[6:-1]
        if cmd == 0xA5 and mode == 4 and payload == b"\x04":
            return (self._counter_frame(0x1E, self.lifetime_tenths),)
        if cmd == 0xA5 and mode == 4 and payload == b"\x05":
            return (self._counter_frame(0x22, self.dosed_tenths),)
        if cmd == 0xA5 and mode == 27 and len(payload) == 5 and payload[2] in (0, 2):
            channel = payload[0]
            tenths = (payload[3] << 8) | payload[4]
            if 0 <= channel < len(self.dosed_tenths):
                self.lifetime_tenths[channel] += tenths
                if payload[2] != 0 or not self.legacy:
                    self.dosed_tenths[channel] += tenths
            return (
                self._counter_frame(0x1E, self.lifetime_tenths),
                self._counter_frame(0x22, self.dosed_tenths),
            )
        if cmd == 0xA5 and mode == 5 and len(payload) >= 3 and 21 <= payload[0] <= 28 and payload[1:3] == b"\xff\xff":
            channel = payload[0] - 21
            if 0 <= channel < len(self.lifetime_tenths):
                self.lifetime_tenths[channel] = 0
            return (self._counter_frame(0x1E, self.lifetime_tenths),)
        return ()


class FanFakeResponder:
    """In-memory telemetry responder for standalone cooling fans."""

    def __init__(self) -> None:
        """Start with stable demo humidity and temperature readings."""
        self.current_temp_c = 26.5
        self.ambient_temp_c = 24.0
        self.humidity_percent = 55.0

    def telemetry_frame(self) -> bytes:
        """Encode a ``0x5B / 0x25`` fan telemetry notification."""
        humidity = max(0, min(0xFFFF, round(self.humidity_percent * 100)))
        ambient = max(0, min(0xFFFF, round(self.ambient_temp_c * 100)))
        water = max(0, min(0xFFFF, round(self.current_temp_c * 10)))
        return bytes(
            [
                FAN_NOTIFY_HEADER,
                0x01,
                0x0B,
                0x00,
                0x01,
                FAN_NOTIFY_TEMPS_MODE,
                (humidity >> 8) & 0xFF,
                humidity & 0xFF,
                (ambient >> 8) & 0xFF,
                ambient & 0xFF,
                (water >> 8) & 0xFF,
                water & 0xFF,
                0x00,
            ]
        )

    def on_frame(self, frame: bytes) -> Sequence[bytes]:
        """Echo updated water temperature when calibrated."""
        if len(frame) >= 9 and frame[0] == 0x5A and frame[5] == 47:
            self.current_temp_c = frame[6] + frame[7] / 10
            return (self.telemetry_frame(),)
        return ()
