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

from .dosing import DOSE_INHIBITED_THROUGH, MAX_DOSE_CATCH_UP, DosingSchedulePeriod, ScheduledDose, deserialize_points
from .vendor.chihiros_led_control.protocol.dosing import DosingWorkPoint

if TYPE_CHECKING:
    from .models import DosingChihirosData


def _start_minute(point: DosingWorkPoint) -> int:
    return point.start_hour * 60 + point.start_minute


def _window_events(points: list[DosingWorkPoint], total: float) -> list[tuple[int, float]]:
    count = sum(point.number for point in points)
    if not count:
        return []
    volume = total / count
    return [
        (_start_minute(point) + point.duration_minutes * index // point.number, volume)
        for point in points
        for index in range(point.number)
    ]


def _dose_events(record: dict[str, Any]) -> list[tuple[int, float]]:
    """Estimate releases from the accepted program, never from the editable draft."""
    points = deserialize_points(record.get("points", []))
    daily_ml = record.get("dose_per_day_ml")
    if record.get("mode") == "free":
        return _window_events(points, daily_ml or 0)
    if record.get("mode") == "auto" and points:
        return [(hour * 60 + points[0].start_minute, points[0].volume_ml) for hour in range(24)]
    return [(_start_minute(point), point.volume_ml) for point in points]


def planned_daily_ml(record: dict[str, Any]) -> float | None:
    """Return the active program's average volume per day over a week."""
    frequency = record.get("frequency")
    if not record.get("active") or frequency is None:
        return None
    return sum(volume for _, volume in _dose_events(record)) * (frequency & 127).bit_count() / 7


def _period_doses(period: DosingSchedulePeriod, start: float, end: float) -> Iterator[ScheduledDose]:
    """Enumerate slots within the already clipped program interval."""
    frequency = period.record["frequency"]
    events = _dose_events(period.record)
    day = datetime.datetime.fromtimestamp(start, dt_util.DEFAULT_TIME_ZONE).date()
    last_day = datetime.datetime.fromtimestamp(end, dt_util.DEFAULT_TIME_ZONE).date()
    while day <= last_day:
        if frequency & (64 >> day.weekday()):
            midnight = dt_util.start_of_local_day(day)
            for minute, volume in events:
                at = midnight + datetime.timedelta(minutes=minute)
                if volume and start < at.timestamp() <= end:
                    yield ScheduledDose(period.channel, at, volume)
        day += datetime.timedelta(days=1)


def scheduled_doses(
    data: DosingChihirosData, start: datetime.datetime, end: datetime.datetime
) -> Iterator[ScheduledDose]:
    """Yield runnable doses after ``start`` up to and including ``end``."""
    since, until = start.timestamp(), end.timestamp()
    for period in data.dosing_programming.schedule_periods(since, until):
        inhibited_through = period.record.get(DOSE_INHIBITED_THROUGH)
        effective_start = max(since, period.start, inhibited_through if inhibited_through is not None else since)
        effective_end = min(until, period.end)
        if effective_start < effective_end and 0 <= period.channel < data.dosing_totals.pump_count:
            yield from _period_doses(period, effective_start, effective_end)


async def _async_count(data: DosingChihirosData) -> None:
    """Count the doses that fell due since the last count."""
    end = dt_util.utcnow()
    stored = data.dosing_totals.estimated_until
    start = stored if stored is not None else end
    doses = list(scheduled_doses(data, max(start, end - MAX_DOSE_CATCH_UP), end))
    if not doses and stored is not None:
        return
    uses_estimate = data.containers.uses_estimate if data.containers is not None else None
    await data.dosing_totals.async_add_scheduled(doses, end, uses_estimate)
    if doses:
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
