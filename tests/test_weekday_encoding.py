"""Tests for weekday bitmask encoding."""

from __future__ import annotations

import pytest

from chihiros_led_control.weekday_encoding import (
    WeekdaySelect,
    encode_selected_weekdays,
)

pytestmark = pytest.mark.unit


def test_encode_everyday() -> None:
    """Everyday encodes all weekday bits."""
    assert encode_selected_weekdays([WeekdaySelect.everyday]) == 127


def test_encode_selected_weekdays() -> None:
    """Selected weekdays encode the expected bitmask."""
    assert encode_selected_weekdays([WeekdaySelect.monday, WeekdaySelect.wednesday, WeekdaySelect.sunday]) == 81


def test_encode_single_pass_iterables() -> None:
    """Generators, including everyday and repeated days, are consumed correctly."""
    days = (WeekdaySelect.monday, WeekdaySelect.monday, WeekdaySelect.sunday)
    assert encode_selected_weekdays(day for day in days) == 65
    assert encode_selected_weekdays(day for day in (WeekdaySelect.monday, WeekdaySelect.everyday)) == 127
    assert encode_selected_weekdays(iter(())) == 0
