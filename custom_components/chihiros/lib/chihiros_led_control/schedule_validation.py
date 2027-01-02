"""Helpers for validating Chihiros auto schedules."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .weekday_encoding import WeekdaySelect

SCHEDULE_WEEKDAYS = (
    WeekdaySelect.monday,
    WeekdaySelect.tuesday,
    WeekdaySelect.wednesday,
    WeekdaySelect.thursday,
    WeekdaySelect.friday,
    WeekdaySelect.saturday,
    WeekdaySelect.sunday,
)


_ALL_WEEKDAYS: frozenset[WeekdaySelect] = frozenset(SCHEDULE_WEEKDAYS)


@dataclass(frozen=True, slots=True)
class DuplicateScheduleWeekdays:
    """Pair of schedule periods that target the same weekdays."""

    first_index: int
    second_index: int
    weekdays: tuple[WeekdaySelect, ...]


def normalize_schedule_weekdays(selection: Iterable[WeekdaySelect] | None) -> frozenset[WeekdaySelect]:
    """Expand an optional schedule weekday selection to concrete weekdays."""
    if not selection:
        return _ALL_WEEKDAYS
    selected = frozenset(selection)
    if not selected or WeekdaySelect.everyday in selected:
        return _ALL_WEEKDAYS
    return selected


def find_duplicate_schedule_weekdays(
    period_weekdays: Sequence[Iterable[WeekdaySelect] | None],
) -> DuplicateScheduleWeekdays | None:
    """Return the first pair of periods that target any of the same weekdays."""
    normalized = [normalize_schedule_weekdays(weekdays) for weekdays in period_weekdays]
    first_seen: dict[WeekdaySelect, int] = {}
    best_pair: tuple[int, int] | None = None
    for index, weekdays in enumerate(normalized):
        for weekday in weekdays:
            prev = first_seen.get(weekday)
            if prev is None:
                first_seen[weekday] = index
            elif best_pair is None or (prev, index) < best_pair:
                best_pair = (prev, index)
    if best_pair is None:
        return None
    first_index, second_index = best_pair
    first_days = normalized[first_index]
    second_days = normalized[second_index]
    duplicates = tuple(weekday for weekday in SCHEDULE_WEEKDAYS if weekday in first_days and weekday in second_days)
    return DuplicateScheduleWeekdays(first_index, second_index, duplicates)
