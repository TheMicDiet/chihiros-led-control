"""Dosing-pump family driver."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from bleak.exc import BleakError
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS

from ..models import DeviceModel, DosingPumpSpec
from ..protocol import dosing as commands
from ..protocol.frame import create_command_encoding
from ..protocol.notifications import DosingDailyNotification, DosingTotalsNotification, ParsedNotification
from ..registry import DOSING_PUMP, detect_model
from ..transport import ChihirosTransport, UnsupportedWriteBoundary, WriteBoundary
from .base import STATUS_NOTIFICATION_WAIT, BaseChihirosDevice, DeviceClock

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData

_TEMPLATE_MSG_ID = (0, 0)  # Validate frames before assigning IDs in send order.
_APP_COUNTER_WAIT = 0.7  # My Chihiros 2.8.59 pump confirmModify, 0xa5fe3c and 0xa6aee4.


class ChihirosDosingPump(BaseChihirosDevice):
    """Concrete BLE client for a Chihiros dosing pump."""

    def __init__(
        self,
        ble_device: BLEDevice,
        model: DeviceModel | None = None,
        advertisement_data: AdvertisementData | None = None,
        *,
        transport: ChihirosTransport | None = None,
        clock: DeviceClock | None = None,
    ) -> None:
        """Create a dosing-pump client."""
        detected = detect_model(ble_device.name)
        if isinstance(detected.spec, DosingPumpSpec) and (model is None or detected.spec.dydose_8):
            model = detected  # A generic override must not allow aliased reset selectors on DYDOSE.
        super().__init__(ble_device, model or DOSING_PUMP, advertisement_data, transport=transport, clock=clock)
        self.last_dosing_totals_notification: DosingTotalsNotification | None = None
        self.last_dosing_daily_notification: DosingDailyNotification | None = None
        self._dosed_today_ul: dict[int, int] = {}
        self._mutation_lock = asyncio.Lock()
        self._connection_epoch = 0

    @property
    def uses_dydose_8_protocol(self) -> bool:
        """Return whether the legacy pump behavior applies."""
        spec = self.model.spec
        return isinstance(spec, DosingPumpSpec) and spec.dydose_8

    async def _connection_prelude(self) -> Sequence[bytes]:
        """Track sessions so an automatic programming batch cannot cross a reconnect."""
        self._connection_epoch += 1
        return await super()._connection_prelude()

    def _validate_channel(self, channel: int) -> None:
        spec = self.model.spec
        channel_limit = spec.channel_limit if isinstance(spec, DosingPumpSpec) else commands.DOSING_CHANNEL_MAX
        if not 0 <= channel < channel_limit:
            raise ValueError(f"Channel index must be between 0 and {channel_limit - 1} on this pump")

    def _parse_notification(self, data: bytes | bytearray) -> ParsedNotification | None:
        """Parse dosing counters and, on legacy hardware, the info snapshot."""
        if self.uses_dydose_8_protocol and (info := commands.parse_dydose_info(data)) is not None:
            return info
        return commands.parse_notification(data)

    def _record_notification(self, parsed: ParsedNotification) -> None:
        """Store the last dosing notification and log its values."""
        if isinstance(parsed, DosingTotalsNotification):
            self.last_dosing_totals_notification = parsed
            self._logger.debug(
                "%s: Dosing totals notification received; total_dosed_ul=%s",
                self.name,
                parsed.total_dosed_ul,
            )
        elif isinstance(parsed, DosingDailyNotification):
            self.last_dosing_daily_notification = parsed
            if not self.uses_dydose_8_protocol or commands.is_dydose_daily_frame(parsed.raw):
                self._dosed_today_ul.update(enumerate(parsed.dose_use_in_day_ul))
            self._logger.debug(
                "%s: Dosing daily notification received; dose_use_in_day_ul=%s",
                self.name,
                parsed.dose_use_in_day_ul,
            )

    async def sync_clock(self, timestamp: datetime.datetime | None = None) -> None:
        """Synchronize the pump RTC without racing a dosing mutation."""
        async with self._mutation_lock:
            await super().sync_clock(timestamp)

    async def query_status(self) -> None:
        """Request counters and, on legacy pumps, a fresh schedule mode snapshot."""
        commands_to_send = [
            commands.create_dose_auth_1_command(self.get_next_msg_id()),
            commands.create_dose_auth_2_command(self.get_next_msg_id()),
        ]
        # DYDOSE-8 stores one pending reply selector; let the first query be
        # serviced before sending the next one. The transport keeps the link open.
        if self.uses_dydose_8_protocol:
            commands_to_send.append(commands.create_dydose_info_query(self.get_next_msg_id()))
        batches = commands_to_send if self.uses_dydose_8_protocol else [commands_to_send]
        for batch in batches:
            await self._send_command(batch, 3, notification_wait=STATUS_NOTIFICATION_WAIT)

    async def dose_ml(self, pump_idx: int, volume_ml: float, *, extra: bool = False) -> bytes:
        """Trigger an immediate manual dose on one pump channel.

        Defaults to ``extra=False`` (subtype ``0x00``) to match My Chihiros'
        ``tempDosing(vol)`` manual-dose flow; pass ``extra=True`` (subtype
        ``0x02``) to also accumulate into today's counter like ``startWork``.
        Returns the exact ``tempDosingCode`` frame that was sent — the app
        broadcasts this frame verbatim to every connected device when a
        stirrer slave is linked (DOSING_CONTROL.md §5, 0xa62d78).
        """
        self._validate_channel(pump_idx)
        auth_1 = commands.create_dose_auth_1_command(self.get_next_msg_id())
        auth_2 = commands.create_dose_auth_2_command(self.get_next_msg_id())
        manual_dose_frame = commands.create_manual_dose_command(
            self.get_next_msg_id(), pump_idx, volume_ml, extra=extra
        )
        commands_to_send = [auth_1, auth_2, manual_dose_frame]
        # A disconnect after the final write is ambiguous: the pump may already
        # have accepted the dose. Never replay this non-idempotent transaction.
        await self._send_mutation(commands_to_send, retry=1)
        return bytes(manual_dose_frame)

    async def query_dosed_totals(self) -> None:
        """Request the lifetime-totals readout (app's ``getDosedFromDevice``).

        The reply lands in :attr:`last_dosing_totals_notification` as a
        ``0x5B``/``0x1E`` uplink frame (the app's ``dosing_state_widget``
        compares the smi immediates ``#0x3c`` = ``0x1E``).
        """
        cmd = commands.create_dose_auth_1_command(self.get_next_msg_id())
        await self._send_command(cmd, 3, notification_wait=STATUS_NOTIFICATION_WAIT)

    async def query_dosed_today(self) -> None:
        """Request the dosed-today readout (app's ``getDosedInDayFromDevice``).

        The reply lands in :attr:`last_dosing_daily_notification` as a
        ``0x5B``/``0x22`` uplink frame (the ``#0x44`` smi immediate).
        """
        await self._query_today(STATUS_NOTIFICATION_WAIT)

    async def _query_today(self, wait: float) -> None:
        cmd = commands.create_dose_auth_2_command(self.get_next_msg_id())
        await self._send_command(cmd, notification_wait=wait)

    async def apply_dosing_settings(
        self,
        channel: int,
        dose_per_day_ml: float | None,
        frequency: int = 127,
        *,
        is_first_setting: bool | None = None,
    ) -> None:
        """Write ``dosingSet`` only, using the same counter policy as bulk programming.

        ``frequency`` is the wire weekday mask (127 = every day). A ``None``
        volume sends the null-volume sentinel, not a slot-only write. Supply
        ``is_first_setting`` explicitly to bypass the counter query.
        """
        self._validate_channel(channel)
        await self._program_daily(channel, dose_per_day_ml, frequency, is_first_setting)

    async def set_channel_active(
        self, channel: int, *, active: bool, compensate: bool, on_submit: Callable[[], None] | None = None
    ) -> None:
        """Set channel state; on DYDOSE-8 disabling clears the schedule slots."""
        self._validate_channel(channel)
        if active and self.uses_dydose_8_protocol:
            raise ValueError("DYDOSE cannot enable a channel without reprogramming its schedule")
        cmd = commands.create_dosing_active_compensation_command(
            self.get_next_msg_id(), channel, active=active, compensate=compensate
        )
        await self._send_mutation(cmd, on_submit=on_submit)

    async def program_channel(
        self,
        channel: int,
        *,
        active: bool,
        compensate: bool | None = None,
        dose_per_day_ml: float | None = None,
        frequency: int | None = None,
        is_first_setting: bool | None = None,
        mode: commands.DosingMode | None = None,
        points: Sequence[commands.DosingWorkPoint] = (),
        on_submit: Callable[[], None] | None = None,
    ) -> bool | None:
        """Program one channel and return the first-setting flag actually sent.

        Without a daily volume, skip ``dosingSet`` and its counter read, and
        return ``None``. Otherwise, query today's counter unless the flag is
        explicit. Like the app, wait 700 ms and use the channel's last counter
        (initially zero) even if no reply arrives. Automatic programming batches
        are not replayed on failure.
        ``mode=None`` skips slots. DYDOSE-8 also skips slots for inactive
        channels and preserves them on an active daily-settings-only write.
        Specify compensation whenever the activation frame is written.
        ``on_submit`` runs before the first programming frame, not during the
        counter query or connection setup.
        """
        self._validate_channel(channel)
        state = self._program_state_frames(channel, active=active, compensate=compensate, mode=mode)
        slots = self._program_slot_frames(channel, active, mode, points)
        if dose_per_day_ml is not None:
            repeat = 127 if frequency is None else frequency
            return await self._program_daily(
                channel, dose_per_day_ml, repeat, is_first_setting, state, slots, on_submit
            )
        if frequency is not None:
            raise ValueError("A weekday frequency requires a daily volume")
        if is_first_setting is not None:
            raise ValueError("first_setting requires a daily volume")
        if not (frames := state + slots):
            raise ValueError("DYDOSE requires schedule points to enable a channel, or daily volume to update settings")
        async with self._mutation_lock:
            await self._send_command(self._sequence_program(frames), 3, boundary=self._program_boundary(on_submit))
        return None

    async def _program_daily(
        self,
        channel: int,
        volume_ml: float | None,
        frequency: int,
        first_setting: bool | None,
        state: Sequence[bytearray] = (),
        slots: Sequence[bytearray] = (),
        on_submit: Callable[[], None] | None = None,
    ) -> bool:
        make_daily = partial(commands.create_dosing_set_command, _TEMPLATE_MSG_ID, channel, volume_ml, frequency)
        daily = make_daily(is_first_setting=bool(first_setting))  # Validate before I/O.
        query_epoch = None
        async with self._mutation_lock:
            if first_setting is None:
                await self._query_today(_APP_COUNTER_WAIT)
                query_epoch = self._connection_epoch
                first_setting = self._dosed_today_ul.get(channel, 0) == 0
                if first_setting:
                    daily = make_daily(is_first_setting=True)
            frames = self._sequence_program([*state, daily, *slots])
            if query_epoch is None:
                await self._send_command(frames, boundary=self._program_boundary(on_submit))
            else:
                await self._write_automatic_program(frames, query_epoch, on_submit)
        return first_setting

    def _sequence_program(self, frames: Sequence[bytearray]) -> list[bytearray]:
        """Assign message IDs in wire order to the validated programming frames."""
        return [
            create_command_encoding(frame[0], frame[5], self.get_next_msg_id(), list(frame[6:-1])) for frame in frames
        ]

    async def _write_automatic_program(
        self, frames: list[bytearray], query_epoch: int, on_submit: Callable[[], None] | None
    ) -> None:
        submitted = False

        def before_write() -> None:
            nonlocal submitted
            if query_epoch != self._connection_epoch:
                raise BleakError("Pump reconnected after querying today's counter; retry programming")
            submitted = True
            if on_submit is not None:
                on_submit()

        try:
            await self._send_command(frames, retry=1, boundary=WriteBoundary(0, before_write, self._connection_prelude))
        except (*BLEAK_RETRY_EXCEPTIONS, asyncio.CancelledError, UnsupportedWriteBoundary) as ex:
            self._report_programming_failure(ex, submitted=submitted)
            raise

    def _report_programming_failure(self, failure: BaseException, *, submitted: bool) -> None:
        if isinstance(failure, UnsupportedWriteBoundary):
            raise ValueError(
                "Transport cannot guard automatic programming; specify first_setting explicitly"
            ) from failure
        if not submitted:
            return
        message = "Pump channel may be partially programmed"
        if isinstance(failure, asyncio.CancelledError):
            self._logger.warning("%s: %s (cancelled after write submission)", self.name, message)
            return
        raise BleakError(f"{message}: {failure}") from failure

    def _program_boundary(self, on_submit: Callable[[], None] | None) -> WriteBoundary | None:
        return None if on_submit is None else WriteBoundary(0, on_submit, self._connection_prelude)

    async def _send_mutation(
        self, command: list[bytearray] | bytearray, retry: int = 3, *, on_submit: Callable[[], None] | None = None
    ) -> None:
        """Exclude local mutations during another operation's counter read and programming."""
        async with self._mutation_lock:
            await self._send_command(command, retry, boundary=self._program_boundary(on_submit))

    def _program_state_frames(
        self, channel: int, *, active: bool, compensate: bool | None, mode: commands.DosingMode | None
    ) -> list[bytearray]:
        if self.uses_dydose_8_protocol and active and mode is None:
            if compensate is not None:
                raise ValueError("DYDOSE cannot update interrupt compensation without reprogramming its schedule")
            return []  # A daily-settings-only write must not clear the existing slots.
        if compensate is None:
            raise ValueError("Specify interrupt compensation explicitly when programming channel activation")
        return [
            commands.create_dosing_active_compensation_command(
                _TEMPLATE_MSG_ID, channel, active=active, compensate=compensate
            )
        ]

    def _program_slot_frames(
        self, channel: int, active: bool, mode: commands.DosingMode | None, points: Sequence[commands.DosingWorkPoint]
    ) -> list[bytearray]:
        if mode is None:
            return []
        frames = self._schedule_frames(channel, mode, points, _TEMPLATE_MSG_ID)
        return [] if self.uses_dydose_8_protocol and not active else frames

    def _schedule_frames(
        self,
        channel: int,
        mode: commands.DosingMode,
        points: Sequence[commands.DosingWorkPoint],
        msg_id: commands.MessageIdSource | None = None,
    ) -> list[bytearray]:
        if self.uses_dydose_8_protocol:
            commands.validate_dydose_schedule(mode, points)
        return commands.create_dosing_schedule_command(msg_id or self.get_next_msg_id, channel, mode, points)

    async def set_schedule(
        self,
        channel: int,
        mode: commands.DosingMode,
        points: Sequence[commands.DosingWorkPoint],
        *,
        compensate: bool | None = None,
    ) -> None:
        """Replace one channel's schedule with the given work points.

        DYDOSE-8 requires an activation frame first; specify compensation for it.
        Other pumps replace just the slots without touching activation settings.
        """
        self._validate_channel(channel)
        cmds: list[bytearray] = []
        if self.uses_dydose_8_protocol:
            if compensate is None:
                raise ValueError("Specify interrupt compensation explicitly when replacing a DYDOSE schedule")
            cmds.append(
                commands.create_dosing_active_compensation_command(
                    self.get_next_msg_id(), channel, active=True, compensate=compensate
                )
            )
        cmds.extend(self._schedule_frames(channel, mode, points))
        await self._send_mutation(cmds)

    async def reset_channel(self, channel: int, *, on_submit: Callable[[], None] | None = None) -> bytes:
        """Reset one channel's programming (app's ``resetDosingChannel``).

        Returns the exact frame sent — the app broadcasts it verbatim to
        linked stirrers (DOSING_CONTROL.md §5, 0x927588).
        """
        self._validate_channel(channel)
        cmd = commands.create_reset_dosing_channel_command(self.get_next_msg_id(), channel)
        await self._send_mutation(cmd, on_submit=on_submit)
        return bytes(cmd)

    async def send_frame(self, frame: bytes | bytearray) -> None:
        """Send a pre-built frame verbatim (master/slave broadcast replay).

        The vendor app delivers one ``DataSendEvent``'s frames — byte for
        byte, including message id and checksum — to every connected device
        when a stirrer slave is linked (DOSING_CONTROL.md §5). This is the
        equivalent primitive for replaying such a frame onto another device.

        Opaque frames may trigger physical dosing. Attempt once because a
        failed write can already have been accepted by the device.
        """
        await self._send_mutation(bytearray(frame), 1)

    async def reset_total_dosed(self, channel: int) -> None:
        """Zero one channel's lifetime dosed counter (app's ``resetTotalDosing``)."""
        self._validate_channel(channel)
        cmd = commands.create_reset_total_dosing_command(self.get_next_msg_id(), channel)
        await self._send_mutation(cmd)

    async def calibrate_channel(
        self,
        channel: int,
        *,
        seconds: int | None = None,
        volume_ml: float | None = None,
    ) -> bytes:
        """Run a channel calibration (app's ``dosingCalibrate``).

        Either ``seconds`` (run the pump for a timed test dose) or
        ``volume_ml`` (record the measured volume of a previous test run) must
        be given; the app's wizard sends both variants. Returns the exact
        frame sent — while a stirrer slave is linked the app broadcasts it
        verbatim (DOSING_CONTROL.md §5; the device-null routing is verified
        in ``DosingPumpInfo.calibration`` @ 0xa6922c).
        """
        self._validate_channel(channel)
        if seconds is None and volume_ml is None:
            raise ValueError("Calibration needs either seconds or volume_ml")
        if seconds is not None and volume_ml is not None:
            raise ValueError("Specify either seconds or volume_ml, not both")
        if self.uses_dydose_8_protocol and seconds not in (None, 5):
            raise ValueError("DYDOSE calibration only supports a fixed 5-second run")
        cmd = commands.create_dosing_calibrate_command(self.get_next_msg_id(), channel, seconds, volume_ml)
        # A disconnect after the timed-run frame is ambiguous: the pump may
        # already be running the dose. Never replay it (same rule as
        # ``dose_ml``). Recording a measured volume is idempotent, so it keeps
        # the normal retry budget.
        retry = 1 if seconds is not None else 3
        await self._send_mutation(cmd, retry)
        return bytes(cmd)

    async def set_dose_delay(self, enabled: bool) -> None:
        """Toggle the device-level dose delay flag (app's ``setDosingDelay``)."""
        cmd = commands.create_set_dosing_delay_command(self.get_next_msg_id(), enabled)
        await self._send_mutation(cmd)

    async def set_channel_color(self, channel: int, color: int) -> None:
        """Set one channel's indicator color index on DYTDOSE pumps (``0xA5, 59``)."""
        if self.uses_dydose_8_protocol:
            raise ValueError("Channel color is not supported on legacy DYDOSE pumps")
        self._validate_channel(channel)
        cmd = commands.create_dosing_channel_color_command(self.get_next_msg_id(), channel, color)
        await self._send_mutation(cmd)


__all__ = ["ChihirosDosingPump"]
