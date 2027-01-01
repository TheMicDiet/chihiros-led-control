"""Opt-in, locally tracked acclimation of a managed lamp schedule."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_point_in_time
from homeassistant.util import dt as dt_util

from . import schedule_services
from .coordinator import MODE_AUTO

if TYPE_CHECKING:
    from .models import LedChihirosData

_LOGGER = logging.getLogger(__name__)


def _is_valid_snapshot(started: object, start_percent: object, days: object) -> bool:
    if not isinstance(started, str):
        return False
    try:
        date.fromisoformat(started)
    except ValueError:
        return False
    if isinstance(start_percent, bool) or not isinstance(start_percent, int) or not 0 <= start_percent <= 100:
        return False
    return not isinstance(days, bool) and isinstance(days, int) and days > 0


def _scale_periods(periods: list[dict[str, Any]], percent: int) -> list[dict[str, Any]]:
    """Scale percentages from the original schedule, never from a previous step."""
    if percent == 100:
        return periods
    result = []
    for period in periods:
        brightness = period["brightness"]
        if isinstance(brightness, dict):
            scaled = {channel: (level * percent + 50) // 100 for channel, level in brightness.items()}
        else:
            scaled = (brightness * percent + 50) // 100
        result.append({**period, "brightness": scaled})
    return result


class Acclimation:
    """Manage a gradual schedule change without treating it as device readback."""

    def __init__(self) -> None:
        """Initialize an idle plan."""
        self._started: str | None = None
        self._start_percent = 0
        self._days = 0
        self._percent: int | None = None
        self._error: str | None = None
        self._unsub: CALLBACK_TYPE | None = None
        self._generation = 0

    @property
    def active(self) -> bool:
        """Whether the plan is still running or awaiting an explicit retry."""
        return self._started is not None

    @property
    def attributes(self) -> dict[str, Any]:
        """Expose the locally assumed plan and any uncertain write."""
        return {
            "started": self._started,
            "start_percent": self._start_percent if self._started else None,
            "duration_days": self._days if self._started else None,
            "percent": self._percent,
            "error": self._error,
        }

    def can_start(self, data: LedChihirosData) -> bool:
        """Return whether a plan can be started or retried."""
        if data.light_schedule.temporary.active or not data.light_schedule.managed_periods:
            return False
        mode = data.coordinator.commanded_mode
        return mode == MODE_AUTO or (mode is None and self.active and bool(self._error))

    def load(self, saved: dict[str, Any]) -> None:
        """Restore our snapshot without issuing device commands."""
        snapshot = saved.get("acclimation")
        if not isinstance(snapshot, dict):
            return
        started = snapshot.get("started")
        start_percent = snapshot.get("start_percent")
        days = snapshot.get("days")
        if not _is_valid_snapshot(started, start_percent, days):
            return
        self._started = started
        self._start_percent = start_percent
        self._days = days
        percent = snapshot.get("percent")
        self._percent = percent if isinstance(percent, int) and not isinstance(percent, bool) else None
        error = snapshot.get("error")
        self._error = error if isinstance(error, str) else None

    def dump(self) -> dict[str, Any]:
        """Keep progress separate from the managed baseline and write history."""
        if not self.active:
            return {}
        return {
            "started": self._started,
            "start_percent": self._start_percent,
            "days": self._days,
            "percent": self._percent,
            "error": self._error,
        }

    def start(self, data: LedChihirosData) -> None:
        """Arm a catch-up callback after platforms have started."""
        self.resume(data)

    def close(self) -> None:
        """Cancel callbacks without changing the saved plan."""
        self._cancel_timer()

    def cancel(self) -> None:
        """Supersede the plan without writing to the lamp or notifying listeners."""
        self._cancel_timer()
        self._started = None
        self._percent = None
        self._error = None

    def resume(self, data: LedChihirosData) -> None:
        """Rearm catch-up after a temporary override, if the plan is safe to run."""
        self._cancel_timer()
        if self.active and not self._error and not data.light_schedule.temporary.active:
            generation = self._generation
            self._unsub = async_call_later(data.coordinator.hass, 0, self._timer_callback(data, generation))

    async def async_turn_on(self, data: LedChihirosData) -> None:
        """Start a plan, or explicitly retry a plan stopped by an uncertain write."""
        async with data.coordinator.async_device_command():
            self._require_auto(data)
            if self.active and not self._error:
                return
            was_active = self.active
            revision = data.device.schedule_revision
            if not was_active:
                self._create_plan(data)
            try:
                await self._apply(data)
            except (Exception, asyncio.CancelledError):
                if not was_active and data.device.schedule_revision == revision:
                    self.cancel()
                    self._changed(data)
                raise

    async def async_turn_off(self, data: LedChihirosData) -> None:
        """Restore the original managed program when stopping early."""
        async with data.coordinator.async_device_command():
            if not self.active:
                return
            self._require_auto(data)
            await self._apply(data, restore=True)

    def _require_auto(self, data: LedChihirosData) -> None:
        if data.light_schedule.temporary.active:
            raise HomeAssistantError("Cannot change acclimation during a temporary light override")
        mode = data.coordinator.commanded_mode
        if mode != MODE_AUTO and not (mode is None and self.active and self._error):
            raise HomeAssistantError("Turn on Schedule before starting acclimatization")

    def _create_plan(self, data: LedChihirosData) -> None:
        baseline = data.light_schedule.managed_periods
        if not baseline:
            raise HomeAssistantError("Acclimation requires an accepted full light schedule")
        self._started = dt_util.now().date().isoformat()
        self._start_percent = data.light_schedule.draft.acclim_start
        self._days = data.light_schedule.draft.acclim_weeks * 7
        self._percent = None

    def _current_percent(self) -> int:
        elapsed = max(0, (dt_util.now().date() - date.fromisoformat(self._started)).days)
        return self._start_percent + (100 - self._start_percent) * min(elapsed, self._days) // self._days

    async def _apply(self, data: LedChihirosData, *, restore: bool = False) -> None:
        before = self.dump()
        last_sent = data.light_schedule.last_sent
        while True:
            percent = 100 if restore else self._current_percent()
            await self._write_step(data, percent)
            if percent == 100:
                self.cancel()
                break
            if percent == self._current_percent():
                self._arm_midnight(data)
                break
        if before != self.dump() or last_sent is not data.light_schedule.last_sent:
            self._changed(data)

    async def _write_step(self, data: LedChihirosData, percent: int) -> None:
        store = data.light_schedule
        if not store.managed_periods:
            self.cancel()
            raise HomeAssistantError("Acclimation requires an accepted full light schedule")
        periods = _scale_periods(store.managed_periods, percent)
        try:
            if self._error or store.last_sent is None or periods != store.last_sent.attributes.get("periods"):
                await schedule_services.async_write_managed_schedule(data, periods)
        except (Exception, asyncio.CancelledError) as err:
            self._failed(data, err)
            raise
        self._percent = percent
        self._error = None

    def _arm_midnight(self, data: LedChihirosData) -> None:
        self._cancel_timer()
        next_midnight = dt_util.start_of_local_day(dt_util.now() + timedelta(days=1))
        self._unsub = async_track_point_in_time(
            data.coordinator.hass, self._timer_callback(data, self._generation), next_midnight
        )

    def _timer_callback(self, data: LedChihirosData, generation: int):
        async def run(_now: datetime) -> None:
            try:
                async with data.coordinator.async_device_command():
                    await self._advance(data, generation)
            except Exception:
                _LOGGER.warning("Could not advance light acclimation", exc_info=True)

        return run

    async def _advance(self, data: LedChihirosData, generation: int) -> None:
        if generation != self._generation or not self.active or self._error:
            return
        if data.light_schedule.temporary.active:
            return
        try:
            self._require_auto(data)
        except HomeAssistantError as err:
            self._failed(data, err)
            raise
        await self._apply(data)

    def _cancel_timer(self) -> None:
        self._generation += 1
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _failed(self, data: LedChihirosData, err: Exception | asyncio.CancelledError) -> None:
        self._cancel_timer()
        self._error = str(err) or type(err).__name__
        self._changed(data)

    @callback
    def _changed(self, data: LedChihirosData) -> None:
        data.light_schedule.async_changed()
        data.coordinator.async_update_listeners()
