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

from .dose_history import MAX_DOSE_CATCH_UP, DosingSchedulePeriod
from .dosing import ScheduledDose, deserialize_points
from .vendor.chihiros_led_control.protocol.dosing import DosingWorkPoint

if TYPE_CHECKING:
    from .models import DosingChihirosData


def _start_minute(point: DosingWorkPoint) -> int:
    return point.start_hour * 60 + point.start_minute


def _window_events(points: list[DosingWorkPoint], total: float) -> Iterator[tuple[int, float]]:
    count = sum(point.number for point in points)
    if not count:
        return
    volume = total / count
    for point in points:
        start = _start_minute(point)
        for index in range(point.number):
            yield start + point.duration_minutes * index // point.number, volume


def _dose_events(record: dict[str, Any], points: list[DosingWorkPoint]) -> Iterator[tuple[int, float]]:
    """Estimate releases from the accepted program, never from the editable draft."""
    if record.get("mode") == "free":
        yield from _window_events(points, record.get("dose_per_day_ml") or 0)
    elif record.get("mode") == "auto" and points:
        for hour in range(24):
            yield hour * 60 + points[0].start_minute, points[0].volume_ml
    else:
        for point in points:
            yield _start_minute(point), point.volume_ml


def planned_daily_ml(record: dict[str, Any]) -> float | None:
    """Return the active program's average volume per day over a week."""
    frequency = record.get("frequency")
    if not record.get("active") or frequency is None:
        return None
    points = deserialize_points(record.get("points", []))
    daily_ml = sum(volume for _, volume in _dose_events(record, points))
    return daily_ml * (frequency & 127).bit_count() / 7


def _period_doses(period: DosingSchedulePeriod) -> Iterator[ScheduledDose]:
    """Enumerate slots within the already clipped program interval."""
    frequency = period.record["frequency"]
    points = deserialize_points(period.record.get("points", []))
    day = datetime.datetime.fromtimestamp(period.start, dt_util.DEFAULT_TIME_ZONE).date()
    last_day = datetime.datetime.fromtimestamp(period.end, dt_util.DEFAULT_TIME_ZONE).date()
    while day <= last_day:
        if frequency & (64 >> day.weekday()):
            midnight = dt_util.start_of_local_day(day)
            for minute, volume in _dose_events(period.record, points):
                at = midnight + datetime.timedelta(minutes=minute)
                if volume and period.start < at.timestamp() <= period.end:
                    yield ScheduledDose(period.channel, at, volume)
        day += datetime.timedelta(days=1)


def scheduled_doses(
    data: DosingChihirosData, start: datetime.datetime, end: datetime.datetime
) -> Iterator[ScheduledDose]:
    """Yield runnable doses after ``start`` up to and including ``end``."""
    for period in data.dosing_programming.history.runnable(start.timestamp(), end.timestamp()):
        if 0 <= period.channel < data.dosing_totals.pump_count:
            yield from _period_doses(period)


async def _async_count(data: DosingChihirosData) -> None:
    """Count the doses that fell due since the last count."""
    end = dt_util.utcnow()
    stored = data.dosing_totals.estimated_until
    start = stored if stored is not None else end
    doses = scheduled_doses(data, max(start, end - MAX_DOSE_CATCH_UP), end)
    if await data.dosing_totals.async_add_scheduled(doses, end):
        data.coordinator.async_update_listeners()


@callback
def async_start_dose_counting(hass: HomeAssistant, data: DosingChihirosData) -> CALLBACK_TYPE:
    """Count due doses every minute; return the callback that stops it."""
    lock = asyncio.Lock()

    async def _async_tick(_now: Any = None) -> None:
        async with lock:
            await _async_count(data)

    unsub = async_track_time_change(hass, _async_tick, second=0)
    task = hass.async_create_background_task(_async_tick(), "chihiros dose counting")

    @callback
    def _async_stop() -> None:
        unsub()
        task.cancel()

    return _async_stop
