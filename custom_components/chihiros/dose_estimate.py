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
import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .dose_history import MAX_DOSE_CATCH_UP, DoseHistory, DosingSchedulePeriod, effective_monday_first_frequency
from .dosing import ScheduledDose, deserialize_points
from .lib.chihiros_led_control.protocol.dosing import DosingWorkPoint

if TYPE_CHECKING:
    from .models import DosingChihirosData


@dataclass(frozen=True, slots=True)
class _CompiledSchedule:
    """Pre-parsed per-channel dosing events sorted by local minute offset."""

    frequency: int | None
    minutes: tuple[int, ...]
    volumes: tuple[float, ...]
    has_overnight: bool
    planned_daily: float | None


def _start_minute(point: DosingWorkPoint) -> int:
    return point.start_hour * 60 + point.start_minute


def _wire_tenths(volume: float) -> int:
    return round(volume * 1000) // 100


def _window_events(points: list[DosingWorkPoint], total: float, legacy_pump: bool) -> Iterator[tuple[int, float]]:
    count = sum(point.number for point in points)
    if not count:
        return
    volume = (_wire_tenths(total) // count) / 10 if legacy_pump else _wire_tenths(total) / 10 / count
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
        volume = (_wire_tenths(daily_ml) // 24) / 10 if legacy_pump else _wire_tenths(points[0].volume_ml) / 10
        for hour in range(24):
            yield hour * 60 + points[0].start_minute, volume
    elif legacy_pump and mode == "single" and points:
        yield _start_minute(points[0]), _wire_tenths(daily_ml) / 10
    else:
        yield from _slot_events(points)


def _slot_events(points: list[DosingWorkPoint]) -> Iterator[tuple[int, float]]:
    for point in points:
        volume = _wire_tenths(point.volume_ml) / 10
        yield _start_minute(point), volume


def _compile_record(record: dict[str, Any], legacy_pump: bool) -> _CompiledSchedule:
    """Compile a channel record into sorted minute/volume tuples once."""
    frequency = effective_monday_first_frequency(record, legacy_pump)
    raw_frequency = record.get("frequency")
    points = deserialize_points(record.get("points", []))
    raw_events = list(_dose_events(record, points, legacy_pump))
    active_events = sorted((minute, volume) for minute, volume in raw_events if volume)
    minutes = tuple(minute for minute, _ in active_events)
    volumes = tuple(volume for _, volume in active_events)
    has_overnight = bool(minutes) and minutes[-1] >= 1440
    if not record.get("active") or raw_frequency is None:
        planned_daily = None
    else:
        daily_ml = sum(volumes)
        planned_daily = daily_ml * (raw_frequency & 127).bit_count() / 7
    return _CompiledSchedule(frequency, minutes, volumes, has_overnight, planned_daily)


def _compiled_for_history(history: DoseHistory, channel: int, record: dict[str, Any]) -> _CompiledSchedule:
    """Return cached compiled events for a current channel record, compiling closed records on demand."""
    cached = history._compiled_cache.get(channel)
    if cached is not None and cached[0] is record:
        return cached[1]
    compiled = _compile_record(record, history.legacy_pump)
    if history.channels.get(channel) is record:
        history._compiled_cache[channel] = (record, compiled)
    return compiled


def cached_planned_daily_ml(history: DoseHistory, channel: int) -> float | None:
    """Return the cached planned daily volume for one channel in ``history``."""
    record = history.channels.get(channel)
    if not record:
        return None
    return _compiled_for_history(history, channel, record).planned_daily


def planned_daily_ml(record: dict[str, Any], legacy_pump: bool) -> float | None:
    """Return the active program's average volume per day over a week."""
    return _compile_record(record, legacy_pump).planned_daily


@lru_cache(maxsize=16)
def _day_bounds(day: datetime.date, tz: datetime.tzinfo) -> tuple[datetime.datetime, float, bool]:
    """Cache local midnight, its Unix timestamp, and whether the day has no DST transition."""
    midnight = dt_util.start_of_local_day(day)
    midnight_ts = midnight.timestamp()
    next_midnight = dt_util.start_of_local_day(day + datetime.timedelta(days=1))
    is_normal_day = next_midnight.timestamp() - midnight_ts == 86400.0
    return midnight, midnight_ts, is_normal_day


def _day_doses(
    period: DosingSchedulePeriod,
    day: datetime.date,
    compiled: _CompiledSchedule,
    tz: datetime.tzinfo,
) -> Iterator[ScheduledDose]:
    midnight, midnight_ts, is_normal_day = _day_bounds(day, tz)
    minutes = compiled.minutes
    volumes = compiled.volumes
    if is_normal_day and not compiled.has_overnight:
        lo_min = math.floor((period.start - midnight_ts) / 60.0)
        hi_min = math.floor((period.end - midnight_ts) / 60.0)
        idx = bisect_left(minutes, lo_min)
        stop = bisect_right(minutes, hi_min)
        for pos in range(idx, stop):
            minute = minutes[pos]
            ts = midnight_ts + minute * 60.0
            if period.start < ts <= period.end:
                yield ScheduledDose(period.channel, midnight + datetime.timedelta(minutes=minute), volumes[pos])
        return
    for minute, volume in zip(minutes, volumes, strict=True):
        at = midnight + datetime.timedelta(minutes=minute)
        if period.start < at.timestamp() <= period.end:
            yield ScheduledDose(period.channel, at, volume)


def _period_doses(
    period: DosingSchedulePeriod,
    compiled: _CompiledSchedule,
    tz: datetime.tzinfo,
) -> Iterator[ScheduledDose]:
    """Enumerate slots within the already clipped program interval."""
    frequency = compiled.frequency
    if frequency is None or not compiled.minutes:
        return
    # Start one day earlier only when overnight free-mode windows (minute >= 1440) can spill past midnight.
    day = datetime.datetime.fromtimestamp(period.start, tz).date()
    if compiled.has_overnight:
        day -= datetime.timedelta(days=1)
    last_day = datetime.datetime.fromtimestamp(period.end, tz).date()
    while day <= last_day:
        if frequency & (64 >> day.weekday()):
            yield from _day_doses(period, day, compiled, tz)
        day += datetime.timedelta(days=1)


def scheduled_doses(
    data: DosingChihirosData, start: datetime.datetime, end: datetime.datetime
) -> Iterator[ScheduledDose]:
    """Yield runnable doses after ``start`` up to and including ``end``."""
    history = data.dosing_programming.history
    pump_count = data.dosing_totals.pump_count
    tz = dt_util.DEFAULT_TIME_ZONE
    for period in history.runnable(start.timestamp(), end.timestamp()):
        if 0 <= period.channel < pump_count:
            compiled = _compiled_for_history(history, period.channel, period.record)
            yield from _period_doses(period, compiled, tz)


async def _async_count(data: DosingChihirosData) -> None:
    """Count the doses that fell due since the last count."""
    end = dt_util.utcnow()
    data.dosing_programming.history.prune_closed(end.timestamp())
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
