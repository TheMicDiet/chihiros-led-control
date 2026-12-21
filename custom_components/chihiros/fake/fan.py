"""Development fake for standalone cooling fans (DYFAN / DYNFAN)."""

# These fake methods mirror runtime protocols; narrow surfaces intentionally omit docs.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from ..vendor.chihiros_led_control.protocol.fan import (
    FAN_NOTIFY_HEADER,
    FAN_NOTIFY_TEMPS_MODE,
    FanSchedulePeriod,
    create_fan_alert_command,
    create_fan_calibrate_command,
    create_fan_eco_command,
    create_fan_manual_speed_command,
    create_fan_reset_schedule_command,
    create_fan_schedule_command,
    create_fan_temperature_command,
    parse_notification,
)
from .base import FakeBaseDevice


class FakeFanDevice(FakeBaseDevice):
    """Store local state for a standalone cooling fan without BLE hardware."""

    def __init__(self, device_info) -> None:
        super().__init__(device_info)
        self.speed = 50
        self.low_temp_c = 25
        self.high_temp_c = 28
        self.alert_temp_c = 35
        self.calibrated_temp_c: float | None = None
        self.current_temp_c = 26.5
        self.ambient_temp_c = 24.0
        self.humidity_percent = 55.0
        self.eco_mode = False
        self.schedule: list[FanSchedulePeriod] = []

    def _push_temperature(self) -> None:
        humidity = max(0, min(0xFFFF, round(self.humidity_percent * 100)))
        ambient = max(0, min(0xFFFF, round(self.ambient_temp_c * 100)))
        water = max(0, min(0xFFFF, round(self.current_temp_c * 10)))
        raw = bytes(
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
        notification = parse_notification(raw)
        if notification is not None:
            self._notify_callbacks(notification)

    async def query_status(self) -> None:
        await asyncio.sleep(0)
        self._push_temperature()

    async def set_speed(self, speed: int, normal_mode_temp: int | None = None) -> None:
        temp = 255 if normal_mode_temp is None else normal_mode_temp
        create_fan_manual_speed_command((0, 0), speed, temp)
        await asyncio.sleep(0)
        self.speed = speed

    async def set_temperature_range(self, low_temp_c: int, high_temp_c: int) -> None:
        create_fan_temperature_command((0, 0), low_temp_c, high_temp_c)
        await asyncio.sleep(0)
        self.low_temp_c = low_temp_c
        self.high_temp_c = high_temp_c

    async def set_alert_temperature(self, alert_temp_c: int) -> None:
        create_fan_alert_command((0, 0), alert_temp_c)
        await asyncio.sleep(0)
        self.alert_temp_c = alert_temp_c

    async def calibrate_temperature(self, measured_temp_c: float) -> None:
        create_fan_calibrate_command((0, 0), measured_temp_c)
        await asyncio.sleep(0)
        self.calibrated_temp_c = measured_temp_c
        self.current_temp_c = measured_temp_c
        self._push_temperature()

    async def set_eco_mode(self, enabled: bool) -> None:
        create_fan_eco_command((0, 0), enabled=enabled)
        await asyncio.sleep(0)
        self.eco_mode = enabled

    async def set_schedule(self, periods: Sequence[FanSchedulePeriod]) -> None:
        create_fan_reset_schedule_command((0, 0))
        validated = list(periods)
        for period in validated:
            create_fan_schedule_command((0, 0), period)
        await asyncio.sleep(0)
        self.schedule = validated

    async def clear_schedule(self) -> None:
        create_fan_reset_schedule_command((0, 0))
        await asyncio.sleep(0)
        self.schedule = []


__all__ = ["FakeFanDevice"]
