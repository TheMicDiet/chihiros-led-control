"""Count the doses of the Home Assistant pump schedules.

Many pumps never report how much they dosed. While a channel's schedule runs
from Home Assistant, the schedule itself says when and how much the pump doses,
so Home Assistant counts each dose as it falls due. The counts feed the dosed
today and dosed in total sensors and the container level of channels whose pump
gives no counters. Doses that fell due while Home Assistant was stopped are
counted after it starts, up to two days back.
"""

from __future__ import annotations

import asyncio
import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .pump_schedule import dose_events, runs_on

if TYPE_CHECKING:
    from .models import DosingChihirosData

MAX_CATCH_UP = datetime.timedelta(days=2)


def _channel_doses(data: DosingChihirosData, pump_idx: int, start: datetime.datetime, end: datetime.datetime) -> float:
    """Return the mL one channel's schedule doses after ``start`` up to and including ``end``."""
    channel = data.containers.channel(pump_idx)
    events = dose_events(channel.schedule, channel.dose_time, channel.daily_ml)
    total = 0.0
    day = dt_util.as_local(start).date()
    while day <= dt_util.as_local(end).date():
        midnight = dt_util.start_of_local_day(day)
        if runs_on(channel.schedule, day):
            total += sum(
                volume for minute, volume in events if start < midnight + datetime.timedelta(minutes=minute) <= end
            )
        day += datetime.timedelta(days=1)
    return total


def due_doses(data: DosingChihirosData, start: datetime.datetime, end: datetime.datetime) -> dict[int, float]:
    """Return the mL each running channel doses after ``start`` up to and including ``end``."""
    channels = data.dosing_programming.channels
    doses = {
        pump_idx: _channel_doses(data, pump_idx, start, end)
        for pump_idx in range(data.containers.pump_count)
        if channels.get(pump_idx, {}).get("active")
    }
    return {pump_idx: volume for pump_idx, volume in doses.items() if volume}


async def _async_count(data: DosingChihirosData) -> None:
    """Count the doses that fell due since the last count."""
    end = dt_util.now()
    stored = data.dosing_totals.estimated_until
    start = stored if stored is not None and stored <= end else end
    doses = due_doses(data, max(start, end - MAX_CATCH_UP), end)
    if not doses and stored is not None:
        # Nothing to store; the next count starts from the stored time and finds nothing either.
        return
    for pump_idx, volume in doses.items():
        data.containers.async_add_estimated(pump_idx, volume)
    await data.dosing_totals.async_add_scheduled(doses, end)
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
