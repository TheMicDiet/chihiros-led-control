"""Accepted dosing programs and the intervals during which they could run."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, NamedTuple

from homeassistant.util import dt as dt_util

MAX_DOSE_CATCH_UP = timedelta(days=2)
_INHIBITED_THROUGH = "dose_inhibited_through"


class DosingSchedulePeriod(NamedTuple):
    """An accepted channel program and its effective interval in Unix seconds."""

    channel: int
    start: float
    end: float
    record: dict[str, Any]


def _program_key(record: dict[str, Any]) -> tuple[Any, ...]:
    if not record.get("active") or not record.get("mode") or not record.get("frequency"):
        return ()
    return (
        record["mode"],
        record["frequency"],
        record.get("points"),
        record.get("dose_per_day_ml"),
        record.get(_INHIBITED_THROUGH),
    )


@dataclass
class DoseHistory:
    """Keep the current programs and enough prior programs for restart catch-up."""

    legacy_pump: bool = False
    channels: dict[int, dict[str, Any]] = field(default_factory=dict)
    _started: dict[int, float] = field(default_factory=dict)
    _closed: list[DosingSchedulePeriod] = field(default_factory=list)

    def accepted(self, setup: dict[str, Any]) -> dict[str, Any]:
        """Stamp the legacy latch once at acceptance, never on a storage retry."""
        record = setup.copy()
        if self.legacy_pump and "first_setting" in setup:
            # Firmware checks the midnight slot before clearing the latch.
            record[_INHIBITED_THROUGH] = None
            if not setup["first_setting"]:
                tomorrow = dt_util.now().date() + timedelta(days=1)
                record[_INHIBITED_THROUGH] = dt_util.start_of_local_day(tomorrow).timestamp()
        return record

    def load(self, stored: dict[str, Any]) -> bool:
        """Restore programs and report whether undated records need saving."""
        now = dt_util.utcnow().timestamp()
        cutoff = now - MAX_DOSE_CATCH_UP.total_seconds()
        self._closed = [DosingSchedulePeriod(*p) for p in stored.get("schedule_history", []) if p[2] > cutoff]
        self._started = {int(channel): at for channel, at in stored.get("schedule_started", {}).items()}
        migrate = self.legacy_pump and "schedule_started" not in stored
        changed = migrate
        for key, record in stored.get("channels", {}).items():
            channel = int(key)
            # Without a write date the latch may still cover the next midnight slot.
            if migrate and _INHIBITED_THROUGH not in record:
                record = self.accepted(record)
            self.channels[channel] = record
            if channel not in self._started and _program_key(record):
                self._started[channel] = now
                changed = True
        return changed

    def as_dict(self) -> dict[str, Any]:
        """Snapshot programming and its history for a single write."""
        return {
            "channels": {str(channel): record for channel, record in self.channels.items()},
            "schedule_started": {str(channel): at for channel, at in self._started.items()},
            "schedule_history": self._closed.copy(),
        }

    def update(self, channel: int, setup: dict[str, Any] | None) -> None:
        """Merge an accepted change, or close and forget a reset channel."""
        previous = self.channels.get(channel, {})
        if setup is None:
            self.channels.pop(channel, None)
            self._close(channel, previous, dt_util.utcnow().timestamp())
            return
        record = {**previous, **setup}
        self.channels[channel] = record
        program = _program_key(record)
        if _program_key(previous) != program:
            now = dt_util.utcnow().timestamp()
            self._close(channel, previous, now)
            if program:
                self._started[channel] = now

    def _close(self, channel: int, record: dict[str, Any], now: float) -> None:
        if (start := self._started.pop(channel, None)) is not None:
            self._closed.append(DosingSchedulePeriod(channel, start, now, record))
        cutoff = now - MAX_DOSE_CATCH_UP.total_seconds()
        self._closed = [period for period in self._closed if period.end > cutoff]

    def _periods(self, end: float) -> Iterator[DosingSchedulePeriod]:
        yield from self._closed
        for channel, at in self._started.items():
            yield DosingSchedulePeriod(channel, at, end, self.channels[channel])

    def runnable(self, start: float, end: float) -> Iterator[DosingSchedulePeriod]:
        """Clip each program to the requested interval and exclude inhibited slots."""
        for period in self._periods(end):
            since = max(start, period.start, period.record.get(_INHIBITED_THROUGH) or start)
            until = min(end, period.end)
            if since < until:
                yield DosingSchedulePeriod(period.channel, since, until, period.record)
