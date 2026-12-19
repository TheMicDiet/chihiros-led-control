"""Development fake for LED-family controllers."""

# These fake methods mirror runtime protocols; narrow surfaces intentionally omit docs.
# ruff: noqa: D102, D107

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from ..vendor.chihiros_led_control.devices.led import LedSchedule
from ..vendor.chihiros_led_control.models import LedControllerMode, LedFeature, LedSpec, supports_weekdays
from ..vendor.chihiros_led_control.protocol.notifications import (
    FanStatusNotification,
    RuntimeNotification,
    SchedulePoint,
    ScheduleSnapshotNotification,
)
from ..vendor.chihiros_led_control.schedule_validation import normalize_schedule_weekdays
from ..vendor.chihiros_led_control.weekday_encoding import WeekdaySelect
from .base import FakeBaseDevice

if TYPE_CHECKING:
    from ..led_controls import LightScheduleStore


class FakeLedDevice(FakeBaseDevice):
    """In-memory LED client with only LED-family operations."""

    def __init__(self, device_info) -> None:
        super().__init__(device_info)
        spec = self.model.spec
        if not isinstance(spec, LedSpec):
            raise TypeError("LED fake requires an LED specification")
        self._brightness = {color: 0 for color in spec.channels}
        self._auto_mode = False
        self._auto_curve_points: list[tuple[int, int, int]] = []
        self._scene_settings: list[LedSchedule] = []
        self.schedule_revision = 0
        self._controller_mode = LedControllerMode.SCENE
        self._fan_speed = 0
        self._fan_auto = False
        self._fan_start_temp = 38
        self._fan_stop_temp = 33
        self._temp_protect = False
        self._bluetooth_led = False
        self.last_runtime_notification: RuntimeNotification | None = None
        self.last_fan_status_notification: FanStatusNotification | None = None
        self.last_schedule_snapshot_notification: ScheduleSnapshotNotification | None = None

    @property
    def colors(self) -> dict[str, int]:
        return dict(self.model.spec.channels)  # type: ignore[union-attr]

    @property
    def controller_mode(self) -> LedControllerMode:
        return self._controller_mode

    @property
    def supports_weekdays(self) -> bool:
        return self.model.supports_weekdays and supports_weekdays(self.name)

    async def query_status(self) -> None:
        await asyncio.sleep(0)
        self.last_runtime_notification = RuntimeNotification(
            firmware_version=23,
            runtime_minutes=511,
            raw=bytes.fromhex("5b 17 0a 00 01 0a 01 ff ff ff ff 0c 36 2d"),
        )
        self._notify_callbacks(self.last_runtime_notification)
        self._publish(dt_util.now())

    async def set_brightness(self, brightness: int | Sequence[int] | Mapping[str | int, int]) -> None:
        await asyncio.sleep(0)
        self._auto_mode = False
        if isinstance(brightness, int):
            self._set_uniform_brightness(brightness)
        elif isinstance(brightness, Mapping):
            self._set_mapped_brightness(brightness)
        else:
            self._set_sequence_brightness(brightness)
        self._publish(dt_util.now())

    def _set_uniform_brightness(self, brightness: int) -> None:
        for color in self._brightness:
            self._brightness[color] = brightness

    def _set_mapped_brightness(self, brightness: Mapping[str | int, int]) -> None:
        for color, channel in self.colors.items():
            if color in brightness:
                self._brightness[color] = brightness[color]
            elif channel in brightness:
                self._brightness[color] = brightness[channel]

    def _set_sequence_brightness(self, brightness: Sequence[int]) -> None:
        for color, level in zip(self._brightness, brightness, strict=False):
            self._brightness[color] = level

    async def turn_on(self) -> None:
        await self.set_brightness({color: self.model.spec.max_level(channel) for color, channel in self.colors.items()})

    async def turn_off(self) -> None:
        await self.set_brightness(0)

    async def enable_auto_mode(
        self, timestamp: datetime | None = None, *, controller_mode: LedControllerMode | None = None
    ) -> None:
        del timestamp
        if controller_mode is not None:
            self._controller_mode = controller_mode
        self._auto_mode = True
        await self.query_status()

    async def set_manual_mode(self) -> None:
        self._auto_mode = False
        self._publish(dt_util.now())

    async def set_auto_point(self, channel: int, minutes: int, level: int) -> None:
        await asyncio.sleep(0)
        self.schedule_revision += 1
        self._auto_curve_points.append((channel, minutes, level))
        self._publish(dt_util.now())

    async def set_auto_curve(self, points: Sequence[tuple[int, int, int]]) -> None:
        await asyncio.sleep(0)
        if not points:
            raise ValueError("Auto curve must contain at least one point")
        self.schedule_revision += 1
        self._auto_curve_points = list(points)
        self._scene_settings.clear()
        self._controller_mode = LedControllerMode.CUSTOM_CURVE
        self._auto_mode = True
        self._publish(dt_util.now())

    async def add_setting(self, sunrise, sunset, max_brightness=100, ramp_up_in_minutes=0, weekdays=None) -> None:
        self.schedule_revision += 1
        self._remove_days(weekdays)
        self._scene_settings.append(LedSchedule(sunrise, sunset, max_brightness, ramp_up_in_minutes, weekdays))
        self._controller_mode = LedControllerMode.SCENE
        await self.query_status()

    async def replace_settings(self, settings: Sequence[LedSchedule]) -> None:
        self.schedule_revision += 1
        self._scene_settings = list(settings)
        self._auto_curve_points.clear()
        self._controller_mode = LedControllerMode.SCENE
        self._auto_mode = True
        await self.query_status()

    async def remove_setting(self, sunrise, sunset, ramp_up_in_minutes=0, weekdays=None) -> None:
        self.schedule_revision += 1
        self._remove_days(weekdays, (sunrise.time(), sunset.time(), ramp_up_in_minutes))
        await self.query_status()

    def _remove_days(self, weekdays, match: tuple[time, time, int] | None = None) -> None:
        removed = normalize_schedule_weekdays(weekdays)
        kept = []
        for scene in self._scene_settings:
            if match and (scene.sunrise.time(), scene.sunset.time(), scene.ramp_up_in_minutes) != match:
                kept.append(scene)
            elif remaining := normalize_schedule_weekdays(scene.weekdays) - removed:
                kept.append(replace(scene, weekdays=tuple(remaining)))
        self._scene_settings = kept

    async def reset_settings(self, *, controller_mode: LedControllerMode | None = None) -> None:
        self.schedule_revision += 1
        if controller_mode is not None:
            self._controller_mode = controller_mode
        self._auto_curve_points.clear()
        self._scene_settings.clear()
        await self.query_status()

    async def set_fan_speed(self, speed_percent: int) -> None:
        await asyncio.sleep(0)
        self._require_feature(LedFeature.FAN)
        if speed_percent < 0 or speed_percent > 100:
            raise ValueError("Fan speed must be between 0 and 100 percent")
        if 0 < speed_percent < self.model.min_fan_speed:
            speed_percent = self.model.min_fan_speed
        self._fan_speed = speed_percent
        self._fan_auto = False
        self.last_fan_status_notification = FanStatusNotification(27, speed_percent * 20, 25)
        self._notify_callbacks(self.last_fan_status_notification)

    async def set_fan_auto(self) -> None:
        await asyncio.sleep(0)
        self._require_feature(LedFeature.FAN)
        self._fan_auto = True

    async def set_fan_start_stop_temp(self, start_temp: int, stop_temp: int) -> None:
        await asyncio.sleep(0)
        self._require_feature(LedFeature.FAN)
        self._fan_start_temp = start_temp
        self._fan_stop_temp = stop_temp

    async def set_temp_protect(self, enabled: bool) -> None:
        await asyncio.sleep(0)
        self._require_feature(LedFeature.TEMPERATURE_PROTECTION)
        self._temp_protect = enabled

    async def set_bluetooth_led(self, enabled: bool) -> None:
        await asyncio.sleep(0)
        self._require_feature(LedFeature.INDICATOR_LED)
        self._bluetooth_led = enabled

    def _require_feature(self, feature: LedFeature) -> None:
        spec = self.model.spec
        if not isinstance(spec, LedSpec) or feature not in spec.features:
            raise ValueError(f"Model does not support {feature.value}: {self.model.name}")

    @property
    def fan_auto(self) -> bool:
        return self._fan_auto

    @property
    def fan_start_temp(self) -> int:
        return self._fan_start_temp

    @property
    def fan_stop_temp(self) -> int:
        return self._fan_stop_temp

    @property
    def temp_protect(self) -> bool:
        return self._temp_protect

    @property
    def bluetooth_led(self) -> bool:
        return self._bluetooth_led

    @property
    def simulated_levels(self) -> dict[str, int]:
        """Return simulated output as percentages, never hardware measurements."""
        spec = self.model.spec
        return {
            color: round(self._brightness[color] * 100 / spec.max_level(channel))
            for color, channel in sorted(spec.channels.items(), key=lambda item: item[1])
        }

    @callback
    def async_start_simulation(self, mode: str | None, store: LightScheduleStore) -> None:
        """Restore fake state from Home Assistant's command history."""
        self._controller_mode = store.auto_controller or LedControllerMode.SCENE
        self._restore_program(store)
        self._brightness.update(store.manual_levels)
        temporary_brightness = store.temporary.attributes.get("brightness")
        if store.temporary.active and isinstance(temporary_brightness, int):
            self._brightness = {
                color: self.model.spec.percent_to_level(channel, temporary_brightness)
                for color, channel in self.colors.items()
            }
        self._auto_mode = mode == "auto" and not store.temporary.active
        self._publish(dt_util.now())

    def _restore_program(self, store: LightScheduleStore) -> None:
        last = store.last_sent.attributes if store.last_sent else {}
        if store.saved_kind == "curve":
            self._restore_curve(last["curve"])
        elif store.managed_periods:
            periods = last.get("periods", store.managed_periods)
            self._scene_settings = [self._restore_scene(period) for period in periods]
        elif last.get("operation") == "add_schedule":
            self._scene_settings = [self._restore_scene(last["period"])]

    def _restore_curve(self, curve: dict[str, list[list[int]]]) -> None:
        spec = self.model.spec
        self._auto_curve_points = [
            (int(channel), minute, spec.percent_to_level(int(channel), level))
            for channel, points in curve.items()
            for minute, level in points
        ]

    def _restore_scene(self, period: dict[str, Any]) -> LedSchedule:
        brightness = period["brightness"]
        spec = self.model.spec
        if isinstance(brightness, int):
            primary = self._primary_color()
            brightness = spec.percent_to_level(self.colors[primary], brightness)
        else:
            brightness = {
                color: spec.percent_to_level(self.colors[color], level) for color, level in brightness.items()
            }
        return LedSchedule(
            datetime.combine(date.today(), time.fromisoformat(period["start"])),
            datetime.combine(date.today(), time.fromisoformat(period["end"])),
            brightness,
            period.get("ramp_up_minutes", 0),
            [WeekdaySelect(day) for day in period.get("weekdays", ["everyday"])],
        )

    def _primary_color(self) -> str:
        return "white" if "white" in self.colors else min(self.colors, key=self.colors.__getitem__)

    def _scene_levels(self, scene: LedSchedule) -> dict[str, int]:
        levels = dict.fromkeys(self.colors, 0)
        brightness = scene.max_brightness
        if isinstance(brightness, int):
            levels[self._primary_color()] = brightness
        elif isinstance(brightness, Mapping):
            for color, channel in self.colors.items():
                levels[color] = brightness.get(color, brightness.get(channel, 0))
        else:
            levels.update(zip(self.colors, brightness, strict=False))
        return levels

    @staticmethod
    def _scene_applies(scene: LedSchedule, now: datetime) -> bool:
        day = list(WeekdaySelect)[now.weekday()]
        return not scene.weekdays or day in scene.weekdays or WeekdaySelect.everyday in scene.weekdays

    @staticmethod
    def _scene_window(scene: LedSchedule) -> tuple[int, int]:
        start = scene.sunrise.hour * 60 + scene.sunrise.minute
        end = scene.sunset.hour * 60 + scene.sunset.minute or 1439
        return start, end

    @staticmethod
    def _scene_factor(scene: LedSchedule, minute: int, start: int, end: int) -> float:
        ramp = scene.ramp_up_in_minutes
        return min(1.0, (minute - start) / ramp, (end - minute) / ramp) if ramp else 1.0

    def _scene_at(self, now: datetime) -> dict[str, int]:
        minute = now.hour * 60 + now.minute
        for scene in self._scene_settings:
            start, end = self._scene_window(scene)
            if self._scene_applies(scene, now) and start <= minute < end:
                factor = self._scene_factor(scene, minute, start, end)
                return {color: round(level * factor) for color, level in self._scene_levels(scene).items()}
        return dict.fromkeys(self.colors, 0)

    def _curve_points(self, channel: int) -> list[tuple[int, int]]:
        return sorted({m % 1440: level for ch, m, level in self._auto_curve_points if ch == channel}.items())

    def _curve_level(self, channel: int, minute: int) -> int:
        points = self._curve_points(channel)
        if not points:
            return 0
        if len(points) == 1:
            return points[0][1]
        previous = points[-1][0] - 1440, points[-1][1]
        for current in [*points, (points[0][0] + 1440, points[0][1])]:
            if minute <= current[0]:
                span = current[0] - previous[0]
                return round(previous[1] + (current[1] - previous[1]) * (minute - previous[0]) / span)
            previous = current
        return points[-1][1]

    def _levels_at(self, now: datetime) -> dict[str, int]:
        if self._controller_mode == LedControllerMode.CUSTOM_CURVE:
            minute = now.hour * 60 + now.minute
            return {color: self._curve_level(channel, minute) for color, channel in self.colors.items()}
        return self._scene_at(now)

    def _snapshot_points(self, now: datetime) -> tuple[SchedulePoint, ...]:
        if self._controller_mode == LedControllerMode.CUSTOM_CURVE:
            minutes = {minute % 1440 for _, minute, _ in self._auto_curve_points}
        else:
            minutes = self._scene_point_minutes(now)
        return tuple(
            SchedulePoint(
                hour=minute // 60,
                minute=minute % 60,
                levels=self._levels_at(now.replace(hour=minute // 60, minute=minute % 60)),
            )
            for minute in sorted(minutes)
        )

    def _scene_point_minutes(self, now: datetime) -> set[int]:
        minutes: set[int] = set()
        for scene in self._scene_settings:
            if self._scene_applies(scene, now):
                start, end = self._scene_window(scene)
                ramp = scene.ramp_up_in_minutes
                minutes.update((start, min(start + ramp, end), max(start, end - ramp), end))
        return minutes

    def _publish(self, now: datetime) -> None:
        if self._auto_mode:
            self._brightness = self._levels_at(now)
        self.last_schedule_snapshot_notification = ScheduleSnapshotNotification(
            firmware_version=23, points=self._snapshot_points(now)
        )
        self._notify_callbacks(self.last_schedule_snapshot_notification)

    @callback
    def async_advance_minute(self, local_datetime: datetime) -> None:
        """Recalculate the simulated output at the supplied local time."""
        if self._auto_mode or (self._scene_settings and local_datetime.hour == local_datetime.minute == 0):
            self._publish(local_datetime)


__all__ = ["FakeLedDevice"]
