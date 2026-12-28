"""LED power models with app-compatible estimates and conservative safety limits."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class ChannelPowerCurve:
    """Per-channel calibration used by the app's forward ``usedPowerCalc``."""

    v1: float
    v100: float
    v_max: float
    i100: float
    i_max: float
    max_level: int
    curve_max_level: int | None = None

    @property
    def _effective_curve_max(self) -> int:
        return self.max_level if self.curve_max_level is None else self.curve_max_level

    def power_at(self, level: int) -> float:
        """Return estimated raw LED power in Watts at ``level``."""
        if level <= 0:
            return 0.0
        if level <= 100:
            voltage = self.v1 + (self.v100 - self.v1) / 99.0 * (level - 1)
            current = self.i100 / 100.0 * level
            return voltage * current
        span = self._effective_curve_max - 100
        voltage = self.v100 + (self.v_max - self.v100) / span * (level - 100)
        current = self.i100 + (self.i_max - self.i100) / span * (level - 100)
        return voltage * current

    def max_level_for_budget(self, budget: float) -> int:
        """Return the app's approximate linear inverse, which is not a safety ceiling."""
        p1 = self.v1 * (self.i100 / 100.0)
        p100 = self.v100 * self.i100
        p_max = self.v_max * self.i_max
        slope_low = (p100 - p1) / 99.0
        slope_high = (p_max - p100) / (self._effective_curve_max - 100)
        if p1 > budget:
            return 0
        if budget >= p_max:
            return self.max_level
        if budget >= p100:
            return min(self.max_level, 100 + round((budget - p100) / slope_high))
        return 1 + round((budget - p1) / slope_low)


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

    @property
    def exceeds_limit(self) -> bool:
        """Return whether the raw LED draw exceeds the active power budget."""
        return self.raw_watts > self.max_led_power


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

    @property
    def supports_lower_power_mode(self) -> bool:
        """Return whether this model has a secondary reduced power budget (e.g. Vivid 3)."""
        return self.lower_power is not None and self.lower_show_power is not None

    def active_limits(self, *, lower_power_mode: bool = False) -> tuple[int, int]:
        """Return the active ``(max_power, max_show_power)`` pair."""
        if lower_power_mode and self.lower_power is not None and self.lower_show_power is not None:
            return (self.lower_power, self.lower_show_power)
        return (self.max_power, self.max_show_power)

    def max_led_power(self, *, lower_power_mode: bool = False) -> float:
        """Return maximum raw LED load in Watts before PSU overhead and fixed loss."""
        active_max, _ = self.active_limits(lower_power_mode=lower_power_mode)
        return active_max / (1.0 + self.power_constant) - self.power_loss

    def estimate_power(self, levels: Mapping[int, int], *, lower_power_mode: bool = False) -> PowerEstimate:
        """Compute total, PSU-adjusted, and displayed power matching the vendor app."""
        active_max, active_show = self.active_limits(lower_power_mode=lower_power_mode)
        max_led = active_max / (1.0 + self.power_constant) - self.power_loss
        total_led = sum(curve.power_at(levels.get(ch, 0)) for ch, curve in self.channels.items())
        if total_led > 0.0:
            used_watts = math.ceil((total_led + self.power_loss) * (1.0 + self.power_constant))
        else:
            used_watts = 0
        display_watts = math.ceil(used_watts / active_max * active_show) if active_max > 0 else 0
        return PowerEstimate(
            raw_watts=total_led,
            used_watts=used_watts,
            display_watts=display_watts,
            max_power=active_max,
            max_show_power=active_show,
            max_led_power=max_led,
            remaining_raw_watts=max_led - total_led,
        )

    def available_levels(self, levels: Mapping[int, int], *, lower_power_mode: bool = False) -> dict[int, int]:
        """Return safe channel ceilings, or zero when other channels already exceed the budget.

        Unlike the app's approximate linear inverse, these ceilings use the forward power curve.
        """
        max_led = self.max_led_power(lower_power_mode=lower_power_mode)
        per_channel = {ch: curve.power_at(levels.get(ch, 0)) for ch, curve in self.channels.items()}
        result = {}
        for ch, curve in self.channels.items():
            other_power = sum(power for other, power in per_channel.items() if other != ch)
            low, high = 0, curve.max_level
            while low < high:
                mid = (low + high + 1) // 2
                if other_power + curve.power_at(mid) <= max_led:
                    low = mid
                else:
                    high = mid - 1
            result[ch] = low
        return result

    def validate_curve(self, points: Sequence[tuple[int, int, int]], *, lower_power_mode: bool = False) -> None:
        """Reject ambiguous points and unsafe daily interpolated raw channel levels.

        Times wrap at midnight as in the simulator. Interpolated levels are rounded
        upward to conservatively cover the simulator's nearest-integer rounding.
        Individual channel, time and level limits are validated by the driver.
        """
        by_channel: dict[int, dict[int, int]] = {}
        for channel, minute, level in points:
            channel_points = by_channel.setdefault(channel, {})
            minute %= 1440
            if minute in channel_points:
                raise ValueError(f"Duplicate auto curve point for channel {channel} at minute {minute}")
            channel_points[minute] = level

        # Most curves fit even if every channel peaks at once.
        peaks = {channel: max(values.values()) for channel, values in by_channel.items()}
        if not self.estimate_power(peaks, lower_power_mode=lower_power_mode).exceeds_limit:
            return

        curves = {channel: sorted(channel_points.items()) for channel, channel_points in by_channel.items()}
        times = {channel: [minute for minute, _ in curve] for channel, curve in curves.items()}
        for minute in range(1440):
            levels = {}
            for channel, curve in curves.items():
                if len(curve) == 1:
                    levels[channel] = curve[0][1]
                    continue
                index = bisect_right(times[channel], minute)
                start_time, start_level = curve[index - 1]
                end_time, end_level = curve[index % len(curve)]
                if index == 0:
                    start_time -= 1440
                elif index == len(curve):
                    end_time += 1440
                span = end_time - start_time
                numerator = start_level * span + (end_level - start_level) * (minute - start_time)
                levels[channel] = (numerator + span - 1) // span
            self.validate_levels(levels, lower_power_mode=lower_power_mode)

    def validate_levels(self, levels: Mapping[int, int], *, lower_power_mode: bool = False) -> None:
        """Raise ``ValueError`` if ``levels`` exceed the active power limit."""
        estimate = self.estimate_power(levels, lower_power_mode=lower_power_mode)
        if estimate.exceeds_limit:
            raise ValueError(
                f"Requested channel levels exceed power limit "
                f"({estimate.used_watts}W / {estimate.max_power}W; "
                f"raw {estimate.raw_watts:.2f}W > {estimate.max_led_power:.2f}W)"
            )


_CurveParams = tuple[float, float, float, float, float, int] | tuple[float, float, float, float, float, int, int]


def _profile(
    max_power: int,
    max_show_power: int,
    power_constant: float,
    power_loss: float,
    curves: tuple[_CurveParams, ...],
    *,
    lower_power: int | None = None,
    lower_show_power: int | None = None,
) -> LedPowerProfile:
    channels = {index: ChannelPowerCurve(*params) for index, params in enumerate(curves)}
    return LedPowerProfile(
        max_power=max_power,
        max_show_power=max_show_power,
        power_constant=power_constant,
        power_loss=power_loss,
        channels=channels,
        lower_power=lower_power,
        lower_show_power=lower_show_power,
    )


# Authoritative per-code power profiles combining cloud all_metadata.json values
# with device_offline.dart curves for WRGB II Pro and WRGB II Slim (DYSL60).
POWER_PROFILES: MappingProxyType[str, LedPowerProfile] = MappingProxyType(
    {
        "DYWPRO30": _profile(
            36,
            37,
            0.09,
            2.0,
            (
                (11.65, 19.03, 21.46, 0.427, 0.585, 140),
                (18.59, 25.01, 26.45, 0.495, 0.628, 140),
                (22.9, 26.65, 29.57, 0.186, 0.35, 140),
                (21.2, 26.7, 29.32, 0.204, 0.315, 140),
            ),
        ),
        "DYWPRO45": _profile(
            52,
            54,
            0.0,
            3.4,
            (
                (12.97, 19.25, 21.44, 0.687, 0.952, 140),
                (18.91, 25.2, 26.46, 0.744, 0.917, 140),
                (23.1, 27.55, 28.4, 0.29, 0.357, 140),
                (22.44, 27.29, 29.05, 0.317, 0.451, 140),
            ),
        ),
        "DYWPRO60": _profile(
            68,
            72,
            0.0,
            5.05,
            (
                (13.41, 19.57, 22.07, 0.799, 1.155, 140),
                (18.73, 25.75, 26.98, 1.033, 1.251, 140),
                (23.09, 27.83, 28.85, 0.373, 0.469, 140),
                (22.91, 27.06, 29.48, 0.382, 0.631, 140),
            ),
        ),
        "DYWPRO80": _profile(
            90,
            98,
            0.0,
            6.01,
            (
                (14.22, 19.74, 22.05, 1.135, 1.747, 140),
                (19.05, 25.68, 27.85, 1.354, 1.879, 140),
                (23.11, 27.19, 29.15, 0.482, 0.744, 140),
                (23.1, 26.92, 29.92, 0.51, 0.953, 140),
            ),
        ),
        "DYWPRO90": _profile(
            100,
            108,
            0.0,
            5.01,
            (
                (14.51, 20.2, 21.86, 1.254, 1.675, 140),
                (19.03, 25.81, 27.37, 1.468, 1.884, 140),
                (23.26, 27.66, 29.03, 0.544, 0.737, 140),
                (23.28, 27.46, 29.67, 0.61, 0.972, 140),
            ),
        ),
        "DYWPR120": _profile(
            127,
            138,
            0.0,
            7.5,
            (
                (14.45, 20.08, 21.87, 1.626, 2.238, 140),
                (18.97, 25.44, 27.62, 1.85, 2.617, 140),
                (23.1, 27.5, 28.9, 0.711, 0.979, 140),
                (23.31, 27.23, 29.67, 0.742, 1.266, 140),
            ),
        ),
        "DYSL60": _profile(
            50,
            50,
            0.0,
            3.94,
            (
                (14.89, 20.38, 21.95, 0.69, 0.9, 139),
                (19.88, 26.72, 28.24, 0.871, 1.12, 115),
                (23.88, 28.14, 28.81, 0.31, 0.366, 136),
            ),
        ),
        "DYNCRGP": _profile(
            17,
            20,
            0.0,
            1.564,
            (
                (13.09, 18.16, 19.8, 0.29, 0.392, 140),
                (18.88, 23.01, 25.5, 0.308, 0.532, 140),
                (22.85, 26.12, 27.39, 0.118, 0.182, 140),
            ),
        ),
        "DYNXSP": _profile(
            75,
            75,
            0.23,
            0.92,
            (
                (12.31, 18.67, 21.01, 1.024, 1.46, 140),
                (19.52, 25.02, 26.53, 1.131, 1.548, 140),
                (23.29, 26.68, 27.78, 0.475, 0.645, 140),
            ),
        ),
        "DYMNC": _profile(
            15,
            15,
            0.0,
            0.24,
            (
                (1.22, 2.46, 4.19, 1.0, 1.1, 140),
                (1.63, 3.64, 5.78, 1.0, 1.1, 140),
                (1.42, 2.43, 5.14, 1.0, 1.1, 140),
                (7.74, 6.22, 11.83, 1.0, 1.1, 140),
            ),
        ),
        "DYU550": _profile(
            23,
            28,
            0.0,
            0.81,
            (
                (14.7, 19.01, 21.01, 0.338, 0.472, 140),
                (20.01, 25.4, 28.01, 0.36, 0.55, 140),
                (23.7, 26.9, 29.08, 0.107, 0.19, 140),
                (23.6, 25.1, 29.2, 0.149, 0.528, 140),
            ),
        ),
        "DYU600": _profile(
            23,
            29,
            0.0,
            0.08,
            (
                (14.7, 19.2, 20.9, 0.35, 0.48, 140),
                (20.01, 25.4, 28.01, 0.373, 0.553, 140),
                (23.7, 27.0, 29.0, 0.103, 0.185, 140),
                (23.6, 25.6, 30.02, 0.154, 0.508, 140),
            ),
        ),
        "DYU700": _profile(
            29,
            33,
            0.0,
            0.68,
            (
                (14.7, 18.5, 20.9, 0.424, 0.641, 140),
                (20.01, 24.7, 28.47, 0.478, 0.9, 140),
                (23.7, 26.5, 29.5, 0.143, 0.3, 140),
                (23.6, 25.7, 29.5, 0.19, 0.55, 140),
            ),
        ),
        "DYU800": _profile(
            30,
            36,
            0.0,
            0.35,
            (
                (14.7, 18.9, 21.01, 0.44, 0.64, 140),
                (20.01, 24.7, 28.2, 0.48, 0.876, 140),
                (23.7, 26.7, 29.4, 0.16, 0.314, 140),
                (23.6, 26.01, 30.2, 0.2, 0.57, 140),
            ),
        ),
        "DYU920": _profile(
            43,
            55,
            0.0,
            0.58,
            (
                (14.7, 19.1, 21.5, 0.626, 0.98, 140),
                (20.01, 25.26, 28.5, 0.689, 1.197, 140),
                (23.7, 26.85, 29.7, 0.214, 0.449, 140),
                (23.6, 26.9, 30.1, 0.272, 0.568, 140),
            ),
        ),
        "DYU1000": _profile(
            47,
            59,
            0.0,
            0.94,
            (
                (14.7, 19.33, 21.5, 0.654, 0.971, 140),
                (20.01, 25.6, 28.7, 0.714, 1.188, 140),
                (23.6, 26.9, 29.7, 0.222, 0.454, 140),
                (23.7, 27.3, 29.8, 0.336, 0.561, 140),
            ),
        ),
        "DYU1200": _profile(
            74,
            91,
            0.0,
            0.61,
            (
                (14.7, 20.4, 21.59, 1.06, 1.35, 140),
                (20.01, 26.1, 28.9, 1.14, 1.83, 140),
                (23.7, 27.4, 29.7, 0.36, 0.624, 140),
                (23.6, 27.6, 30.2, 0.44, 0.8, 140),
            ),
        ),
        "DYU1500": _profile(
            83,
            100,
            0.0,
            0.79,
            (
                (14.6, 20.6, 22.2, 1.25, 1.71, 140),
                (20.01, 25.7, 29.01, 1.17, 2.07, 140),
                (23.7, 27.6, 29.7, 0.44, 0.73, 140),
                (23.5, 27.4, 30.3, 0.52, 1.01, 140),
            ),
        ),
        "DYVVD3": _profile(
            152,
            180,
            0.0,
            0.62,
            (
                (13.2, 19.6, 20.01, 2.085, 2.444, 130, 140),
                (19.4, 25.6, 26.7, 2.363, 3.017, 130, 140),
                (23.4, 27.7, 29.01, 0.91, 1.272, 145, 140),
                (23.5, 26.01, 29.01, 0.954, 2.657, 250, 250),
            ),
            lower_power=92,
            lower_show_power=110,
        ),
    }
)

_POWER_CODES_BY_SPECIFICITY: tuple[tuple[str, LedPowerProfile], ...] = tuple(
    sorted(POWER_PROFILES.items(), key=lambda item: len(item[0]), reverse=True)
)


def get_power_profile(device_name: str | None) -> LedPowerProfile | None:
    """Return the dynamic power profile matching ``device_name`` by longest prefix."""
    if not device_name:
        return None
    for code, profile in _POWER_CODES_BY_SPECIFICITY:
        if device_name.startswith(code):
            return profile
    return None


__all__ = [
    "POWER_PROFILES",
    "ChannelPowerCurve",
    "LedPowerProfile",
    "PowerEstimate",
    "get_power_profile",
]
