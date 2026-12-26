"""Magnetic-stirrer family commands and helpers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise

from .dosing import DOSE_VOLUME_MAX_ML, DosingWorkPoint, _validate_dosing_channel, _validate_work_point_time
from .frame import create_command_encoding

STIRRER_MAX_SECONDS = 999
STIRRER_MAX_SPEED = 20
STIRRER_SPEED_DEFAULT = 20
STIRRER_ML_PER_SECOND = 0.6


def _stirrer_interval(point: DosingWorkPoint, pre_seconds: int) -> tuple[int, int]:
    _validate_work_point_time(point)
    if not 0 <= point.volume_ml <= DOSE_VOLUME_MAX_ML:
        raise ValueError(f"Work point volume must be between 0 and {DOSE_VOLUME_MAX_ML} mL")
    seconds = round(stirrer_seconds_for_dosage(point.volume_ml))
    if seconds + pre_seconds > STIRRER_MAX_SECONDS:
        raise ValueError(
            f"Stir run time plus pre-stir seconds must not exceed {STIRRER_MAX_SECONDS} seconds "
            f"(got {seconds} + {pre_seconds})"
        )
    start = point.start_hour * 60 + point.start_minute
    eff_start = start - 1 if pre_seconds > 0 else start
    end = start + math.ceil(seconds / 60) + 1
    return eff_start, end


def validate_stirrer_work_points(points: Sequence[DosingWorkPoint], *, pre_seconds: int = 0) -> None:
    """Reject duplicate or overlapping stirrer timer work points.

    Mirrors ``MagStirrer::duplicateJudge``: each point runs for ``dosage / 0.6``
    seconds (bounded together with ``pre_seconds`` at 999 s), occupies
    ``[start - (1 if pre_seconds > 0 else 0), start + ceil(seconds / 60) + 1]``
    in wall-clock minutes, and endpoints are inclusive without midnight wrap.
    """
    if not 0 <= pre_seconds <= STIRRER_MAX_SECONDS:
        raise ValueError(f"Pre-stir seconds must be between 0 and {STIRRER_MAX_SECONDS}")
    intervals = [_stirrer_interval(point, pre_seconds) for point in points]
    for (_, end), (next_start, _) in pairwise(sorted(intervals)):
        if next_start <= end:
            raise ValueError("Stir work points overlap")


def stirrer_dosage_for_seconds(seconds: float) -> float:
    """Convert stir run seconds to the dosage volume carried on the wire.

    The stirrer reuses the pump's timer-point encoding; the vendor app equates
    ``dosage_µL = seconds * 0.6 * 1000`` (i.e. ``0.6 mL/s``).
    """
    return seconds * STIRRER_ML_PER_SECOND


def stirrer_seconds_for_dosage(dosage_ml: float) -> float:
    """Convert a stirrer timer-point dosage back to run seconds."""
    return dosage_ml / STIRRER_ML_PER_SECOND


def create_stirrer_pre_second_command(
    msg_id: tuple[int, int],
    channel: int,
    seconds: int,
    speed: int,
) -> bytearray:
    """Create the stirrer's ``stirrerPreSecond`` frame ``(0xA5, 42)``.

    Payload ``[channel, sec_hi, sec_lo, speed]``: the only wire carrier for the
    stir speed. The app's speed is an integer setting from 0 to 20 (default 20),
    not a percentage. ``seconds`` is the pre-stir time (0 to 999 s, the app's
    ``stirrer_time_max`` bound).
    """
    _validate_dosing_channel(channel)
    if not 0 <= seconds <= STIRRER_MAX_SECONDS:
        raise ValueError(f"Pre-stir seconds must be between 0 and {STIRRER_MAX_SECONDS}")
    if not 0 <= speed <= STIRRER_MAX_SPEED:
        raise ValueError(f"Stir speed must be between 0 and {STIRRER_MAX_SPEED}")
    parameters = [channel, seconds >> 8, seconds & 0xFF, speed]
    return create_command_encoding(165, 42, msg_id, parameters)


__all__ = [
    "STIRRER_MAX_SECONDS",
    "STIRRER_MAX_SPEED",
    "STIRRER_SPEED_DEFAULT",
    "STIRRER_ML_PER_SECOND",
    "stirrer_dosage_for_seconds",
    "stirrer_seconds_for_dosage",
    "validate_stirrer_work_points",
    "create_stirrer_pre_second_command",
]
