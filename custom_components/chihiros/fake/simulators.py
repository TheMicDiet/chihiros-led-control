"""Clock-driven demo simulators attached to ``FakeTransport`` for heaters and LEDs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from ..lib.chihiros_led_control.models import LedControllerMode, LedProtocol, LedSpec
from ..lib.chihiros_led_control.protocol.heater import (
    HEATER_DEFAULT_POWER_WATTS,
    HEATER_DEFAULT_TEMPERATURE_C,
    HeaterScene,
)
from ..lib.chihiros_led_control.weekday_encoding import WeekdaySelect, encode_selected_weekdays
from .transport import FakeTransport

if TYPE_CHECKING:
    from ..led_controls import LightScheduleStore

_RUNTIME_FRAME = bytes.fromhex("5b 17 0a 00 01 0a 01 ff ff ff ff 0c 36 2d")


def _scene_target(scenes: Sequence[HeaterScene], now: datetime) -> float | None:
    """Resolve local time, including the previous day's overnight scenes."""
    minute = now.hour * 60 + now.minute
    for scene in scenes:
        start = scene.start.hour * 60 + scene.start.minute
        # The scene encoder represents a midnight end as 23:59.
        end = (scene.end.hour * 60 + scene.end.minute) or (24 * 60 - 1)
        elapsed = (minute - start) % 1440
        start_day = (now.weekday() - (minute < start)) % 7
        if elapsed < (end - start) % 1440 and scene.weekdays & (0x40 >> start_day):
            return scene.temperature_c
    return None


class FakeHeaterSimulator:
    """Simulates heater temperature, power, and scene frames over ``FakeTransport``."""

    def __init__(self, transport: FakeTransport) -> None:
        """Bind the simulator to its owning fake transport."""
        self._transport = transport
        self._setting_c = HEATER_DEFAULT_TEMPERATURE_C
        self._current_c = HEATER_DEFAULT_TEMPERATURE_C - 1.0
        self._power_watts = HEATER_DEFAULT_POWER_WATTS
        self._measured_power_watts = 30
        self._work_hours = 120
        self._heating_seconds = 734032
        self._alarms = 0
        self._scenes: list[HeaterScene] = []
        self._mode: str | None = None

    def _target_at(self, now: datetime) -> float | None:
        if self._mode == "auto":
            return _scene_target(self._scenes, now)
        return self._setting_c

    def _recompute_power(self, now: datetime) -> None:
        target = self._target_at(now)
        self._measured_power_watts = (
            min(30, self._power_watts) if target is not None and self._current_c < target else 0
        )

    def _temp_frame(self) -> bytes:
        mp = self._measured_power_watts
        t10 = round(self._current_c * 10)
        return bytes([0x5B, 1, 0, 0, 0, 0x25, (mp >> 8) & 0xFF, mp & 0xFF, 0, 0, (t10 >> 8) & 0xFF, t10 & 0xFF, 0])

    def _status_frame(self) -> bytes:
        wh = self._work_hours
        return bytes([0x5B, 1, 0, 0, 0, 0x0A, 0, (wh >> 8) & 0xFF, wh & 0xFF, 0, 0, 0, 0, 0, self._alarms, 0])

    def _power_frame(self) -> bytes:
        secs = self._heating_seconds.to_bytes(4, "big")
        return bytes([0x5B, 1, 0, 0, 0, 0x0B, 0, 0, 0, 0, 0, 0, self._power_watts // 10, *secs, 0])

    def _handle_mode_subcommand(self, subcommand: int) -> Sequence[bytes]:
        if subcommand == 11:
            self._mode = "manual"
            self._recompute_power(dt_util.now())
            return (self._temp_frame(),)
        if subcommand == 18:
            self._mode = "auto"
            self._recompute_power(dt_util.now())
            return (self._temp_frame(),)
        if subcommand == 0x28:
            self._scenes.clear()
            self._recompute_power(dt_util.now())
            return (self._temp_frame(),)
        if subcommand == 58:
            self._work_hours = 0
            return (self._status_frame(),)
        return ()

    def on_frame(self, frame: bytes) -> Sequence[bytes]:
        """Update simulated heater state from wire frames emitted by ``ChihirosHeater``."""
        if len(frame) < 7:
            return ()
        cmd, mode, payload = frame[0], frame[5], frame[6:-1]
        if cmd == 0x5A and mode == 4:
            self._recompute_power(dt_util.now())
            return (self._temp_frame(), self._status_frame(), self._power_frame())
        if cmd == 0x5A and mode == 43 and len(payload) >= 4:
            flag, whole, hundredths, p10 = payload[:4]
            if flag == 0:
                self._mode = "manual"
            self._setting_c = whole + hundredths / 100
            self._power_watts = p10 * 10
            self._recompute_power(dt_util.now())
            return (self._temp_frame(), self._power_frame())
        if cmd == 0x5A and mode == 5 and len(payload) >= 1:
            return self._handle_mode_subcommand(payload[0])
        if cmd == 0xA5 and mode == 25 and len(payload) >= 8:
            sh, sm, eh, em, _ramp, weekdays, whole, hundredths = payload[:8]
            self._scenes.append(HeaterScene(time(sh, sm), time(eh, em), whole + hundredths / 100, weekdays))
            self._recompute_power(dt_util.now())
            return (self._temp_frame(),)
        if cmd == 0x5A and mode == 48 and len(payload) >= 2:
            self._current_c = payload[0] + payload[1] / 100
            self._recompute_power(dt_util.now())
            return (self._temp_frame(),)
        return ()

    @callback
    def async_start_simulation(
        self,
        mode: str | None,
        saved_scenes: Sequence[HeaterScene] | None,
        *,
        setting_c: float | None = None,
        power_watts: int | None = None,
    ) -> None:
        """Restore simulation state, not hardware state, and push initial telemetry."""
        self._mode = mode
        self._scenes = list(saved_scenes or ())
        if setting_c is not None:
            self._setting_c = setting_c
        if power_watts is not None:
            self._power_watts = power_watts
        self._recompute_power(dt_util.now())
        self._transport.push(self._temp_frame())
        self._transport.push(self._status_frame())
        self._transport.push(self._power_frame())

    @callback
    def async_advance_minute(self, now: datetime) -> None:
        """Advance the simulated tank by one minute in Home Assistant local time."""
        target = self._target_at(now)
        if target is not None and self._current_c < target and self._power_watts > 0:
            self._current_c = min(target, self._current_c + 0.1)
            self._heating_seconds += 60
        elif self._current_c > 20.0:
            self._current_c = max(20.0, self._current_c - 0.02)
        self._current_c = round(self._current_c, 2)
        self._recompute_power(now)
        self._transport.push(self._temp_frame())
        self._transport.push(self._power_frame())


@dataclass(frozen=True, slots=True)
class _SimScene:
    start: int
    end: int
    ramp: int
    weekdays: int
    levels: dict[str, int]


class FakeLedSimulator:
    """Simulates LED schedule output, ramps, curves, and snapshots over ``FakeTransport``."""

    def __init__(self, transport: FakeTransport, spec: LedSpec, *, power_limited: bool = False) -> None:
        """Bind the simulator to its owning transport and LED specification."""
        self._transport = transport
        self._spec = spec
        self._power_limited = power_limited
        self._ordered = sorted(spec.channels.items(), key=lambda item: item[1])
        self._color_by_channel = {channel: color for color, channel in self._ordered}
        self._brightness: dict[str, int] = dict.fromkeys(spec.channels, 0)
        self._auto_mode = False
        self._controller_mode = LedControllerMode.SCENE
        self._scene_settings: list[_SimScene] = []
        self._auto_curve_points: list[tuple[int, int, int]] = []
        self._dirty = False

    @property
    def simulated_levels(self) -> dict[str, int]:
        """Return simulated output as percentages, never hardware measurements."""
        return {color: self._percent(channel, self._brightness[color]) for color, channel in self._ordered}

    def _percent(self, channel: int, level: int) -> int:
        if self._power_limited:
            return level
        return min(100, round(level * 100 / self._spec.max_level(channel)))

    def _level(self, channel: int, percent: int) -> int:
        return percent if self._power_limited else self._spec.percent_to_level(channel, percent)

    def _handle_mode_subcommand(self, subcommand: int) -> None:
        if subcommand == 11:
            self._auto_mode = False
        elif subcommand == 3:
            self._controller_mode = LedControllerMode.CUSTOM_CURVE
            self._auto_mode = True
        elif subcommand == 18:
            self._controller_mode = LedControllerMode.SCENE
            self._auto_mode = True
        elif subcommand == 5:
            self._auto_curve_points.clear()
            if self._controller_mode is LedControllerMode.CUSTOM_CURVE:
                self._brightness = dict.fromkeys(self._spec.channels, 0)
        elif subcommand == 0x28:
            self._scene_settings.clear()
            if self._controller_mode is LedControllerMode.SCENE:
                self._brightness = dict.fromkeys(self._spec.channels, 0)
        else:
            return
        self._dirty = True

    def _handle_scene(self, payload: bytes) -> None:
        self._controller_mode = LedControllerMode.SCENE
        sh, sm, eh, em, ramp, weekdays = payload[:6]
        start = sh * 60 + sm
        end = (eh * 60 + em) or 1439
        ch_bytes = payload[6 : 6 + len(self._ordered)]
        if ch_bytes and all(byte == 255 for byte in ch_bytes):
            kept: list[_SimScene] = []
            for scene in self._scene_settings:
                if (scene.start, scene.end, scene.ramp) != (start, end, ramp):
                    kept.append(scene)
                elif remaining := scene.weekdays & ~weekdays:
                    kept.append(_SimScene(scene.start, scene.end, scene.ramp, remaining, scene.levels))
            self._scene_settings = kept
        else:
            kept = [
                _SimScene(scene.start, scene.end, scene.ramp, remaining, scene.levels)
                for scene in self._scene_settings
                if (remaining := scene.weekdays & ~weekdays)
            ]
            levels = dict.fromkeys(self._spec.channels, 0)
            for (color, ch), byte in zip(self._ordered, ch_bytes, strict=False):
                if byte != 255:
                    levels[color] = self._spec.from_wire_level(ch, byte)
            kept.append(_SimScene(start, end, ramp, weekdays, levels))
            self._scene_settings = kept
        self._dirty = True

    def _handle_auto_point(self, payload: bytes) -> None:
        self._controller_mode = LedControllerMode.CUSTOM_CURVE
        if self._spec.protocol is LedProtocol.SEA_LED and len(payload) >= 4:
            channel, hour, minute, wire = payload[:4]
            minutes = hour * 60 + minute
        elif len(payload) >= 3:
            channel, slot, wire = payload[:3]
            minutes = slot * 30
        else:
            return
        self._auto_curve_points.append((channel, minutes, self._spec.from_wire_level(channel, wire)))
        self._dirty = True

    def on_frame(self, frame: bytes) -> Sequence[bytes]:
        """Update simulated LED state from wire frames emitted by ``ChihirosDevice``."""
        if len(frame) < 7:
            return ()
        cmd, mode, payload = frame[0], frame[5], frame[6:-1]
        if cmd == 0x5A and mode == 4:
            self._dirty = True
            return (_RUNTIME_FRAME,)
        if cmd == 0x5A and mode == 7 and len(payload) >= 2:
            channel, wire = payload[:2]
            self._auto_mode = False
            if (color := self._color_by_channel.get(channel)) is not None:
                self._brightness[color] = self._spec.from_wire_level(channel, wire)
            self._dirty = True
        elif cmd == 0x5A and mode == 5 and len(payload) >= 1:
            self._handle_mode_subcommand(payload[0])
        elif cmd == 0x5A and mode == 6:
            self._handle_auto_point(payload)
        elif cmd == 0xA5 and mode == 25 and len(payload) >= 6:
            self._handle_scene(payload)
        elif cmd == 0x5A and mode == 15 and len(payload) >= 1:
            rpm = payload[0] * 20
            return (bytes([0x5B, 27, 0, 0, 0, 0x0B, (rpm >> 8) & 0xFF, rpm & 0xFF, 25, 0]),)
        return ()

    def after_batch(self) -> Sequence[bytes]:
        """Emit one snapshot notification after a mutated command batch."""
        if not self._dirty:
            return ()
        self._dirty = False
        now = dt_util.now()
        if self._auto_mode:
            self._brightness = self._levels_at(now)
        return (self._snapshot_frame(now),)

    @callback
    def async_start_simulation(self, mode: str | None, store: LightScheduleStore) -> None:
        """Restore simulated state from Home Assistant's command history."""
        self._controller_mode = store.auto_controller or LedControllerMode.SCENE
        self._restore_program(store)
        self._brightness.update(store.manual_levels)
        temporary_brightness = store.temporary.attributes.get("brightness")
        if store.temporary.active and isinstance(temporary_brightness, int):
            self._brightness = {color: self._level(channel, temporary_brightness) for color, channel in self._ordered}
        self._auto_mode = mode == "auto" and not store.temporary.active
        self._publish(dt_util.now())

    def _restore_program(self, store: LightScheduleStore) -> None:
        last = store.last_sent.attributes if store.last_sent else {}
        if store.saved_kind == "curve":
            self._auto_curve_points = [
                (int(channel), minute, self._level(int(channel), level))
                for channel, points in last["curve"].items()
                for minute, level in points
            ]
        elif store.managed_periods:
            periods = last.get("periods", store.managed_periods)
            self._scene_settings = [self._restore_scene(period) for period in periods]
        elif last.get("operation") == "add_schedule":
            self._scene_settings = [self._restore_scene(last["period"])]

    def _restore_scene(self, period: dict[str, Any]) -> _SimScene:
        brightness = period["levels"] if "levels" in period else period["brightness"]
        levels = dict.fromkeys(self._spec.channels, 0)
        if isinstance(brightness, int):
            primary = "white" if "white" in self._spec.channels else self._ordered[0][0]
            levels[primary] = self._level(self._spec.channels[primary], brightness)
        else:
            for color, level in brightness.items():
                levels[color] = self._level(self._spec.channels[color], level)
        start_time = time.fromisoformat(period["start"])
        end_time = time.fromisoformat(period["end"])
        weekdays = [WeekdaySelect(day) for day in period.get("weekdays", ["everyday"])]
        return _SimScene(
            start=start_time.hour * 60 + start_time.minute,
            end=(end_time.hour * 60 + end_time.minute) or 1439,
            ramp=period.get("ramp_up_minutes", 0),
            weekdays=encode_selected_weekdays(weekdays),
            levels=levels,
        )

    @staticmethod
    def _scene_applies(scene: _SimScene, now: datetime) -> bool:
        return bool(scene.weekdays & (1 << (6 - now.weekday())))

    def _scene_at(self, now: datetime) -> dict[str, int]:
        minute = now.hour * 60 + now.minute
        for scene in self._scene_settings:
            if self._scene_applies(scene, now) and scene.start <= minute < scene.end:
                factor = (
                    min(1.0, (minute - scene.start) / scene.ramp, (scene.end - minute) / scene.ramp)
                    if scene.ramp
                    else 1.0
                )
                return {color: round(level * factor) for color, level in scene.levels.items()}
        return dict.fromkeys(self._spec.channels, 0)

    def _curve_level(self, channel: int, minute: int) -> int:
        points = sorted({m % 1440: level for ch, m, level in self._auto_curve_points if ch == channel}.items())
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
        if self._controller_mode is LedControllerMode.CUSTOM_CURVE:
            minute = now.hour * 60 + now.minute
            return {color: self._curve_level(channel, minute) for color, channel in self._ordered}
        return self._scene_at(now)

    def _snapshot_minutes(self, now: datetime) -> list[int]:
        if self._controller_mode is LedControllerMode.CUSTOM_CURVE:
            return sorted({minute % 1440 for _, minute, _ in self._auto_curve_points})
        minutes: set[int] = set()
        for scene in self._scene_settings:
            if self._scene_applies(scene, now):
                minutes.update(
                    (
                        scene.start,
                        min(scene.start + scene.ramp, scene.end),
                        max(scene.start, scene.end - scene.ramp),
                        scene.end,
                    )
                )
        return sorted(minutes)

    def _snapshot_frame(self, now: datetime) -> bytes:
        header = [0x5B, 23, 0, 0, 0, 0xFE, *([0] * 19)]
        for minute in self._snapshot_minutes(now):
            levels = self._levels_at(now.replace(hour=minute // 60, minute=minute % 60))
            level = min(
                100,
                max(
                    (self._percent(ch, levels[color]) for color, ch in self._ordered),
                    default=0,
                ),
            )
            header.extend((minute // 60, minute % 60, level))
        return bytes(header)

    def _publish(self, now: datetime) -> None:
        if self._auto_mode:
            self._brightness = self._levels_at(now)
        self._transport.push(self._snapshot_frame(now))

    @callback
    def async_advance_minute(self, local_datetime: datetime) -> None:
        """Recalculate the simulated output at the supplied local time."""
        if self._auto_mode or (self._scene_settings and local_datetime.hour == local_datetime.minute == 0):
            self._publish(local_datetime)
