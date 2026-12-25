"""Tests for auto schedule validation helpers."""

from __future__ import annotations

import pytest

from chihiros_led_control.schedule_validation import (
    SCHEDULE_WEEKDAYS,
    find_duplicate_schedule_weekdays,
    normalize_schedule_weekdays,
)
from chihiros_led_control.weekday_encoding import WeekdaySelect

pytestmark = pytest.mark.unit


def test_schedule_weekday_normalization_and_duplicate_detection() -> None:
    """Normalization expands None/everyday and duplicate detection catches overlapping weekdays."""
    assert normalize_schedule_weekdays(None) == frozenset(SCHEDULE_WEEKDAYS)
    assert normalize_schedule_weekdays([WeekdaySelect.everyday]) == frozenset(SCHEDULE_WEEKDAYS)

    duplicate = find_duplicate_schedule_weekdays([[WeekdaySelect.everyday], [WeekdaySelect.monday]])
    assert duplicate is not None
    assert (duplicate.first_index, duplicate.second_index, duplicate.weekdays) == (0, 1, (WeekdaySelect.monday,))
    assert find_duplicate_schedule_weekdays([[WeekdaySelect.monday], [WeekdaySelect.tuesday]]) is None
