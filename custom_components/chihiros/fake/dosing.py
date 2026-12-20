"""Development fake for dosing pumps."""

# These fake methods mirror runtime protocols; narrow surfaces intentionally omit docs.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from ..dosing import is_legacy_dosing_pump, normalize_pump_count
from ..vendor.chihiros_led_control.protocol.dosing import DosingMode, DosingWorkPoint, validate_dydose_schedule
from ..vendor.chihiros_led_control.protocol.notifications import DosingDailyNotification, DosingTotalsNotification
from .base import FakeBaseDevice


class FakeDosingDevice(FakeBaseDevice):
    """In-memory dosing client with only pump-family operations."""

    def __init__(self, device_info, pump_count: int = 4) -> None:
        super().__init__(device_info)
        self.pump_count = normalize_pump_count(pump_count)
        self._dosed_ml = [0.0] * self.pump_count
        self._lifetime_ml = [0.0] * self.pump_count
        self.last_dosing_totals_notification: DosingTotalsNotification | None = None
        self.last_dosing_daily_notification: DosingDailyNotification | None = None
        self.dosing_programming_calls: list[dict[str, object]] = []
        self.calibration_calls: list[dict[str, object]] = []

    async def query_status(self) -> None:
        await asyncio.sleep(0)
        self.last_dosing_totals_notification = self._dosing_totals_notification()
        self.last_dosing_daily_notification = self._dosing_daily_notification()
        self._notify_callbacks(self.last_dosing_totals_notification)
        self._notify_callbacks(self.last_dosing_daily_notification)

    async def dose_ml(self, pump_idx: int, volume_ml: float, *, extra: bool = True) -> bytes:
        await asyncio.sleep(0)
        self._dosed_ml[pump_idx] = round(self._dosed_ml[pump_idx] + volume_ml, 1)
        self._lifetime_ml[pump_idx] = round(self._lifetime_ml[pump_idx] + volume_ml, 1)
        await self.query_status()
        return b""

    async def reset_channel(self, channel: int) -> bytes:
        await asyncio.sleep(0)
        self.dosing_programming_calls.append({"kind": "reset", "channel": channel})
        return b""

    async def calibrate_channel(
        self, channel: int, *, seconds: int | None = None, volume_ml: float | None = None
    ) -> bytes:
        await asyncio.sleep(0)
        self.calibration_calls.append({"channel": channel, "seconds": seconds, "volume_ml": volume_ml})
        return b""

    async def set_channel_active(self, channel: int, *, active: bool = True, compensate: bool = False) -> None:
        await asyncio.sleep(0)
        self.dosing_programming_calls.append(
            {"kind": "active", "channel": channel, "active": active, "compensate": compensate}
        )

    async def apply_dosing_settings(
        self,
        channel: int,
        dose_per_day_ml: float | None,
        frequency: int = 127,
        *,
        is_first_setting: bool | None = None,
    ) -> None:
        await asyncio.sleep(0)
        self.dosing_programming_calls.append(
            {
                "kind": "daily",
                "channel": channel,
                "ml": dose_per_day_ml,
                "frequency": frequency,
                "first_setting": self._dosed_ml[channel] == 0 if is_first_setting is None else is_first_setting,
            }
        )

    async def set_schedule(self, channel: int, mode: object, points: Sequence[object]) -> None:
        await asyncio.sleep(0)
        self.dosing_programming_calls.append(
            {
                "kind": "schedule",
                "channel": channel,
                "mode": getattr(mode, "name", str(mode)),
                "points": tuple(points),
            }
        )

    async def set_dose_delay(self, enabled: bool) -> None:
        await asyncio.sleep(0)
        self.dosing_programming_calls.append({"kind": "delay", "enabled": enabled})

    async def reset_total_dosed(self, channel: int) -> None:
        await asyncio.sleep(0)
        self._lifetime_ml[channel] = 0.0
        self.dosing_programming_calls.append({"kind": "reset_total", "channel": channel})
        await self.query_status()

    async def set_channel_color(self, channel: int, color: int) -> None:
        if is_legacy_dosing_pump(self):
            raise ValueError("Channel color is not supported on legacy DYDOSE pumps")
        if not 0 <= color <= 255:
            raise ValueError("Channel color index must be between 0 and 255")
        await asyncio.sleep(0)
        self.dosing_programming_calls.append({"kind": "color", "channel": channel, "color": color})

    async def program_channel(
        self,
        channel: int,
        *,
        active: bool,
        compensate: bool = False,
        dose_per_day_ml: float | None = None,
        frequency: int | None = None,
        is_first_setting: bool | None = None,
        mode: DosingMode | None = None,
        points: Sequence[DosingWorkPoint] = (),
    ) -> bool | None:
        if mode is not None and is_legacy_dosing_pump(self):
            validate_dydose_schedule(mode, points)
        if dose_per_day_ml is None and frequency is not None:
            raise ValueError("A weekday frequency requires a daily volume")
        if dose_per_day_ml is None and is_first_setting is not None:
            raise ValueError("first_setting requires a daily volume")
        await asyncio.sleep(0)
        first_setting = None
        if dose_per_day_ml is not None:
            first_setting = self._dosed_ml[channel] == 0 if is_first_setting is None else is_first_setting
        self.dosing_programming_calls.append(
            {
                "kind": "program",
                "channel": channel,
                "active": active,
                "compensate": compensate,
                "ml": dose_per_day_ml,
                "frequency": frequency,
                "first_setting": first_setting,
                "mode": getattr(mode, "name", None),
                "points": tuple(points),
            }
        )
        return first_setting

    def _dosing_totals_notification(self) -> DosingTotalsNotification:
        return DosingTotalsNotification(tuple(round(volume * 1000) for volume in self._lifetime_ml), raw=b"")

    def _dosing_daily_notification(self) -> DosingDailyNotification:
        return DosingDailyNotification(tuple(round(volume * 1000) for volume in self._dosed_ml), raw=b"")


__all__ = ["FakeDosingDevice"]
