"""LED power estimates and channel limits matching the My Chihiros controls."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from operator import itemgetter
from types import MappingProxyType

from .led_timing import curve_level


def _segment_level(prev: tuple[int, int], nxt: tuple[int, int], minute: int) -> int:
    start, low = prev
    end, high = nxt
    if end < start:
        end += 1440
    if minute < start:
        minute += 1440
    span = end - start
    numerator = low * span + (high - low) * (minute - start)
    return (numerator + span // 2) // span


def _affected_segment_values(curve: list[tuple[int, int]], idx: int) -> list[tuple[int, int]]:
    n = len(curve)
    if n == 1:
        level = curve[0][1]
        return [(minute, level) for minute in range(1440)]
    if n == 2:
        return [(minute, curve_level(curve, minute)) for minute in range(1440)]
    prev = curve[idx - 1]
    cur = curve[idx]
    nxt = curve[(idx + 1) % n]
    left_span = (cur[0] - prev[0]) % 1440
    right_span = (nxt[0] - cur[0]) % 1440
    updates = [
        ((prev[0] + offset) % 1440, _segment_level(prev, cur, (prev[0] + offset) % 1440))
        for offset in range(1, left_span + 1)
    ]
    updates.extend(
        ((cur[0] + offset) % 1440, _segment_level(cur, nxt, (cur[0] + offset) % 1440))
        for offset in range(1, right_span)
    )
    return updates


@dataclass(frozen=True)
class ChannelPowerCurve:
    """Per-channel calibration used by the app's forward ``usedPowerCalc``."""

    v1: float
    v100: float
    v_max: float
    i100: float
    i_max: float
    max_level: int
    linear: bool = False

    def power_at(self, level: int) -> float:
        """Return estimated raw LED power in Watts at ``level``."""
        if level <= 0:
            return 0.0
        if self.linear:
            # NewVivid3 uses only the 100% calibration, even in overdrive.
            return self.v100 * self.i100 / 100.0 * level
        if level <= 100:
            voltage = self.v1 + (self.v100 - self.v1) / 99.0 * (level - 1)
            current = self.i100 / 100.0 * level
            return voltage * current
        span = self.max_level - 100
        voltage = self.v100 + (self.v_max - self.v100) / span * (level - 100)
        current = self.i100 + (self.i_max - self.i100) / span * (level - 100)
        return voltage * current

    @cached_property
    def minimum_watts(self) -> tuple[float, ...]:
        """Minimum slider budget per level; also used by the dashboard's draft previews."""
        if self.linear:
            return tuple(self.power_at(level) for level in range(self.max_level + 1))
        p1 = self.power_at(1)
        p100 = self.v100 * self.i100
        low = (p100 - p1) / 99
        low_steps = (0.0, p1, *(p1 + (level - 1.5) * low for level in range(2, min(self.max_level, 100) + 1)))
        if self.max_level <= 100:
            return low_steps
        high = (self.v_max * self.i_max - p100) / (self.max_level - 100)
        # Invert the app's two linear segments at their half steps. Exact
        # ties advance to the next level (Dart round), except the hard p1 gate.
        return (*low_steps, *(p100 + (level - 100.5) * high for level in range(101, self.max_level + 1)))

    def max_level_for_budget(self, budget: float) -> int:
        """Return the highest selectable slider level with the other channels fixed."""
        if self.linear:
            return min(self.max_level, max(0, math.floor(budget / self.power_at(1))))
        return bisect_right(self.minimum_watts, budget, lo=1) - 1


@dataclass(frozen=True)
class PowerEstimate:
    """Power-usage snapshot using the app's forward and display calculations."""

    raw_watts: float
    used_watts: int
    display_watts: int
    max_power: int
    max_show_power: int
    max_led_power: float
    remaining_raw_watts: float
    exceeds_limit: bool
    available_levels: Mapping[int, int]


@dataclass(frozen=True)
class LedPowerProfile:
    """Power-limit specification for a specific advertised LED model code."""

    max_power: int
    max_show_power: int
    power_constant: float
    power_loss: float
    channels: Mapping[int, ChannelPowerCurve]
    lower_power: int | None = None
    lower_show_power: int | None = None

    def __post_init__(self) -> None:
        """Freeze channel calibration curves."""
        object.__setattr__(self, "channels", MappingProxyType(dict(self.channels)))

    def active_limits(self, *, fan_present: bool | None = None) -> tuple[int, int]:
        """Return the display scale. VIVID III assumes no fan until it reports one."""
        if not fan_present and self.lower_power is not None and self.lower_show_power is not None:
            return self.lower_power, self.lower_show_power
        return self.max_power, self.max_show_power

    def max_led_power(self) -> float:
        """Return the nominal LED load before PSU overhead and fixed loss."""
        return self.max_power / (1.0 + self.power_constant) - self.power_loss

    def _assess(self, levels: Mapping[int, int], *, sliders: bool) -> tuple[float, bool, dict[int, int]]:
        """Compute slider ceilings only for display or a possible rounding exception."""
        watts = {ch: curve.power_at(levels.get(ch, 0)) for ch, curve in self.channels.items()}
        total = sum(watts.values())
        remaining = self.max_led_power() - total
        if not sliders and remaining >= 0:
            return total, False, {}
        available = {ch: curve.max_level_for_budget(remaining + watts[ch]) for ch, curve in self.channels.items()}
        # A complete blend has no edit order. Above the nominal budget, one
        # positive channel must be reachable as the final rounded slider edit.
        over = remaining < 0 and not any(
            not curve.linear and 0 < levels.get(ch, 0) <= available[ch] for ch, curve in self.channels.items()
        )
        return total, over, available

    def exceeds_limit(self, levels: Mapping[int, int]) -> bool:
        """Check a blend without calculating display watts."""
        return self._assess(levels, sliders=False)[1]

    def estimate_power(self, levels: Mapping[int, int], *, fan_present: bool | None = None) -> PowerEstimate:
        """Compute LED load, PSU draw and the independently scaled app display."""
        basis, display_max = self.active_limits(fan_present=fan_present)
        max_led = self.max_led_power()
        total_led, over, available = self._assess(levels, sliders=True)
        used_watts = math.ceil((total_led + self.power_loss) * (1.0 + self.power_constant)) if total_led else 0
        # The VIVID III ring rescales the already-rounded usage before showing watts.
        scaled = math.ceil(used_watts * (basis / self.max_power)) if basis != self.max_power else used_watts
        display_watts = math.ceil(scaled / basis * display_max)
        return PowerEstimate(
            raw_watts=total_led,
            used_watts=used_watts,
            display_watts=display_watts,
            max_power=self.max_power,
            max_show_power=display_max,
            max_led_power=max_led,
            remaining_raw_watts=max_led - total_led,
            exceeds_limit=over,
            available_levels=MappingProxyType(available),
        )

    def available_levels(self, levels: Mapping[int, int]) -> dict[int, int]:
        """Return app slider ceilings without redistributing the other channels."""
        return self._assess(levels, sliders=True)[2]

    def validate_curve(self, points: Sequence[tuple[int, int, int]]) -> Sequence[tuple[int, int, int]]:
        """Validate daily interpolation and return the points in their original order.

        Times and levels use the same daily interpolation as the power sensor.
        Individual channel, time and level limits are validated by the driver.
        """
        self._validate_curve(points)
        return points

    def _validate_curve(self, points: Sequence[tuple[int, int, int]]) -> bool:
        """Validate a curve and report whether even simultaneous peaks fit."""
        by_channel: dict[int, dict[int, int]] = {}
        for channel, minute, level in points:
            channel_points = by_channel.setdefault(channel, {})
            minute %= 1440
            if minute in channel_points:
                raise ValueError(f"Duplicate auto curve point for channel {channel} at minute {minute}")
            channel_points[minute] = level

        # Most curves fit even if every channel peaks at once.
        peaks = {channel: max(values.values()) for channel, values in by_channel.items()}
        if not self.exceeds_limit(peaks):
            return True

        curves = {channel: sorted(channel_points.items()) for channel, channel_points in by_channel.items()}
        for minute in range(1440):
            levels = {channel: curve_level(curve, minute) for channel, curve in curves.items()}
            self.validate_levels(levels)

        return False

    def _prefix_minute_exceeds(
        self,
        minute: int,
        levels_by_ch: Mapping[int, list[int]],
        watts_by_ch: Mapping[int, list[float]],
        total: float,
    ) -> bool:
        remaining = self.max_led_power() - total
        if remaining >= 0:
            return False
        for ch, curve in self.channels.items():
            if curve.linear or ch not in levels_by_ch:
                continue
            if 0 < levels_by_ch[ch][minute] <= curve.max_level_for_budget(remaining + watts_by_ch[ch][minute]):
                return False
        return True

    def _seed_prefix_state(
        self, curves: Mapping[int, list[tuple[int, int]]]
    ) -> tuple[dict[int, list[int]], dict[int, list[float]], list[float]]:
        levels_by_ch: dict[int, list[int]] = {}
        watts_by_ch: dict[int, list[float]] = {}
        total_watts = [0.0] * 1440
        for ch, curve in curves.items():
            if ch not in self.channels:
                continue
            channel_curve = self.channels[ch]
            levels = [curve_level(curve, minute) for minute in range(1440)]
            watts = [channel_curve.power_at(level) for level in levels]
            levels_by_ch[ch] = levels
            watts_by_ch[ch] = watts
            for minute in range(1440):
                total_watts[minute] += watts[minute]
        return levels_by_ch, watts_by_ch, total_watts

    def _apply_curve_updates(
        self,
        ch: int,
        curve: list[tuple[int, int]],
        idx: int,
        levels_by_ch: dict[int, list[int]],
        watts_by_ch: dict[int, list[float]],
        total_watts: list[float],
    ) -> bool:
        if ch not in self.channels:
            return False
        channel_curve = self.channels[ch]
        levels = levels_by_ch.setdefault(ch, [0] * 1440)
        watts = watts_by_ch.setdefault(ch, [0.0] * 1440)
        max_led = self.max_led_power()
        for minute, new_level in _affected_segment_values(curve, idx):
            if new_level == levels[minute]:
                continue
            new_watts = channel_curve.power_at(new_level)
            total_watts[minute] += new_watts - watts[minute]
            levels[minute] = new_level
            watts[minute] = new_watts
            if total_watts[minute] > max_led and self._prefix_minute_exceeds(
                minute, levels_by_ch, watts_by_ch, total_watts[minute]
            ):
                return True
        return False

    def safe_curve_upload(self, points: Sequence[tuple[int, int, int]]) -> Sequence[tuple[int, int, int]]:
        """Keep caller order unless an interrupted upload could exceed the budget."""
        if self._validate_curve(points):
            return points
        curves: dict[int, list[tuple[int, int]]] = {}
        peaks: dict[int, int] = {}
        seeded: tuple[dict[int, list[int]], dict[int, list[float]], list[float]] | None = None
        for channel, raw_minute, level in points[:-1]:
            minute = raw_minute % 1440
            curve = curves.setdefault(channel, [])
            idx = bisect_right(curve, minute, key=itemgetter(0))
            curve.insert(idx, (minute, level))
            peaks[channel] = max(peaks.get(channel, 0), level)
            if seeded is None:
                if not self.exceeds_limit(peaks):
                    continue
                seeded = self._seed_prefix_state(curves)
                levels_by_ch, watts_by_ch, total_watts = seeded
                if any(self._prefix_minute_exceeds(m, levels_by_ch, watts_by_ch, total_watts[m]) for m in range(1440)):
                    return sorted(points, key=lambda point: point[2])
            elif self._apply_curve_updates(channel, curve, idx, *seeded):
                # Adding a point at or above both adjacent levels can only raise
                # interpolation. Each low-to-high prefix is bounded by the final curve.
                return sorted(points, key=lambda point: point[2])
        return points

    def validate_levels(self, levels: Mapping[int, int]) -> None:
        """Reject blends outside the model's app-compatible power envelope."""
        if self.exceeds_limit(levels):
            estimate = self.estimate_power(levels)
            raise ValueError(
                f"Requested channel levels exceed power limit "
                f"({estimate.used_watts}W / {estimate.max_power}W; "
                f"raw {estimate.raw_watts:.2f}W > {estimate.max_led_power:.2f}W)"
            )
