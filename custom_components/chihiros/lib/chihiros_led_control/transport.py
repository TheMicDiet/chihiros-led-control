"""BLE transport boundary shared by family device drivers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from functools import partial
from inspect import isawaitable
from typing import TYPE_CHECKING, Any, Protocol

import bleak_retry_connector
from bleak.exc import BleakDBusError
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS as BLEAK_EXCEPTIONS
from bleak_retry_connector import (
    BleakError,
    BleakNotFoundError,
    establish_connection,
)

from .const import HM10_RX_CHAR_UUID, UART_RX_CHAR_UUID, UART_TX_CHAR_UUID
from .exceptions import CharacteristicMissingError

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData
    from bleak.backends.service import BleakGATTCharacteristic, BleakGATTServiceCollection
    from bleak_retry_connector import BleakClientWithServiceCache

BLEAK_BACKOFF_TIME = 0.25
DISCONNECT_DELAY = 120
BATCH_WRITE_DELAY = 0.03

RawNotificationCallback = Callable[[object, bytearray], None]
PreludeResult = Sequence[bytes] | Awaitable[Sequence[bytes]]
PreludeCallback = Callable[[], PreludeResult]


@dataclass(frozen=True, slots=True)
class WriteBoundary:
    """Configure connection setup and the write boundary for one batch.

    ``attempt_prefix``, when set, produces one frame immediately before its
    write on every attempt, after connection setup. It is not included in
    ``index``; ``before_write`` runs immediately before the indexed batch frame.
    The prefix uses the batch's inter-frame delay and may be the only frame.
    """

    index: int
    before_write: Callable[[], None]
    prelude: PreludeCallback
    write_delay: float | None = None
    attempt_prefix: Callable[[], bytes] | None = None


class UnsupportedWriteBoundary(TypeError):
    """A custom transport does not implement the write-boundary extension."""


class ChihirosTransport(Protocol):
    """Transport contract consumed by device drivers.

    Drivers provide raw notification and lazy-prelude callbacks once they have
    selected a profile.  The transport knows only how to establish a session,
    write encoded frame batches, and deliver bytes back to the driver.
    """

    async def send(
        self,
        frames: Sequence[bytes],
        *,
        attempts: int,
        notification_wait: float,
    ) -> None:
        """Send an encoded frame batch."""

    async def disconnect(self) -> None:
        """Disconnect the current transport session."""

    def update_device(self, ble_device: BLEDevice, advertisement_data: AdvertisementData | None) -> None:
        """Update the transport's current BLE identity."""

    def set_callbacks(
        self,
        *,
        notification_callback: RawNotificationCallback,
        prelude_callback: PreludeCallback,
    ) -> None:
        """Set raw notification and lazy connection-prelude callbacks."""


class ScheduleTransport(ChihirosTransport, Protocol):
    """Optional transport extension for observing write attempts."""

    async def send(
        self, frames: Sequence[bytes], *, attempts: int, notification_wait: float, boundary: WriteBoundary | None = None
    ) -> None:
        """Honor the per-batch prelude and notify synchronously before the specified GATT write."""


def pair_notify_characteristic(
    services: BleakGATTServiceCollection, write_char: BleakGATTCharacteristic | None
) -> BleakGATTCharacteristic | None:
    """Return the notify characteristic paired with the resolved write endpoint."""
    if write_char is None:
        return None
    if write_char.uuid.lower() == UART_RX_CHAR_UUID.lower():
        notify_char = services.get_characteristic(UART_TX_CHAR_UUID)
        return notify_char if notify_char is not None and "notify" in notify_char.properties else None
    if write_char.uuid.lower() == HM10_RX_CHAR_UUID.lower() and "notify" in write_char.properties:
        return write_char
    return None


async def finish_shielded_cleanup[T](coro: Coroutine[Any, Any, T]) -> tuple[T, bool]:
    """Run ``coro`` to completion even if cancelled, returning ``(result, was_cancelled)``."""
    cleanup = asyncio.create_task(coro)
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
    return cleanup.result(), cancelled


class BleTransport:
    """Production BLE transport owning connection and write lifecycle."""

    def __init__(
        self,
        ble_device: BLEDevice,
        advertisement_data: AdvertisementData | None = None,
        *,
        notification_callback: RawNotificationCallback | None = None,
        prelude_callback: PreludeCallback | None = None,
        logger: logging.Logger | None = None,
        idle_disconnect_delay: float = DISCONNECT_DELAY,
        realtime: bool = True,
    ) -> None:
        """Create a transport for one BLE identity."""
        self.ble_device = ble_device
        self.advertisement_data = advertisement_data
        self.realtime = realtime
        self._logger = logger or logging.getLogger(self._log_name())
        self._notification_callback = notification_callback
        self._prelude_callback = prelude_callback
        self._active_boundary: WriteBoundary | None = None  # scoped by the operation lock
        self._client: BleakClientWithServiceCache | None = None
        self._read_char: BleakGATTCharacteristic | None = None
        self._write_char: BleakGATTCharacteristic | None = None
        self._write_with_response = False
        self._connect_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()
        self._unexpected_disconnect = asyncio.Event()
        self._expected_disconnect = False
        self._idle_disconnect_delay = idle_disconnect_delay
        self._disconnect_timer: asyncio.TimerHandle | None = None
        self._disconnect_timer_generation = 0
        self._disconnect_task: asyncio.Task[None] | None = None
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def _log_name(self) -> str:
        """Return a stable logger name for the current BLE identity."""
        address = getattr(self.ble_device, "address", "unknown")
        return str(address).replace(":", "-")

    @property
    def name(self) -> str:
        """Return the latest advertised device name or address."""
        name = getattr(self.ble_device, "name", None)
        return name or getattr(self.ble_device, "address", "unknown")

    @property
    def rssi(self) -> int | None:
        """Return the latest advertisement RSSI."""
        return self.advertisement_data.rssi if self.advertisement_data is not None else None

    @property
    def is_connected(self) -> bool:
        """Return whether an active BLE client exists."""
        return bool(self._client and self._client.is_connected)

    @property
    def batch_write_delay(self) -> float:
        """Return the pacing interval between frames in one batch."""
        return BATCH_WRITE_DELAY if self.realtime else 0

    def _batch_delay(self, boundary: WriteBoundary | None) -> float:
        """Return the pacing interval for this batch."""
        if not self.realtime:
            return 0
        if boundary is not None and boundary.write_delay is not None:
            return boundary.write_delay
        return self.batch_write_delay

    async def wait(self, delay: float) -> None:
        """Wait for hardware pacing or notifications, yielding once when non-realtime."""
        if delay <= 0:
            return
        await asyncio.sleep(delay if self.realtime else 0)

    async def _sleep_batch_delay(self, boundary: WriteBoundary | None) -> None:
        """Sleep between frames when hardware pacing is enabled."""
        if delay := self._batch_delay(boundary):
            await asyncio.sleep(delay)

    def set_callbacks(
        self,
        *,
        notification_callback: RawNotificationCallback,
        prelude_callback: PreludeCallback,
    ) -> None:
        """Set callbacks without making the transport depend on a driver."""
        self._notification_callback = notification_callback
        self._prelude_callback = prelude_callback

    def update_device(self, ble_device: BLEDevice, advertisement_data: AdvertisementData | None) -> None:
        """Update the BLE identity used by future connection attempts."""
        self.ble_device = ble_device
        self.advertisement_data = advertisement_data

    async def send(
        self,
        frames: Sequence[bytes],
        *,
        attempts: int,
        notification_wait: float,
        boundary: WriteBoundary | None = None,
    ) -> None:
        """Send one batch, optionally observing a specific write (never prelude or connection I/O)."""
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        commands_to_send = [bytes(frame) for frame in frames]
        if not commands_to_send and (boundary is None or boundary.attempt_prefix is None):
            return
        if self._operation_lock.locked():
            self._logger.debug("%s: Operation already in progress, waiting; RSSI: %s", self.name, self.rssi)
        async with self._operation_lock:
            self._active_boundary = boundary
            try:
                await self._send_attempts(commands_to_send, attempts, notification_wait)
            finally:
                self._active_boundary = None

    async def _send_attempts(self, frames: Sequence[bytes], attempts: int, notification_wait: float) -> None:
        """Run transaction attempts while retaining the operation lock."""
        for attempt in range(1, attempts + 1):
            if await self._send_attempt(frames, attempt, attempts, notification_wait):
                return

    async def _send_attempt(
        self,
        frames: Sequence[bytes],
        attempt: int,
        attempts: int,
        notification_wait: float,
    ) -> bool:
        """Run one transaction attempt and report whether it succeeded."""
        try:
            await self._send_transaction(frames, notification_wait)
        except BLEAK_EXCEPTIONS as ex:
            await self._execute_disconnect()
            self._handle_send_failure(ex, attempt, attempts)
            await self._wait_before_retry(ex)
            return False
        except BaseException:
            await self._execute_disconnect()
            raise
        self._schedule_disconnect_timer()
        return True

    async def _wait_before_retry(self, ex: Exception) -> None:
        """Apply the vendor backoff only for retryable DBus failures."""
        if isinstance(ex, BleakDBusError):
            await self.wait(BLEAK_BACKOFF_TIME)

    async def _send_transaction(self, frames: Sequence[bytes], notification_wait: float) -> None:
        """Write one complete frame batch over the current connection."""
        await self._ensure_connected()
        await self._write_frames(frames, self._active_boundary)
        if notification_wait:
            await self.wait(notification_wait)

    def _handle_send_failure(self, ex: Exception, attempt: int, attempts: int) -> None:
        """Log one failed communication attempt and re-raise on exhaustion."""
        if isinstance(ex, BleakNotFoundError):
            self._logger.error("%s: device not found or poor RSSI: %s", self.name, self.rssi, exc_info=True)
        self._logger.debug(
            "%s: communication attempt %s/%s failed: %s", self.name, attempt, attempts, ex, exc_info=True
        )
        if attempt == attempts:
            raise ex

    async def _ensure_connected(self) -> None:
        """Ensure a configured BLE connection exists."""
        self._cancel_disconnect_timer()
        if self.is_connected:
            return
        if self._connect_lock.locked():
            self._logger.debug("%s: Connection already in progress, waiting; RSSI: %s", self.name, self.rssi)
        async with self._connect_lock:
            if self.is_connected:
                return
            await self._establish_connection()

    async def _establish_connection(self) -> None:
        """Establish and configure one BLE session."""
        self._logger.debug("%s: Connecting; RSSI: %s", self.name, self.rssi)
        self._client = None
        self._read_char = None
        self._write_char = None
        self._expected_disconnect = False
        self._unexpected_disconnect.clear()
        client = await self._establish_ble_client()
        self._logger.debug("%s: Connected; RSSI: %s", self.name, self.rssi)
        try:
            await self._configure_client(client)
        except (Exception, asyncio.CancelledError):
            await self._abort_connection(client)
            raise

    async def _establish_ble_client(self) -> BleakClientWithServiceCache:
        """Open one BLE connection using the retry connector."""
        return await establish_connection(
            bleak_retry_connector.BleakClientWithServiceCache,
            self.ble_device,
            self.name,
            self._disconnected,
            use_services_cache=True,
            ble_device_callback=lambda: self.ble_device,
        )

    async def _configure_client(self, client: BleakClientWithServiceCache) -> None:
        """Resolve endpoints, subscribe to notifications, and lazily send prelude."""
        if not self._resolve_characteristics(client.services):
            raise CharacteristicMissingError("Write characteristic missing")
        self._client = client
        await self._subscribe_client(client)
        await self._send_prelude()

    async def _subscribe_client(self, client: BleakClientWithServiceCache) -> None:
        """Subscribe to notifications when a paired endpoint is available."""
        if self._read_char is not None:
            self._logger.debug("%s: Subscribe to notifications; RSSI: %s", self.name, self.rssi)
            await client.start_notify(self._read_char, partial(self._notification_handler, client))
        else:
            self._logger.warning(
                "%s: No notify characteristic (FFE1/6e400003) found; "
                "running fire-and-forget without state notifications; RSSI: %s",
                self.name,
                self.rssi,
            )

    async def _send_prelude(self) -> None:
        """Run the connection prelude, if configured."""
        callback = self._active_boundary.prelude if self._active_boundary is not None else self._prelude_callback
        if callback is None:
            return
        prelude = callback()
        if isawaitable(prelude):
            prelude = await prelude
        await self._write_frames(prelude)
        if prelude:
            await self._sleep_batch_delay(self._active_boundary)

    async def _abort_connection(self, client: BleakClientWithServiceCache) -> None:
        """Tear down partial connection state after failed setup."""
        read_char = self._read_char
        self._client = None
        self._read_char = None
        self._write_char = None
        self._cancel_disconnect_timer()
        await self._disconnect_client(client, read_char)

    def _resolve_characteristics(self, services: BleakGATTServiceCollection) -> bool:
        """Resolve write and paired notify characteristics by UUID."""
        self._write_char = services.get_characteristic(HM10_RX_CHAR_UUID) or services.get_characteristic(
            UART_RX_CHAR_UUID
        )
        self._write_with_response = self._write_char is not None and "write" in self._write_char.properties
        self._read_char = pair_notify_characteristic(services, self._write_char)
        return self._write_char is not None

    def _notification_handler(self, client: BleakClientWithServiceCache, sender: object, data: bytearray) -> None:
        """Forward raw notifications from the active session only."""
        if client is not self._client or self._notification_callback is None:
            return
        try:
            self._notification_callback(sender, data)
        except Exception:
            self._logger.exception("Raw notification callback failed for %s", self.name)

    def _disconnected(self, client: BleakClientWithServiceCache) -> None:
        """Handle expected and unexpected physical disconnects."""
        if client is not self._client:
            self._logger.debug("%s: Disconnected from device; RSSI: %s", self.name, self.rssi)
            return
        self._cancel_disconnect_timer()
        self._client = None
        self._read_char = None
        self._write_char = None
        if self._expected_disconnect:
            self._logger.debug("%s: Disconnected from device; RSSI: %s", self.name, self.rssi)
            return
        self._logger.warning("%s: Device unexpectedly disconnected; RSSI: %s", self.name, self.rssi)
        self._unexpected_disconnect.set()

    async def _write_frames(self, frames: Sequence[bytes], boundary: WriteBoundary | None = None) -> None:
        """Write an encoded frame batch with vendor pacing."""
        client = self._client
        if client is None:
            raise BleakError("Device is not connected")
        write_char = self._write_char
        if write_char is None:
            raise CharacteristicMissingError("Write characteristic missing")
        await self._write_attempt_prefix(client, write_char, boundary, followed_by_frames=bool(frames))
        for index, frame in enumerate(frames):
            self._prepare_write(index, boundary)
            await self._write_frame(client, write_char, frame)
            if index < len(frames) - 1:
                await self._sleep_batch_delay(boundary)

    async def _write_attempt_prefix(
        self,
        client: BleakClientWithServiceCache,
        write_char: BleakGATTCharacteristic,
        boundary: WriteBoundary | None,
        *,
        followed_by_frames: bool,
    ) -> None:
        """Generate the optional prefix at the point it goes on the wire."""
        if boundary is None or boundary.attempt_prefix is None:
            return
        self._prepare_write(0, None)
        await self._write_frame(client, write_char, boundary.attempt_prefix())
        if followed_by_frames:
            await self._sleep_batch_delay(boundary)

    def _prepare_write(self, index: int, boundary: WriteBoundary | None) -> None:
        """After local checks, mark the frame as possibly accepted before awaiting GATT."""
        if self._unexpected_disconnect.is_set():
            raise BleakError("Device unexpectedly disconnected during command batch")
        if boundary is not None and index == boundary.index:
            boundary.before_write()

    async def _write_frame(
        self,
        client: BleakClientWithServiceCache,
        write_char: BleakGATTCharacteristic,
        frame: bytes,
    ) -> None:
        """Await acknowledged writes when supported, preserving legacy no-response endpoints."""
        await client.write_gatt_char(write_char, frame, response=self._write_with_response)
        if self._unexpected_disconnect.is_set():
            raise BleakError("Device unexpectedly disconnected during command batch")

    def _cancel_disconnect_timer(self) -> None:
        """Cancel an idle disconnect and invalidate its callback."""
        self._disconnect_timer_generation += 1
        if self._disconnect_timer is not None:
            self._disconnect_timer.cancel()
            self._disconnect_timer = None

    def _schedule_disconnect_timer(self) -> None:
        """Disconnect the current client after the idle timeout."""
        self._cancel_disconnect_timer()
        client = self._client
        if client is None or not client.is_connected:
            return
        generation = self._disconnect_timer_generation
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._disconnect_timer = loop.call_later(
            self._idle_disconnect_delay,
            self._disconnect_after_timeout,
            generation,
            client,
        )

    def _disconnect_after_timeout(self, generation: int, client: BleakClientWithServiceCache) -> None:
        """Start idle disconnect work from the event-loop timer callback."""
        if generation != self._disconnect_timer_generation:
            return
        self._disconnect_timer = None
        if self._loop is None:
            return
        task = self._loop.create_task(self._execute_timed_disconnect(generation, client))
        self._disconnect_task = task
        task.add_done_callback(self._clear_disconnect_task)

    def _clear_disconnect_task(self, task: asyncio.Task[None]) -> None:
        """Drop our reference once an idle disconnect task finishes."""
        if self._disconnect_task is task:
            self._disconnect_task = None

    def _cancel_disconnect_task(self) -> None:
        """Cancel a pending idle disconnect task unless called from inside it."""
        task = self._disconnect_task
        if task is None or task.done() or task is asyncio.current_task():
            return
        task.cancel()
        self._disconnect_task = None

    async def _execute_timed_disconnect(self, generation: int, client: BleakClientWithServiceCache) -> None:
        """Disconnect only when no newer operation refreshed the deadline."""
        async with self._operation_lock:
            if generation != self._disconnect_timer_generation or client is not self._client:
                return
            self._logger.debug("%s: Disconnecting after timeout of %s seconds", self.name, self._idle_disconnect_delay)
            await self._execute_disconnect()

    async def disconnect(self) -> None:
        """Disconnect from the device."""
        self._logger.debug("%s: Disconnecting", self.name)
        async with self._operation_lock:
            await self._execute_disconnect()

    async def _execute_disconnect(self) -> None:
        """Disconnect the active session while holding the connection lock."""
        async with self._connect_lock:
            read_char = self._read_char
            client = self._client
            self._cancel_disconnect_timer()
            self._cancel_disconnect_task()
            self._expected_disconnect = True
            self._client = None
            self._read_char = None
            self._write_char = None
            if client is not None:
                await self._disconnect_client(client, read_char)

    async def _disconnect_client(
        self,
        client: BleakClientWithServiceCache,
        read_char: BleakGATTCharacteristic | None,
    ) -> None:
        """Disconnect one BLE client without taking the connection lock."""
        if not client.is_connected:
            return
        try:
            if read_char is not None:
                try:
                    await client.stop_notify(read_char)
                except BLEAK_EXCEPTIONS:
                    self._logger.debug("%s: Failed to stop notifications", self.name, exc_info=True)
        finally:
            await self._finish_client_disconnect(client)

    async def _finish_client_disconnect(self, client: BleakClientWithServiceCache) -> None:
        """Finish releasing the connection before propagating cancellation."""
        _, cancelled = await finish_shielded_cleanup(self._disconnect_ble_client(client))
        if cancelled:
            raise asyncio.CancelledError

    async def _disconnect_ble_client(self, client: BleakClientWithServiceCache) -> None:
        """Release the physical client, logging ordinary BLE teardown failures."""
        try:
            await client.disconnect()
        except BLEAK_EXCEPTIONS:
            self._logger.debug("%s: Failed to disconnect", self.name, exc_info=True)


__all__ = [
    "BATCH_WRITE_DELAY",
    "BleTransport",
    "ChihirosTransport",
    "ScheduleTransport",
    "UnsupportedWriteBoundary",
    "WriteBoundary",
    "PreludeCallback",
    "RawNotificationCallback",
    "finish_shielded_cleanup",
    "pair_notify_characteristic",
    "PreludeResult",
]
