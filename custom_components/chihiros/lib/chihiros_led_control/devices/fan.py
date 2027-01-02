"""Standalone cooling fan (DYFAN / DYNFAN) family driver."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..models import DeviceModel
from ..protocol import fan as commands
from ..protocol.notifications import FanTemperatureNotification, ParsedNotification
from ..registry import COOLING_FAN
from ..transport import ChihirosTransport
from .base import BaseChihirosDevice, DeviceClock

if TYPE_CHECKING:
    from bleak.backends.device import BLEDevice
    from bleak.backends.scanner import AdvertisementData


class ChihirosFan(BaseChihirosDevice):
    """BLE client for a Chihiros standalone cooling fan."""

    def __init__(
        self,
        ble_device: BLEDevice,
        model: DeviceModel = COOLING_FAN,
        advertisement_data: AdvertisementData | None = None,
        *,
        transport: ChihirosTransport | None = None,
        clock: DeviceClock | None = None,
    ) -> None:
        """Create a standalone cooling fan client."""
        super().__init__(ble_device, model, advertisement_data, transport=transport, clock=clock)
        self._lock = asyncio.Lock()
        self._normal_mode_temp = commands.FAN_DEFAULT_NORMAL_MODE_TEMP
        self.last_temperature_notification: FanTemperatureNotification | None = None

    def _parse_notification(self, data: bytes | bytearray) -> ParsedNotification | None:
        return commands.parse_notification(data)

    def _record_notification(self, notification: ParsedNotification) -> None:
        if isinstance(notification, FanTemperatureNotification):
            self.last_temperature_notification = notification

    async def sync_clock(self, timestamp: datetime.datetime | None = None) -> None:
        """Synchronize the fan RTC without racing a fan command."""
        async with self._lock:
            await super().sync_clock(timestamp)

    async def query_status(self) -> None:
        """Do nothing: standalone fans push temperature notifications passively."""

    async def set_speed(self, speed: int, normal_mode_temp: int | None = None) -> None:
        """Set manual fan speed (0-100%), preserving the normal-mode temperature byte."""
        async with self._lock:
            temp = self._normal_mode_temp if normal_mode_temp is None else normal_mode_temp
            commands.validate_fan_manual_speed(speed, temp)
            cmd = commands.create_fan_manual_speed_command(self.get_next_msg_id(), speed, temp)
            await self._send_command(cmd)
            self._normal_mode_temp = temp

    async def set_temperature_range(self, low_temp_c: int, high_temp_c: int) -> None:
        """Set auto-mode low and high temperature thresholds (°C)."""
        commands.validate_fan_temperature_range(low_temp_c, high_temp_c)
        async with self._lock:
            cmd = commands.create_fan_temperature_command(self.get_next_msg_id(), low_temp_c, high_temp_c)
            await self._send_command(cmd)

    async def set_alert_temperature(self, alert_temp_c: int) -> None:
        """Set the over-temperature alert threshold (°C)."""
        commands.validate_fan_alert(alert_temp_c)
        async with self._lock:
            cmd = commands.create_fan_alert_command(self.get_next_msg_id(), alert_temp_c)
            await self._send_command(cmd)

    async def calibrate_temperature(self, measured_temp_c: float) -> None:
        """Calibrate the fan probe to a reference temperature (°C)."""
        commands.validate_fan_calibration(measured_temp_c)
        async with self._lock:
            cmd = commands.create_fan_calibrate_command(self.get_next_msg_id(), measured_temp_c)
            await self._send_command(cmd)

    async def set_eco_mode(self, enabled: bool) -> None:
        """Enable or disable eco mode."""
        async with self._lock:
            cmd = commands.create_fan_eco_command(self.get_next_msg_id(), enabled=enabled)
            await self._send_command(cmd)

    async def set_schedule(self, periods: Sequence[commands.FanSchedulePeriod]) -> None:
        """Validate and replace timed fan speed schedules in a single locked batch."""
        validated_periods = tuple(periods)
        commands.validate_fan_schedule_periods(validated_periods)
        async with self._lock:
            frames = [
                commands.create_fan_reset_schedule_command(self.get_next_msg_id()),
                *(commands.create_fan_schedule_command(self.get_next_msg_id(), period) for period in validated_periods),
            ]
            with self._observe_mode_write() as mark_submitted:
                await self._send_command(frames, boundary=self._mode_write_boundary(mark_submitted))

    async def clear_schedule(self) -> None:
        """Clear all timed fan speed schedules."""
        async with self._lock:
            cmd = commands.create_fan_reset_schedule_command(self.get_next_msg_id())
            with self._observe_mode_write() as mark_submitted:
                await self._send_command(cmd, boundary=self._mode_write_boundary(mark_submitted))


__all__ = ["ChihirosFan"]
