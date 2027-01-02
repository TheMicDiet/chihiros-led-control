"""Heater family driver."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Sequence
from typing import TYPE_CHECKING

from bleak.exc import BleakDBusError
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS

from ..models import DeviceModel
from ..protocol import heater as commands
from ..protocol.notifications import (
    HeaterPowerNotification,
    HeaterStatusNotification,
    HeaterTemperatureNotification,
    ParsedNotification,
)
from ..registry import HEATER
from ..transport import BATCH_WRITE_DELAY, BLEAK_BACKOFF_TIME, ChihirosTransport, WriteBoundary
from .base import COMMAND_NOTIFICATION_WAIT, DEFAULT_ATTEMPTS, STATUS_NOTIFICATION_WAIT, BaseChihirosDevice, DeviceClock

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData

# The app waits 300 ms after deleting the scenes before writing new ones.
HEATER_SCENE_RESET_DELAY = 0.3


class HeaterSettingsUnknownError(ValueError):
    """A shared heater frame needs settings that are not known."""


_HEATER_SETTINGS_UNKNOWN = (
    "Heater target temperature and power are not both known; set both using set_state or set_manual_state first"
)


def _temperature_tenths(temperature_c: float) -> int:
    """Use the same tenths-of-a-degree resolution as the heater."""
    whole, hundredths = commands.split_heater_temperature(temperature_c)
    return whole * 10 + hundredths // 10


class ChihirosHeater(BaseChihirosDevice):
    """Concrete BLE client for a Chihiros heater."""

    def __init__(
        self,
        ble_device: BLEDevice,
        model: DeviceModel = HEATER,
        advertisement_data: AdvertisementData | None = None,
        *,
        transport: ChihirosTransport | None = None,
        clock: DeviceClock | None = None,
    ) -> None:
        """Create a heater client."""
        super().__init__(ble_device, model, advertisement_data, transport=transport, clock=clock)
        self._state_lock = asyncio.Lock()
        self._setting_temperature: float | None = None
        self._power_watts: int | None = None
        self._power_notification_sequence = 0
        self._protector_temperature: float | None = None
        self._automatic_power = False
        self._celsius = True
        self._backlight: bool | None = True
        self._backlight_schedule: commands.HeaterBacklightSchedule | None = None
        self.last_heater_temperature_notification: HeaterTemperatureNotification | None = None
        self.last_heater_power_notification: HeaterPowerNotification | None = None
        self.last_heater_status_notification: HeaterStatusNotification | None = None

    def _parse_notification(self, data: bytes | bytearray) -> ParsedNotification | None:
        """Parse heater measurement, configured-power and status notifications."""
        return commands.parse_notification(data)

    def _record_notification(self, parsed: ParsedNotification) -> None:
        """Record measurements without overwriting the write-only target temperature."""
        super()._record_notification(parsed)
        if isinstance(parsed, HeaterTemperatureNotification):
            self.last_heater_temperature_notification = parsed
        elif isinstance(parsed, HeaterPowerNotification):
            self.last_heater_power_notification = parsed
            self._power_watts = parsed.power_watts
            self._power_notification_sequence += 1
        elif isinstance(parsed, HeaterStatusNotification):
            self.last_heater_status_notification = parsed

    @property
    def setting_temperature_celsius(self) -> float | None:
        """Return the last known target temperature."""
        return self._setting_temperature

    @property
    def current_temperature_celsius(self) -> float | None:
        """Return the measured temperature of the last temperature frame, if any."""
        notification = self.last_heater_temperature_notification
        return notification.current_temperature_celsius if notification else None

    @property
    def measured_power_watts(self) -> int | None:
        """Return measured power from the last periodic measurement, if any."""
        notification = self.last_heater_temperature_notification
        return notification.measured_power_watts if notification else None

    @property
    def heating_time_seconds(self) -> int | None:
        """Return lifetime heating time from the last configured-power frame."""
        notification = self.last_heater_power_notification
        return notification.heating_time_seconds if notification else None

    @property
    def power_watts(self) -> int | None:
        """Return configured power, updated by writes and device readback."""
        return self._power_watts

    @property
    def protector_temperature_celsius(self) -> float | None:
        """Return the last commanded protection temperature, if known."""
        return self._protector_temperature

    @property
    def automatic_power(self) -> bool:
        """Return whether automatic power escalation is enabled."""
        return self._automatic_power

    @property
    def is_celsius(self) -> bool:
        """Return whether the device displays Celsius (as opposed to Fahrenheit)."""
        return self._celsius

    @property
    def backlight(self) -> bool | None:
        """Return always-on/off state, or ``None`` when a schedule controls it."""
        return self._backlight

    @property
    def backlight_schedule(self) -> commands.HeaterBacklightSchedule | None:
        """Return the tracked schedule, or ``None`` for always-on/off operation."""
        return self._backlight_schedule

    @property
    def work_time_hours(self) -> int | None:
        """Return the heating runtime since the last cleaning reset, if reported."""
        notification = self.last_heater_status_notification
        return notification.work_time_hours if notification else None

    @property
    def heater_alarms(self) -> tuple[str, ...]:
        """Return the names of the alarms in the last status frame."""
        notification = self.last_heater_status_notification
        return commands.heater_alarm_names(notification.alarms) if notification else ()

    async def sync_clock(self, timestamp: datetime.datetime | None = None) -> None:
        """Synchronize the heater RTC without racing an active heater command."""
        async with self._state_lock:
            await super().sync_clock(timestamp)

    async def set_temperature(self, temperature_c: float) -> None:
        """Switch to manual mode and set the target temperature.

        Mirror an app slider drag: send a manual-mode/state pair for each
        tenth of a degree between the cached and requested targets. The
        heater does not report its target, so the starting point is optimistic.
        """
        async with self._state_lock:
            target = _temperature_tenths(temperature_c)
            await self.query_status()
            if self._power_watts is None:
                raise HeaterSettingsUnknownError(_HEATER_SETTINGS_UNKNOWN)
            start = _temperature_tenths(self._setting_temperature) if self._setting_temperature is not None else target
            direction = 1 if target >= start else -1
            with self._observe_mode_write() as mark_submitted:
                boundary = self._mode_write_boundary(mark_submitted)
                for step in range(start + direction, target, direction):
                    await self._set_manual_state_locked(
                        step / 10, self._power_watts, notification_wait=BATCH_WRITE_DELAY, boundary=boundary
                    )
                await self._set_manual_state_locked(temperature_c, self._power_watts, boundary=boundary)

    async def set_power(self, power_watts: int) -> None:
        """Switch to manual mode and set the power in watts."""
        async with self._state_lock:
            commands.encode_heater_power_watts(power_watts)
            if self._setting_temperature is None:
                raise HeaterSettingsUnknownError(_HEATER_SETTINGS_UNKNOWN)
            await self.query_status()
            with self._observe_mode_write() as mark_submitted:
                await self._set_manual_state_locked(
                    self._setting_temperature, power_watts, boundary=self._mode_write_boundary(mark_submitted)
                )

    async def set_state(self, temperature_c: float | None = None, power_watts: int | None = None) -> None:
        """Update shared settings without changing mode, preserving omitted values after readback."""
        if temperature_c is None and power_watts is None:
            raise ValueError("Provide a target temperature or power")
        if temperature_c is not None:
            commands.split_heater_temperature(temperature_c)
        if power_watts is not None:
            commands.encode_heater_power_watts(power_watts)
        async with self._state_lock:
            if temperature_c is None and self._setting_temperature is None:
                raise HeaterSettingsUnknownError(_HEATER_SETTINGS_UNKNOWN)
            await self.query_status()
            if temperature_c is None:
                temperature_c = self._setting_temperature
            if power_watts is None:
                power_watts = self._power_watts
            if temperature_c is None or power_watts is None:
                raise HeaterSettingsUnknownError(_HEATER_SETTINGS_UNKNOWN)
            cmd = commands.create_heater_set_command(
                self.get_next_msg_id(),
                manual=False,
                temperature_c=temperature_c,
                power_watts=power_watts,
            )
            power_sequence = self._power_notification_sequence
            await self._send_command([bytes(cmd)], 3, COMMAND_NOTIFICATION_WAIT)
            self._setting_temperature = temperature_c
            if self._power_notification_sequence == power_sequence:
                self._power_watts = power_watts

    def restore_setting_temperature(self, temperature_c: float) -> None:
        """Restore the tracked target temperature without writing to the device."""
        commands.split_heater_temperature(temperature_c)
        self._setting_temperature = temperature_c

    def restore_power(self, power_watts: int) -> None:
        """Restore tracked configured power without writing to the device."""
        commands.encode_heater_power_watts(power_watts)
        self._power_watts = power_watts

    def restore_protector_temperature(self, temperature_c: float) -> None:
        """Restore tracked protection temperature without writing to the device."""
        commands.split_heater_temperature(temperature_c)
        self._protector_temperature = temperature_c

    def restore_backlight_schedule(self, schedule: commands.HeaterBacklightSchedule) -> None:
        """Restore the tracked backlight schedule without writing to the device."""
        self._backlight = None
        self._backlight_schedule = schedule

    async def set_auto_mode(self) -> None:
        """Select the stored auto schedule without changing setpoints or deleting scenes."""
        async with self._state_lock:
            cmd = commands.create_heater_auto_mode_command(self.get_next_msg_id())
            with self._observe_mode_write() as mark_submitted:
                await self._send_command(cmd, 3, boundary=self._mode_write_boundary(mark_submitted))

    async def replace_scenes(self, scenes: Sequence[commands.HeaterScene]) -> None:
        """Replace the stored scenes and select automatic mode, like the app's ``initAllSceneCode``.

        The app deletes the stored scenes, waits, selects automatic mode, writes
        the shared target and power (flag ``1``, keeping the mode) and then each
        scene. The tracked target and power are written unchanged.
        """
        scenes = tuple(scenes)
        commands.validate_heater_scenes(scenes)
        for scene in scenes:
            commands.create_heater_scene_command((0, 0), scene)
        async with self._state_lock:
            if self._setting_temperature is None:
                raise HeaterSettingsUnknownError(_HEATER_SETTINGS_UNKNOWN)
            await self.query_status()
            if self._power_watts is None:
                raise HeaterSettingsUnknownError(_HEATER_SETTINGS_UNKNOWN)
            with self._observe_mode_write() as mark_submitted:
                await self._write_scenes_with_retry(scenes, mark_submitted)

    async def _write_scenes_with_retry(self, scenes: tuple[commands.HeaterScene, ...], mark_submitted) -> None:
        """Retry the full reset→wait→auto→scenes sequence so retries never append duplicates."""
        assert self._setting_temperature is not None and self._power_watts is not None
        for attempt in range(1, DEFAULT_ATTEMPTS + 1):
            reset = commands.create_heater_reset_scenes_command(self.get_next_msg_id())
            auto = commands.create_heater_auto_mode_command(self.get_next_msg_id())
            try:
                await self._send_command(
                    reset, 1, notification_wait=0, boundary=self._mode_write_boundary(mark_submitted)
                )
                await self._wait(HEATER_SCENE_RESET_DELAY)
                await self._send_command(auto, 1)
                shared = commands.create_heater_set_command(
                    self.get_next_msg_id(),
                    manual=False,
                    temperature_c=self._setting_temperature,
                    power_watts=self._power_watts,
                )
                frames = [
                    bytes(shared),
                    *(bytes(commands.create_heater_scene_command(self.get_next_msg_id(), scene)) for scene in scenes),
                ]
                await self._send_command(frames, 1)
                return
            except BLEAK_RETRY_EXCEPTIONS as ex:
                if attempt == DEFAULT_ATTEMPTS:
                    raise
                if isinstance(ex, BleakDBusError):
                    await self._wait(BLEAK_BACKOFF_TIME)

    async def set_automatic_power(self, enabled: bool) -> None:
        """Enable or disable automatic power escalation without switching mode."""
        async with self._state_lock:
            cmd = commands.create_heater_automatic_power_command(self.get_next_msg_id(), enabled)
            await self._send_command(cmd, 3)
            self._automatic_power = enabled

    async def set_temperature_unit(self, *, celsius: bool) -> None:
        """Set the device's display unit (app's ``switchTemperatureType``)."""
        async with self._state_lock:
            cmd = commands.create_heater_temperature_unit_command(self.get_next_msg_id(), celsius=celsius)
            await self._send_command(cmd, 3)
            self._celsius = celsius

    async def set_protector_temperature(self, temperature_c: float) -> None:
        """Set the overheat protection temperature (app's ``setProtectorTemperature``)."""
        async with self._state_lock:
            cmd = commands.create_heater_protector_temperature_command(self.get_next_msg_id(), temperature_c)
            await self._send_command(cmd, 3)
            self._protector_temperature = temperature_c

    async def calibrate(self, measured_temperature_c: float) -> None:
        """Calibrate the sensor against a measured reference temperature.

        Mirrors the app's ``calibrate``: the measured value is sent as the
        temperature the device should currently read.
        """
        cmd = commands.create_heater_calibrate_command(self.get_next_msg_id(), measured_temperature_c)
        await self._send_command(cmd, 3)

    async def reset_work_time(self) -> None:
        """Zero the runtime counter that drives the cleaning warning.

        Mirrors the app's ``resetWorkTime``, which is sent after the user
        cleans the heating tube; the new status arrives as a notification.
        """
        cmd = commands.create_heater_reset_work_time_command(self.get_next_msg_id())
        await self._send_command(cmd, 3)

    async def set_backlight(self, enabled: bool) -> None:
        """Turn the heater's display backlight on or off.

        The device does not report the setting, so the new state is tracked
        optimistically after the write succeeds.
        """
        async with self._state_lock:
            cmd = commands.create_heater_backlight_command(self.get_next_msg_id(), enabled=enabled)
            await self._send_command(cmd, 3)
            self._backlight = enabled
            self._backlight_schedule = None

    async def set_backlight_schedule(
        self,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        *,
        weekdays: int = 127,
    ) -> None:
        """Schedule the backlight, tracking the setting only after a successful write.

        Weekdays use Monday bit 6 through Sunday bit 0; 127 selects every day.
        No current on/off state is inferred from the clock or the weekday mask.
        """
        schedule = commands.HeaterBacklightSchedule(start_hour, start_minute, end_hour, end_minute, weekdays)
        async with self._state_lock:
            cmd = commands.create_heater_backlight_schedule_command(self.get_next_msg_id(), schedule)
            await self._send_command(cmd, 3)
            self._backlight = None
            self._backlight_schedule = schedule

    async def set_manual_state(self, temperature_c: float, power_watts: int) -> None:
        """Atomically set both manual values and switch the heater to manual mode."""
        async with self._state_lock:
            commands.split_heater_temperature(temperature_c)
            commands.encode_heater_power_watts(power_watts)
            await self.query_status()
            with self._observe_mode_write() as mark_submitted:
                await self._set_manual_state_locked(
                    temperature_c, power_watts, boundary=self._mode_write_boundary(mark_submitted)
                )

    async def _set_manual_state_locked(
        self,
        temperature_c: float,
        power_watts: int,
        *,
        notification_wait: float = COMMAND_NOTIFICATION_WAIT,
        boundary: WriteBoundary | None,
    ) -> None:
        """Set and track both manual values while holding the state lock."""
        commands_to_send = [
            commands.create_switch_to_manual_mode_command(self.get_next_msg_id()),
            commands.create_heater_set_command(
                self.get_next_msg_id(),
                manual=True,
                temperature_c=temperature_c,
                power_watts=power_watts,
            ),
        ]
        power_sequence = self._power_notification_sequence
        await self._send_command(commands_to_send, 3, notification_wait, boundary=boundary)
        self._setting_temperature = temperature_c
        if self._power_notification_sequence == power_sequence:
            self._power_watts = power_watts

    async def set_manual_mode(self) -> None:
        """Switch the heater to manual mode without changing its state."""
        async with self._state_lock:
            cmd = commands.create_switch_to_manual_mode_command(self.get_next_msg_id())
            with self._observe_mode_write() as mark_submitted:
                await self._send_command(cmd, 3, boundary=self._mode_write_boundary(mark_submitted))

    async def query_status(self) -> None:
        """Request runtime, alarms and configured power; measurements arrive periodically."""
        cmd = commands.create_query_status_command(self.get_next_msg_id())
        await self._send_command(cmd, 3, notification_wait=STATUS_NOTIFICATION_WAIT)


__all__ = ["ChihirosHeater", "HeaterSettingsUnknownError"]
