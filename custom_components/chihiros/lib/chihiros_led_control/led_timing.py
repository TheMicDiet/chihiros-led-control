"""Local-time LED interpolation for schedule estimates, validation and simulation."""

from bisect import bisect_right
from collections.abc import Sequence
from operator import itemgetter


def scene_factor(minute: int, start: int, end: int, ramp: int) -> float:
    """Return the fraction of peak brightness during a scene's symmetric fades."""
    if not start <= minute < end:
        return 0.0
    return min(1.0, (minute - start) / ramp, (end - minute) / ramp) if ramp else 1.0


def curve_level(points: Sequence[tuple[int, int]], minute: int, *, round_up: bool = False) -> int:
    """Interpolate sorted daily points across midnight, rounding up for safety checks."""
    if not points:
        return 0
    if len(points) == 1:
        return points[0][1]
    index = bisect_right(points, minute, key=itemgetter(0))
    start, low = points[index - 1]
    end, high = points[index % len(points)]
    if index == 0:
        start -= 1440
    elif index == len(points):
        end += 1440
    span = end - start
    numerator = low * span + (high - low) * (minute - start)
    return (numerator + span - 1) // span if round_up else round(numerator / span)
