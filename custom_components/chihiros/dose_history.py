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


def effective_monday_first_frequency(record: dict[str, Any], legacy_pump: bool) -> int | None:
    """Return a record's weekday mask in Monday-first bit order."""
    frequency = record.get("frequency")
    if frequency is None:
        return None
    if (
        legacy_pump
        and record.get("frequency_sunday_first") is True
        and record.get("monday_first_settings_written") is not True
    ):
        return ((frequency << 1) & 0x7E) | ((frequency >> 6) & 0x01)
    return frequency


def _parse_channel_key(key: object) -> int | None:
    try:
        return int(key)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _is_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float)


def _load_closed_period(item: object, cutoff: float) -> DosingSchedulePeriod | None:
    if not isinstance(item, list | tuple) or len(item) != 4:
        return None
    channel, start, end, record = item
    valid_channel = not isinstance(channel, bool) and isinstance(channel, int)
    if not (valid_channel and _is_number(start) and _is_number(end) and isinstance(record, dict)):
        return None
    if end <= cutoff:
        return None
    return DosingSchedulePeriod(channel, float(start), float(end), record)


def _load_started(raw: object) -> dict[int, float]:
    if not isinstance(raw, dict):
        return {}
    started: dict[int, float] = {}
    for key, at in raw.items():
        channel = _parse_channel_key(key)
        if channel is not None and not isinstance(at, bool) and isinstance(at, int | float):
            started[channel] = float(at)
    return started


def _program_key(record: dict[str, Any]) -> tuple[Any, ...]:
    if not record.get("active") or not record.get("mode") or not record.get("frequency"):
        return ()
    return (
        record["mode"],
        record["frequency"],
        record.get("frequency_sunday_first"),
        record.get("monday_first_settings_written"),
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
    _compiled_cache: dict[int, tuple[dict[str, Any], Any]] = field(default_factory=dict, repr=False, compare=False)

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
        raw_history = stored.get("schedule_history", [])
        self._closed = (
            [period for item in raw_history if (period := _load_closed_period(item, cutoff)) is not None]
            if isinstance(raw_history, list)
            else []
        )
        self._started = _load_started(stored.get("schedule_started", {}))
        migrate = self.legacy_pump and "schedule_started" not in stored
        self.channels.clear()
        self._compiled_cache.clear()
        changed = self._load_channels(stored.get("channels", {}), migrate=migrate, now=now)
        for channel in self._started.keys() - self.channels.keys():
            del self._started[channel]
            changed = True
        for channel, record in self.channels.items():
            if channel in self._started and not _program_key(record):
                del self._started[channel]
                changed = True
        return changed

    def _load_channel(self, channel: int, record: dict[str, Any], *, migrate: bool, now: float) -> bool:
        # Without a write date the latch may still cover the next midnight slot.
        if migrate and _INHIBITED_THROUGH not in record:
            record = self.accepted(record)
        self.channels[channel] = record
        if channel not in self._started and _program_key(record):
            self._started[channel] = now
            return True
        return False

    def _load_channels(self, raw_channels: object, *, migrate: bool, now: float) -> bool:
        if not isinstance(raw_channels, dict):
            return migrate
        changed = migrate
        for key, record in raw_channels.items():
            channel = _parse_channel_key(key)
            if channel is not None and isinstance(record, dict):
                changed = self._load_channel(channel, record, migrate=migrate, now=now) or changed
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
            self._compiled_cache.pop(channel, None)
            self._close(channel, previous, dt_util.utcnow().timestamp())
            return
        record = {**previous, **setup}
        self.channels[channel] = record
        self._compiled_cache.pop(channel, None)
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

    def prune_closed(self, now: float) -> None:
        """Drop closed periods older than the maximum restart catch-up window."""
        if not self._closed:
            return
        cutoff = now - MAX_DOSE_CATCH_UP.total_seconds()
        if any(period.end <= cutoff for period in self._closed):
            self._closed = [period for period in self._closed if period.end > cutoff]

    def _periods(self, start: float, end: float) -> Iterator[DosingSchedulePeriod]:
        for period in self._closed:
            if period.end > start:
                yield period
        for channel, at in self._started.items():
            yield DosingSchedulePeriod(channel, at, end, self.channels[channel])

    def runnable(self, start: float, end: float) -> Iterator[DosingSchedulePeriod]:
        """Clip each program to the requested interval and exclude inhibited slots."""
        for period in self._periods(start, end):
            since = max(start, period.start, period.record.get(_INHIBITED_THROUGH) or start)
            until = min(end, period.end)
            if since < until:
                yield DosingSchedulePeriod(period.channel, since, until, period.record)
