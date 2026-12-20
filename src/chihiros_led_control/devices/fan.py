"""Standalone cooling fan (DYFAN / DYNFAN) family driver."""

from __future__ import annotations

from collections.abc import Sequence

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from ..models import DeviceModel
from ..protocol import fan as commands
from ..transport import ChihirosTransport
from .base import BaseChihirosDevice, DeviceClock


class ChihirosFan(BaseChihirosDevice):
    """BLE client for a Chihiros standalone cooling fan."""

    def __init__(
        self,
        ble_device: BLEDevice,
        model: DeviceModel,
        advertisement_data: AdvertisementData | None = None,
        *,
        transport: ChihirosTransport | None = None,
        clock: DeviceClock | None = None,
    ) -> None:
        """Create a standalone cooling fan client."""
        super().__init__(ble_device, model, advertisement_data, transport=transport, clock=clock)
        self._normal_mode_temp = commands.FAN_DEFAULT_NORMAL_MODE_TEMP
        self.last_temperature_notification: commands.FanTemperatureNotification | None = None

    def _parse_notification(self, data: bytes | bytearray) -> commands.FanTemperatureNotification | None:
        return commands.parse_notification(data)

    def _record_notification(self, notification: object) -> None:
        if isinstance(notification, commands.FanTemperatureNotification):
            self.last_temperature_notification = notification

    async def set_speed(self, speed: int, normal_mode_temp: int | None = None) -> None:
        """Set manual fan speed (0-100%), preserving the normal-mode temperature byte."""
        temp = self._normal_mode_temp if normal_mode_temp is None else normal_mode_temp
        cmd = commands.create_fan_manual_speed_command(self.get_next_msg_id(), speed, temp)
        await self._send_command(cmd)
        self._normal_mode_temp = temp

    async def set_temperature_range(self, low_temp_c: int, high_temp_c: int) -> None:
        """Set auto-mode low and high temperature thresholds (°C)."""
        cmd = commands.create_fan_temperature_command(self.get_next_msg_id(), low_temp_c, high_temp_c)
        await self._send_command(cmd)

    async def set_alert_temperature(self, alert_temp_c: int) -> None:
        """Set the over-temperature alert threshold (°C)."""
        cmd = commands.create_fan_alert_command(self.get_next_msg_id(), alert_temp_c)
        await self._send_command(cmd)

    async def calibrate_temperature(self, measured_temp_c: float) -> None:
        """Calibrate the fan probe to a reference temperature (°C)."""
        cmd = commands.create_fan_calibrate_command(self.get_next_msg_id(), measured_temp_c)
        await self._send_command(cmd)

    async def set_eco_mode(self, enabled: bool) -> None:
        """Enable or disable eco mode."""
        cmd = commands.create_fan_eco_command(self.get_next_msg_id(), enabled=enabled)
        await self._send_command(cmd)

    async def set_schedule(self, periods: Sequence[commands.FanSchedulePeriod]) -> None:
        """Replace timed fan speed schedules (clears existing scenes first)."""
        await self.clear_schedule()
        for period in periods:
            cmd = commands.create_fan_schedule_command(self.get_next_msg_id(), period)
            await self._send_command(cmd)

    async def clear_schedule(self) -> None:
        """Clear all timed fan speed schedules."""
        cmd = commands.create_fan_reset_schedule_command(self.get_next_msg_id())
        await self._send_command(cmd)


__all__ = ["ChihirosFan"]
