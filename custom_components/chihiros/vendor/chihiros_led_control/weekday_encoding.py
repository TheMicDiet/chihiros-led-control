"""Module helping for weeday encoding."""

from collections.abc import Iterable
from enum import Enum


class WeekdaySelect(str, Enum):
    """Weekday list."""

    monday = "monday"
    tuesday = "tuesday"
    wednesday = "wednesday"
    thursday = "thursday"
    friday = "friday"
    saturday = "saturday"
    sunday = "sunday"
    everyday = "everyday"


_WEEKDAY_BITS: dict[WeekdaySelect, int] = {
    WeekdaySelect.monday: 64,
    WeekdaySelect.tuesday: 32,
    WeekdaySelect.wednesday: 16,
    WeekdaySelect.thursday: 8,
    WeekdaySelect.friday: 4,
    WeekdaySelect.saturday: 2,
    WeekdaySelect.sunday: 1,
}


def encode_selected_weekdays(selection: Iterable[WeekdaySelect]) -> int:
    """Encode weekday names in Monday-first wire order."""
    selected = set(selection)
    if WeekdaySelect.everyday in selected:
        return 127
    return sum(bit for day, bit in _WEEKDAY_BITS.items() if day in selected)
