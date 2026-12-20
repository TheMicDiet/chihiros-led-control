"""Development fake for standalone cooling fans (DYFAN / DYNFAN)."""

# These fake methods mirror runtime protocols; narrow surfaces intentionally omit docs.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio

from ..vendor.chihiros_led_control.protocol.fan import (
    create_fan_alert_command,
    create_fan_eco_command,
    create_fan_manual_speed_command,
    create_fan_temperature_command,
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
        self.eco_mode = False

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

    async def set_eco_mode(self, enabled: bool) -> None:
        create_fan_eco_command((0, 0), enabled=enabled)
        await asyncio.sleep(0)
        self.eco_mode = enabled


__all__ = ["FakeFanDevice"]
