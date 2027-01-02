"""LED power estimates and channel limits matching the My Chihiros controls."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from operator import itemgetter
from types import MappingProxyType

_FIRST = itemgetter(0)
_BLOCK_SIZE = 30
_BLOCK_COUNT = 1440 // _BLOCK_SIZE


def _rasterize_segment(levels: list[int], start: int, low: int, end: int, high: int) -> None:
    """Fill ``levels[m % 1440]`` for ``m`` in ``[start, end)``."""
    span = end - start
    if low == high:
        if end <= 1440:
            levels[start:end] = [low] * span
        else:
            levels[start:1440] = [low] * (1440 - start)
            levels[0 : end - 1440] = [low] * (end - 1440)
        return
    delta = high - low
    num = low * span + (span >> 1)
    if end <= 1440:
        for minute in range(start, end):
            levels[minute] = num // span
            num += delta
        return
    for minute in range(start, 1440):
        levels[minute] = num // span
        num += delta
    for minute in range(0, end - 1440):
        levels[minute] = num // span
        num += delta


def _rasterize_curve(curve: Sequence[tuple[int, int]]) -> list[int]:
    """Rasterize a sorted daily curve into 1440 per-minute levels without binary search."""
    n = len(curve)
    if n == 0:
        return [0] * 1440
    if n == 1:
        return [curve[0][1]] * 1440
    levels = [0] * 1440
    for idx in range(n):
        start, low = curve[idx]
        end, high = curve[(idx + 1) % n]
        if end <= start:
            end += 1440
        _rasterize_segment(levels, start, low, end, high)
    return levels


def _channel_watts(curve: ChannelPowerCurve, levels: list[int]) -> list[float]:
    """Map rasterized levels to watts, falling back cleanly for out-of-range levels."""
    pt = curve._power_table
    max_lvl = curve.max_level
    if min(levels) >= 0 and max(levels) <= max_lvl:
        return [pt[level] for level in levels]
    return [curve.power_at(level) for level in levels]


def _accumulate_channel_watts(curve: ChannelPowerCurve, levels: list[int], total_watts: list[float]) -> None:
    """Add one channel's per-minute watts into ``total_watts``."""
    pt = curve._power_table
    max_lvl = curve.max_level
    if min(levels) >= 0 and max(levels) <= max_lvl:
        for minute, level in enumerate(levels):
            if level > 0:
                total_watts[minute] += pt[level]
        return
    for minute, level in enumerate(levels):
        if level > 0:
            total_watts[minute] += curve.power_at(level)


def _block_maxima(values: list[float]) -> list[float]:
    """Return 30-minute block maxima over a 1440-element array."""
    return [max(values[offset : offset + _BLOCK_SIZE]) for offset in range(0, 1440, _BLOCK_SIZE)]


def _range_block_max(block_max: list[float], start: int, end: int) -> float:
    """Return an upper bound on ``other_watts`` over ``[start, end)`` (may wrap past 1440)."""
    if end <= 1440:
        return max(block_max[start // _BLOCK_SIZE : (end - 1) // _BLOCK_SIZE + 1])
    first = max(block_max[start // _BLOCK_SIZE : _BLOCK_COUNT]) if start < 1440 else 0.0
    second = max(block_max[0 : (end - 1441) // _BLOCK_SIZE + 1])
    return first if first >= second else second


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

    def _compute_power_at(self, level: int) -> float:
        """Compute raw LED power in Watts at ``level`` without table lookup."""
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
    def _power_table(self) -> tuple[float, ...]:
        """Precomputed raw LED power for every integer level ``0..max_level``."""
        return tuple(self._compute_power_at(level) for level in range(self.max_level + 1))

    def power_at(self, level: int) -> float:
        """Return estimated raw LED power in Watts at ``level``."""
        if 0 <= level <= self.max_level:
            return self._power_table[level]
        return self._compute_power_at(level)

    @cached_property
    def minimum_watts(self) -> tuple[float, ...]:
        """Minimum slider budget per level; also used by the dashboard's draft previews."""
        if self.linear:
            return self._power_table
        p1 = self._power_table[1]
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
            return min(self.max_level, max(0, math.floor(budget / self._power_table[1])))
        return bisect_right(self.minimum_watts, budget, lo=1) - 1


@dataclass(frozen=True, slots=True)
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


@dataclass
class _PrefixState:
    """Mutable per-minute state used while verifying curve upload prefixes."""

    levels_by_ch: dict[int, list[int]]
    watts_by_ch: dict[int, list[float]]
    total_watts: list[float]
    active_ch: int | None = None
    other_watts: list[float] | None = None
    other_block_max: list[float] | None = None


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
        """Freeze channel calibration curves and precompute hot lookup fields."""
        channels = MappingProxyType(dict(self.channels))
        items = tuple(channels.items())
        object.__setattr__(self, "channels", channels)
        object.__setattr__(self, "_channel_items", items)
        object.__setattr__(self, "_non_linear_channels", tuple((ch, c) for ch, c in items if not c.linear))
        object.__setattr__(self, "_max_led_power", self.max_power / (1.0 + self.power_constant) - self.power_loss)

    def active_limits(self, *, fan_present: bool | None = None) -> tuple[int, int]:
        """Return the display scale. VIVID III assumes no fan until it reports one."""
        if not fan_present and self.lower_power is not None and self.lower_show_power is not None:
            return self.lower_power, self.lower_show_power
        return self.max_power, self.max_show_power

    def max_led_power(self) -> float:
        """Return the nominal LED load before PSU overhead and fixed loss."""
        return self._max_led_power  # type: ignore[attr-defined]

    def _assess(self, levels: Mapping[int, int], *, sliders: bool) -> tuple[float, bool, dict[int, int]]:
        """Compute slider ceilings only for display or a possible rounding exception."""
        channel_items: tuple[tuple[int, ChannelPowerCurve], ...] = self._channel_items  # type: ignore[attr-defined]
        max_led: float = self._max_led_power  # type: ignore[attr-defined]
        if not sliders:
            total = 0.0
            for ch, curve in channel_items:
                level = levels.get(ch, 0)
                if level > 0:
                    total += curve.power_at(level)
            if total <= max_led:
                return total, False, {}
        watts = {ch: curve.power_at(levels.get(ch, 0)) for ch, curve in channel_items}
        total = sum(watts.values())
        remaining = max_led - total
        available = {ch: curve.max_level_for_budget(remaining + watts[ch]) for ch, curve in channel_items}
        # A complete blend has no edit order. Above the nominal budget, one
        # positive channel must be reachable as the final rounded slider edit.
        over = remaining < 0 and not any(
            not curve.linear and 0 < levels.get(ch, 0) <= available[ch] for ch, curve in channel_items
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

        levels_by_ch: dict[int, list[int]] = {}
        total_watts = [0.0] * 1440
        for channel, channel_points in by_channel.items():
            levels = _rasterize_curve(sorted(channel_points.items()))
            levels_by_ch[channel] = levels
            if (curve := self.channels.get(channel)) is not None:
                _accumulate_channel_watts(curve, levels, total_watts)

        max_led: float = self._max_led_power  # type: ignore[attr-defined]
        for minute, total in enumerate(total_watts):
            if total > max_led:
                self.validate_levels({ch: ch_levels[minute] for ch, ch_levels in levels_by_ch.items()})

        return False

    def _prefix_minute_exceeds(
        self,
        minute: int,
        levels_by_ch: Mapping[int, list[int]],
        watts_by_ch: Mapping[int, list[float]],
        total: float,
        override: tuple[int, int, float] | None = None,
    ) -> bool:
        remaining = self._max_led_power - total  # type: ignore[attr-defined]
        if remaining >= 0:
            return False
        non_linear: tuple[tuple[int, ChannelPowerCurve], ...] = self._non_linear_channels  # type: ignore[attr-defined]
        for ch, curve in non_linear:
            if override is not None and ch == override[0]:
                level, ch_watts = override[1], override[2]
            elif ch in levels_by_ch:
                level, ch_watts = levels_by_ch[ch][minute], watts_by_ch[ch][minute]
            else:
                continue
            if 0 < level <= curve.max_level_for_budget(remaining + ch_watts):
                return False
        return True

    def _seed_prefix_state(self, curves: Mapping[int, list[tuple[int, int]]]) -> _PrefixState:
        levels_by_ch: dict[int, list[int]] = {}
        watts_by_ch: dict[int, list[float]] = {}
        total_watts = [0.0] * 1440
        for ch, curve in curves.items():
            if (channel_curve := self.channels.get(ch)) is None:
                continue
            levels = _rasterize_curve(curve)
            watts = _channel_watts(channel_curve, levels)
            levels_by_ch[ch] = levels
            watts_by_ch[ch] = watts
            for minute, w in enumerate(watts):
                if w:
                    total_watts[minute] += w
        return _PrefixState(levels_by_ch, watts_by_ch, total_watts)

    def _materialize_active(self, state: _PrefixState, curves: Mapping[int, list[tuple[int, int]]]) -> None:
        ch = state.active_ch
        if ch is None:
            return
        other = state.other_watts
        assert other is not None
        levels = _rasterize_curve(curves[ch])
        watts = _channel_watts(self.channels[ch], levels)
        state.levels_by_ch[ch] = levels
        state.watts_by_ch[ch] = watts
        state.total_watts = [o + w for o, w in zip(other, watts, strict=True)]
        state.active_ch = None
        state.other_watts = None
        state.other_block_max = None

    def _activate_lazy_channel(self, state: _PrefixState, ch: int) -> None:
        old_watts = state.watts_by_ch.get(ch)
        if old_watts is not None:
            other = [t - w for t, w in zip(state.total_watts, old_watts, strict=True)]
        else:
            other = state.total_watts.copy()
        state.active_ch = ch
        state.other_watts = other
        state.other_block_max = _block_maxima(other)

    def _check_lazy_segment(
        self,
        ch: int,
        channel_curve: ChannelPowerCurve,
        start: int,
        low: int,
        end: int,
        high: int,
        offset_start: int,
        offset_end: int,
        state: _PrefixState,
    ) -> bool:
        other = state.other_watts
        block_max = state.other_block_max
        assert other is not None and block_max is not None
        max_led: float = self._max_led_power  # type: ignore[attr-defined]
        pt = channel_curve._power_table
        in_table = 0 <= low <= channel_curve.max_level and 0 <= high <= channel_curve.max_level
        w_low = pt[low] if in_table else channel_curve.power_at(low)
        w_high = pt[high] if in_table else channel_curve.power_at(high)
        seg_max_w = w_low if w_low >= w_high else w_high
        if _range_block_max(block_max, start + offset_start, start + offset_end) + seg_max_w <= max_led:
            return False
        span = end - start
        delta = high - low
        num = low * span + (span >> 1) + delta * offset_start
        for offset in range(offset_start, offset_end):
            minute = (start + offset) % 1440
            level = num // span
            num += delta
            w = pt[level] if in_table else channel_curve.power_at(level)
            total = other[minute] + w
            if total > max_led and self._prefix_minute_exceeds(
                minute, state.levels_by_ch, state.watts_by_ch, total, (ch, level, w)
            ):
                return True
        return False

    def _check_lazy_insert(self, ch: int, curve: list[tuple[int, int]], idx: int, state: _PrefixState) -> bool:
        channel_curve = self.channels[ch]
        n = len(curve)
        if n == 1:
            level = curve[0][1]
            w = channel_curve.power_at(level)
            other = state.other_watts
            block_max = state.other_block_max
            assert other is not None and block_max is not None
            max_led: float = self._max_led_power  # type: ignore[attr-defined]
            if max(block_max) + w <= max_led:
                return False
            return any(
                other[m] + w > max_led
                and self._prefix_minute_exceeds(m, state.levels_by_ch, state.watts_by_ch, other[m] + w, (ch, level, w))
                for m in range(1440)
            )
        prev_m, prev_l = curve[idx - 1]
        cur_m, cur_l = curve[idx]
        nxt_m, nxt_l = curve[(idx + 1) % n]
        left_end = cur_m if cur_m > prev_m else cur_m + 1440
        if self._check_lazy_segment(
            ch, channel_curve, prev_m, prev_l, left_end, cur_l, 1, left_end - prev_m + 1, state
        ):
            return True
        right_end = nxt_m if nxt_m > cur_m else nxt_m + 1440
        if right_end - cur_m > 1:
            return self._check_lazy_segment(
                ch, channel_curve, cur_m, cur_l, right_end, nxt_l, 1, right_end - cur_m, state
            )
        return False

    def _update_eager_segment(
        self,
        ch: int,
        channel_curve: ChannelPowerCurve,
        start: int,
        low: int,
        end: int,
        high: int,
        offset_start: int,
        offset_end: int,
        state: _PrefixState,
    ) -> bool:
        levels = state.levels_by_ch[ch]
        watts = state.watts_by_ch[ch]
        total_watts = state.total_watts
        max_led: float = self._max_led_power  # type: ignore[attr-defined]
        pt = channel_curve._power_table
        in_table = 0 <= low <= channel_curve.max_level and 0 <= high <= channel_curve.max_level
        span = end - start
        delta = high - low
        num = low * span + (span >> 1) + delta * offset_start
        for offset in range(offset_start, offset_end):
            minute = (start + offset) % 1440
            new_level = num // span
            num += delta
            if new_level == levels[minute]:
                continue
            new_watts = pt[new_level] if in_table else channel_curve.power_at(new_level)
            total = total_watts[minute] + new_watts - watts[minute]
            total_watts[minute] = total
            levels[minute] = new_level
            watts[minute] = new_watts
            if total > max_led and self._prefix_minute_exceeds(minute, state.levels_by_ch, state.watts_by_ch, total):
                return True
        return False

    def _apply_eager_insert(self, ch: int, curve: list[tuple[int, int]], idx: int, state: _PrefixState) -> bool:
        channel_curve = self.channels[ch]
        state.levels_by_ch.setdefault(ch, [0] * 1440)
        state.watts_by_ch.setdefault(ch, [0.0] * 1440)
        n = len(curve)
        if n == 1:
            return self._update_eager_segment(ch, channel_curve, 0, curve[0][1], 1440, curve[0][1], 0, 1440, state)
        prev_m, prev_l = curve[idx - 1]
        cur_m, cur_l = curve[idx]
        nxt_m, nxt_l = curve[(idx + 1) % n]
        if prev_l == cur_l == nxt_l and n >= 3:
            return False
        left_end = cur_m if cur_m > prev_m else cur_m + 1440
        if self._update_eager_segment(
            ch, channel_curve, prev_m, prev_l, left_end, cur_l, 1, left_end - prev_m + 1, state
        ):
            return True
        right_end = nxt_m if nxt_m > cur_m else nxt_m + 1440
        if right_end - cur_m > 1:
            return self._update_eager_segment(
                ch, channel_curve, cur_m, cur_l, right_end, nxt_l, 1, right_end - cur_m, state
            )
        return False

    def _apply_seeded_point(
        self,
        ch: int,
        curve: list[tuple[int, int]],
        idx: int,
        curves: Mapping[int, list[tuple[int, int]]],
        state: _PrefixState,
        same_as_next: bool,
    ) -> bool:
        if ch not in self.channels:
            return False
        if state.active_ch == ch:
            return self._check_lazy_insert(ch, curve, idx, state)
        if state.active_ch is not None:
            self._materialize_active(state, curves)
        if same_as_next:
            self._activate_lazy_channel(state, ch)
            return self._check_lazy_insert(ch, curve, idx, state)
        return self._apply_eager_insert(ch, curve, idx, state)

    def safe_curve_upload(self, points: Sequence[tuple[int, int, int]]) -> Sequence[tuple[int, int, int]]:
        """Keep caller order unless an interrupted upload could exceed the budget."""
        if self._validate_curve(points):
            return points
        curves: dict[int, list[tuple[int, int]]] = {}
        peaks: dict[int, int] = {}
        peak_watts = 0.0
        max_led: float = self._max_led_power  # type: ignore[attr-defined]
        state: _PrefixState | None = None
        last_idx = len(points) - 1
        for pos in range(last_idx):
            channel, raw_minute, level = points[pos]
            minute = raw_minute % 1440
            curve = curves.setdefault(channel, [])
            if not curve or minute > curve[-1][0]:
                idx = len(curve)
                curve.append((minute, level))
            else:
                idx = bisect_right(curve, minute, key=_FIRST)
                curve.insert(idx, (minute, level))
            if state is None:
                prev_peak = peaks.get(channel, 0)
                if level > prev_peak:
                    peaks[channel] = level
                    if (ch_curve := self.channels.get(channel)) is not None:
                        peak_watts += ch_curve.power_at(level) - ch_curve.power_at(prev_peak)
                if peak_watts <= max_led or not self.exceeds_limit(peaks):
                    continue
                state = self._seed_prefix_state(curves)
                if any(
                    state.total_watts[m] > max_led
                    and self._prefix_minute_exceeds(m, state.levels_by_ch, state.watts_by_ch, state.total_watts[m])
                    for m in range(1440)
                ):
                    return sorted(points, key=lambda point: point[2])
            else:
                same_as_next = pos + 1 < last_idx and points[pos + 1][0] == channel
                if self._apply_seeded_point(channel, curve, idx, curves, state, same_as_next):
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
