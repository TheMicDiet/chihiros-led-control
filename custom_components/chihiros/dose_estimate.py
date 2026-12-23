"""Count the doses of the Home Assistant pump schedules.

Many pumps never report how much they dosed. While a channel's schedule runs
from Home Assistant, the schedule itself says when and how much the pump doses,
so Home Assistant counts each dose as it falls due. The counts feed the dosed
today and estimated total sensors and the container level of channels whose pump
gives no counters. Doses that fell due while Home Assistant was stopped are
counted after it starts, up to two days back.
"""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .dose_history import MAX_DOSE_CATCH_UP, DosingSchedulePeriod, effective_monday_first_frequency
from .dosing import ScheduledDose, deserialize_points
from .vendor.chihiros_led_control.protocol.dosing import DosingWorkPoint

if TYPE_CHECKING:
    from .models import DosingChihirosData


def _start_minute(point: DosingWorkPoint) -> int:
    return point.start_hour * 60 + point.start_minute


def _wire_tenths(volume: float) -> int:
    return round(volume * 1000) // 100


def _window_events(points: list[DosingWorkPoint], total: float, legacy_pump: bool) -> Iterator[tuple[int, float]]:
    count = sum(point.number for point in points)
    if not count:
        return
    volume = (_wire_tenths(total) // count) / 10 if legacy_pump else total / count
    for point in points:
        start = _start_minute(point)
        step = point.duration_minutes // (point.number - 1) if legacy_pump and point.number > 1 else 0
        for index in range(point.number):
            offset = index * step if legacy_pump else point.duration_minutes * index // point.number
            yield start + offset, volume


def _dose_events(
    record: dict[str, Any], points: list[DosingWorkPoint], legacy_pump: bool
) -> Iterator[tuple[int, float]]:
    """Estimate releases from the accepted program, never from the editable draft."""
    mode = record.get("mode")
    daily_ml = record.get("dose_per_day_ml") or 0
    if mode == "free":
        yield from _window_events(points, daily_ml, legacy_pump)
    elif mode == "auto" and points:
        volume = (_wire_tenths(daily_ml) // 24) / 10 if legacy_pump else points[0].volume_ml
        for hour in range(24):
            yield hour * 60 + points[0].start_minute, volume
    elif legacy_pump and mode == "single" and points:
        yield _start_minute(points[0]), _wire_tenths(daily_ml) / 10
    else:
        yield from _slot_events(points, legacy_pump)


def _slot_events(points: list[DosingWorkPoint], legacy_pump: bool) -> Iterator[tuple[int, float]]:
    for point in points:
        volume = _wire_tenths(point.volume_ml) / 10 if legacy_pump else point.volume_ml
        yield _start_minute(point), volume


def planned_daily_ml(record: dict[str, Any], legacy_pump: bool) -> float | None:
    """Return the active program's average volume per day over a week."""
    frequency = record.get("frequency")
    if not record.get("active") or frequency is None:
        return None
    points = deserialize_points(record.get("points", []))
    daily_ml = sum(volume for _, volume in _dose_events(record, points, legacy_pump))
    return daily_ml * (frequency & 127).bit_count() / 7


def _day_doses(
    period: DosingSchedulePeriod,
    day: datetime.date,
    events: list[tuple[int, float]],
) -> Iterator[ScheduledDose]:
    midnight = dt_util.start_of_local_day(day)
    for minute, volume in events:
        at = midnight + datetime.timedelta(minutes=minute)
        if volume and period.start < at.timestamp() <= period.end:
            yield ScheduledDose(period.channel, at, volume)


def _period_doses(period: DosingSchedulePeriod, legacy_pump: bool) -> Iterator[ScheduledDose]:
    """Enumerate slots within the already clipped program interval."""
    frequency = effective_monday_first_frequency(period.record, legacy_pump)
    if frequency is None:
        return
    points = deserialize_points(period.record.get("points", []))
    events = list(_dose_events(period.record, points, legacy_pump))
    # Start one day earlier so overnight free-mode windows (minute >= 1440) count past midnight.
    day = datetime.datetime.fromtimestamp(period.start, dt_util.DEFAULT_TIME_ZONE).date() - datetime.timedelta(days=1)
    last_day = datetime.datetime.fromtimestamp(period.end, dt_util.DEFAULT_TIME_ZONE).date()
    while day <= last_day:
        if frequency & (64 >> day.weekday()):
            yield from _day_doses(period, day, events)
        day += datetime.timedelta(days=1)


def scheduled_doses(
    data: DosingChihirosData, start: datetime.datetime, end: datetime.datetime
) -> Iterator[ScheduledDose]:
    """Yield runnable doses after ``start`` up to and including ``end``."""
    for period in data.dosing_programming.history.runnable(start.timestamp(), end.timestamp()):
        if 0 <= period.channel < data.dosing_totals.pump_count:
            yield from _period_doses(period, data.dosing_programming.history.legacy_pump)


async def _async_count(data: DosingChihirosData) -> None:
    """Count the doses that fell due since the last count."""
    end = dt_util.utcnow()
    stored = data.dosing_totals.estimated_until
    start = stored if stored is not None else end
    doses = scheduled_doses(data, max(start, end - MAX_DOSE_CATCH_UP), end)
    if not data.dosing_totals._closed:
        await data.dosing_totals.async_add_scheduled(doses, end)


class _DoseCounter:
    def __init__(self, hass: HomeAssistant, data: DosingChihirosData) -> None:
        self._data = data
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stopped = False
        self._unsub = async_track_time_change(hass, self._async_tick, second=0)
        self._initial = hass.async_create_background_task(self._async_tick(), "chihiros dose counting")

    async def _async_tick(self, _now: Any = None) -> None:
        task = asyncio.current_task()
        if self._stopped or task is None:
            return
        self._tasks.add(task)
        try:
            async with self._lock:
                if not self._stopped:
                    await _async_count(self._data)
        finally:
            self._tasks.discard(task)

    @callback
    def stop(self) -> None:
        """Cancel the subscription and any in-flight ticks."""
        self._stopped = True
        self._unsub()
        self._initial.cancel()
        for task in self._tasks:
            task.cancel()


@callback
def async_start_dose_counting(hass: HomeAssistant, data: DosingChihirosData) -> CALLBACK_TYPE:
    """Count due doses every minute; return the callback that stops it."""
    return _DoseCounter(hass, data).stop
