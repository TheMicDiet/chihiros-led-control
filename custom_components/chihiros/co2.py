"""Write-only CO2 controller controls and entry-owned schedule recovery."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, TypedDict, cast

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_point_in_time, async_track_time_change
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    PERIODIC_SYNC_BOTH,
    PERIODIC_SYNC_NIGHTLY,
    PERIODIC_SYNC_OFF,
    PERIODIC_SYNC_ON_RECONNECT,
    PERIODIC_SYNC_RECONNECT_MIN_OUTAGE,
)
from .coordinator import ChihirosDataUpdateCoordinator
from .entity import ChihirosCoordinatorEntity
from .lib.chihiros_led_control.exceptions import CharacteristicMissingError
from .lib.chihiros_led_control.models import Co2ControllerSpec
from .lib.chihiros_led_control.protocol.co2 import (
    CO2_MAX_WINDOWS,
    Co2Window,
    validate_schedule_window,
    validate_schedule_windows,
)
from .models import Co2ChihirosData
from .runtime import Co2ChihirosClient
from .storage import async_write_program

_LOGGER = logging.getLogger(__name__)

CO2_DAILY_RESYNC = datetime.time(3, 17)
CO2_RESYNC_FIRST_RETRY = datetime.timedelta(minutes=1)
CO2_RESYNC_RETRY = datetime.timedelta(minutes=15)
_CO2_WRITE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError)
_CO2_RESYNC_ERRORS = (*_CO2_WRITE_ERRORS, HomeAssistantError)

_PRIMARY_ROW = 1


@dataclass(frozen=True)
class Co2ScheduleRow:
    """One local schedule window and its last known setting."""

    start: datetime.time = datetime.time(9)
    end: datetime.time = datetime.time(17)
    enabled: bool = False

    @property
    def window(self) -> Co2Window:
        """Return the two times to send to the device."""
        return self.start, self.end


class _StoredCo2Row(TypedDict):
    enabled: bool | None
    start: str
    end: str


class _StoredSingleSchedule(_StoredCo2Row):
    needs_clear: bool


class _StoredCo2ScheduleRequired(TypedDict):
    rows: dict[str, _StoredCo2Row]
    next_row: int
    pending_clear: list[tuple[str, str]] | None


class _StoredCo2Schedule(_StoredCo2ScheduleRequired, total=False):
    override_until: str
    override_on: bool
    synced_scenes: list[dict[str, Any]]
    synced_delay_minutes: int
    synced_pending: bool
    synced_rotated: bool
    manual_on: bool
    synced_manual_on: bool


def _read_saved_schedule(
    store: Store[_StoredCo2Schedule | _StoredSingleSchedule],
) -> _StoredCo2Schedule | _StoredSingleSchedule | None:
    """Distinguish a missing file from damage without Store's corruption fallback."""
    try:
        with open(store.path, encoding="utf-8") as file:
            record = json.load(file)
    except FileNotFoundError:
        return None

    if record["version"] != store.version or record.get("minor_version", 1) > store.minor_version:
        raise ValueError("Unsupported CO2 storage version")
    saved = record["data"]
    if not isinstance(saved, dict):
        raise ValueError("Invalid CO2 schedule data")
    return cast(_StoredCo2Schedule | _StoredSingleSchedule, saved)


def co2_schedule_store(hass: HomeAssistant, entry_id: str) -> Store[_StoredCo2Schedule | _StoredSingleSchedule]:
    """Store schedule intent independently of entity availability or registry state."""
    return Store(hass, 1, f"{DOMAIN}.co2_schedule.{entry_id}", atomic_writes=True)


def _restore_row(saved: _StoredCo2Row) -> Co2ScheduleRow:
    return Co2ScheduleRow(
        datetime.time.fromisoformat(saved["start"]),
        datetime.time.fromisoformat(saved["end"]),
        bool(saved["enabled"]),
    )


def _active_windows(rows: Mapping[int, Co2ScheduleRow]) -> tuple[Co2Window, ...]:
    return tuple(row.window for row in rows.values() if row.enabled)


class Co2Schedule:
    """Serialize schedule commands and own recovery for one config entry."""

    def __init__(
        self,
        client: Co2ChihirosClient,
        coordinator: ChihirosDataUpdateCoordinator,
        entry_id: str,
        *,
        periodic_sync: str = PERIODIC_SYNC_OFF,
    ) -> None:
        """Initialize an unknown switch and the default editable times."""
        self._client = client
        spec = client.model.spec
        self._replay_on_availability = isinstance(spec, Co2ControllerSpec) and spec.replay_on_availability
        self._periodic_sync = periodic_sync
        self._coordinator = coordinator
        self._hass = coordinator.hass
        self._store = co2_schedule_store(self._hass, entry_id)
        self._lock = asyncio.Lock()
        self._rows = {} if client.supports_linked_co2 else {_PRIMARY_ROW: Co2ScheduleRow()}
        self._next_row = _PRIMARY_ROW + 1
        self._pending_clear: tuple[Co2Window, ...] | None = None
        self._interrupted: bool | None = None
        self._needs_replay = False
        self._closed = False
        self._was_available = False
        self._seen_available = False
        self._unavailable_since: datetime.datetime | None = None
        self._resync: asyncio.Task[None] | None = None
        self._cancel_retry: Callable[[], None] | None = None
        self._retry_delay = CO2_RESYNC_FIRST_RETRY
        self._override_until: datetime.datetime | None = None
        self._override_on: bool | None = None
        self._cancel_override_expiry: Callable[[], None] | None = None
        self._synced_scenes: list[dict[str, Any]] = []
        self._synced_delay_minutes = 0
        self.synced_pending = False
        self.synced_rotated = False
        self._manual_on: bool | None = None
        self.synced_manual_on = False
        self.linking_lock = asyncio.Lock()
        self._unsubscribes = [client.add_schedule_interruption_callback(self._async_interrupted)]

    @property
    def override_state(self) -> tuple[str, bool] | None:
        """Return active temporary override (ISO UTC deadline, on) or None when expired."""
        if self._override_until is None or self._override_on is None:
            return None
        if self._override_until <= datetime.datetime.now(datetime.UTC):
            self._override_until = None
            self._override_on = None
            self._cancel_override_timer()
            return None
        return (self._override_until.isoformat(), self._override_on)

    def _cancel_override_timer(self) -> None:
        if self._cancel_override_expiry is not None:
            self._cancel_override_expiry()
            self._cancel_override_expiry = None

    def _schedule_override_expiry(self) -> None:
        self._cancel_override_timer()
        if self._closed or self._override_until is None:
            return
        if self._override_until <= datetime.datetime.now(datetime.UTC):
            self._override_until = None
            self._override_on = None
            return
        self._cancel_override_expiry = async_track_point_in_time(
            self._hass, self._async_override_expired, self._override_until
        )

    @callback
    def _async_override_expired(self, _now: datetime.datetime) -> None:
        self._cancel_override_expiry = None
        if self._override_until is not None and self._override_until <= datetime.datetime.now(datetime.UTC):
            self._override_until = None
            self._override_on = None
            self._coordinator.async_update_listeners()
        else:
            self._schedule_override_expiry()

    def _restore_override(self, saved: _StoredCo2Schedule) -> None:
        raw_until = saved.get("override_until")
        raw_on = saved.get("override_on")
        if not isinstance(raw_until, str) or not isinstance(raw_on, bool):
            return
        try:
            deadline = datetime.datetime.fromisoformat(raw_until)
        except ValueError:
            return
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=datetime.UTC)
        if deadline > datetime.datetime.now(datetime.UTC):
            self._override_until = deadline
            self._override_on = raw_on

    async def async_set_override_state(self, minutes: int, *, on: bool, seconds: int = 0) -> None:
        """Persist an accepted temporary override, schedule auto-expiry, and notify listeners."""
        async with self._lock:
            await self.async_set_override_state_locked(minutes, on=on, seconds=seconds)

    async def async_set_override_state_locked(self, minutes: int, *, on: bool, seconds: int = 0) -> None:
        """Persist an accepted temporary override while holding ``self._lock``."""
        deadline = datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=minutes, seconds=seconds)
        self._check_open()
        self._override_until = deadline
        self._override_on = on
        try:
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
        finally:
            self._schedule_override_expiry()
            self._coordinator.async_update_listeners()

    async def async_clear_override_state(self) -> None:
        """Clear and persist cancellation of the temporary override and notify listeners."""
        async with self._lock:
            await self.async_clear_override_state_locked()

    async def async_clear_override_state_locked(self) -> None:
        """Clear and persist cancellation while holding ``self._lock``."""
        self._check_open()
        self._override_until = None
        self._override_on = None
        self._cancel_override_timer()
        await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
        self._coordinator.async_update_listeners()

    @property
    def manual_on(self) -> bool | None:
        """Return the last commanded manual CO2 state, if known."""
        return self._manual_on

    async def async_set_manual_state(self, on: bool, *, from_sync: bool = False) -> None:
        """Persist the latest commanded manual state and notify listeners."""
        async with self._lock:
            self._check_open()
            self._manual_on = on
            self.synced_manual_on = from_sync and on
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
        self._coordinator.async_update_listeners()

    @property
    def synced_scenes(self) -> list[dict[str, Any]]:
        """Return confirmed un-delayed master-light scenes."""
        return [] if self.synced_pending else list(self._synced_scenes)

    @property
    def recoverable_scenes(self) -> list[dict[str, Any]]:
        """Return scenes which may need cancellation, including ambiguous writes."""
        return list(self._synced_scenes)

    @property
    def synced_delay_minutes(self) -> int:
        """Return the delay offset applied when the stored scenes were written."""
        return self._synced_delay_minutes

    async def async_set_synced_scenes(
        self, scenes: list[dict[str, Any]], *, delay_minutes: int = 0, pending: bool = False, rotated: bool = False
    ) -> None:
        """Persist the scene snapshot, including writes that may have reached the device."""
        async with self._lock:
            self._check_open()
            self._synced_scenes = list(scenes)
            self._synced_delay_minutes = delay_minutes
            self.synced_pending = pending
            self.synced_rotated = rotated
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
        self._coordinator.async_update_listeners()

    def _restore_synced_scenes(self, saved: _StoredCo2Schedule) -> None:
        raw = saved.get("synced_scenes")
        if isinstance(raw, list):
            self._synced_scenes = [dict(item) for item in raw if isinstance(item, dict)]
        self.synced_pending = saved.get("synced_pending", False)
        self.synced_rotated = saved.get("synced_rotated", False)
        raw_delay = saved.get("synced_delay_minutes")
        if isinstance(raw_delay, int) and not isinstance(raw_delay, bool):
            self._synced_delay_minutes = raw_delay
        self.synced_manual_on = saved.get("synced_manual_on") is True

    @property
    def rows(self) -> Mapping[int, Co2ScheduleRow]:
        """Return the persisted windows in their display order."""
        return self._rows

    @property
    def is_on(self) -> bool | None:
        """Report whether any schedule period is active, or None while recovering."""
        return None if self._pending_clear is not None else self._has_enabled_rows()

    @property
    def needs_recovery(self) -> bool:
        """Return whether an interrupted write awaits clearing."""
        return self._pending_clear is not None

    @property
    def _available(self) -> bool:
        return self._coordinator.always_available or self._coordinator.available

    async def async_load(self) -> None:
        """Restore the schedule before either platform can read it."""
        try:
            if (saved := await self._hass.async_add_executor_job(_read_saved_schedule, self._store)) is not None:
                self._restore(saved)
                await self._async_enforce_window_limit()
        except (HomeAssistantError, KeyError, OSError, TypeError, ValueError) as ex:
            raise ConfigEntryNotReady(f"Could not restore the CO2 schedule: {ex}") from ex

    async def _async_enforce_window_limit(self) -> None:
        active = _active_windows(self._rows)
        if len(active) > CO2_MAX_WINDOWS:
            self._rows = {row_id: replace(row, enabled=False) for row_id, row in self._rows.items()}
            self._pending_clear = (*active, *(self._pending_clear or ()))
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))

    def _restore(self, saved: _StoredCo2Schedule | _StoredSingleSchedule) -> None:
        if "rows" not in saved:
            if self._client.supports_linked_co2:
                return
            row = _restore_row(saved)
            if saved["needs_clear"]:
                self._pending_clear = (row.window,)
                row = replace(row, enabled=False)
            self._rows = {_PRIMARY_ROW: row}
            return

        rows = (
            {}
            if self._client.supports_linked_co2
            else {int(row_id): _restore_row(row) for row_id, row in saved["rows"].items()}
        )
        pending = saved["pending_clear"]
        self._pending_clear = (
            None
            if pending is None
            else tuple((datetime.time.fromisoformat(start), datetime.time.fromisoformat(end)) for start, end in pending)
        )
        self._next_row = saved["next_row"]
        self._rows = rows
        self._restore_override(saved)
        self._restore_synced_scenes(saved)
        if isinstance(raw_manual := saved.get("manual_on"), bool):
            self._manual_on = raw_manual

    @callback
    def async_start(self) -> None:
        """Start pending-clear recovery and optional schedule replay/nightly sync."""
        if not self._client.supports_linked_co2:
            # Always track availability so interrupted explicit writes finish clearing.
            self._unsubscribes.append(self._coordinator.async_add_listener(self._async_availability_changed))
            self._async_availability_changed()
            if self._periodic_sync in (PERIODIC_SYNC_NIGHTLY, PERIODIC_SYNC_BOTH):
                resync_time = CO2_DAILY_RESYNC
                self._unsubscribes.append(
                    async_track_time_change(
                        self._hass,
                        self._async_nightly_resync,
                        hour=resync_time.hour,
                        minute=resync_time.minute,
                        second=0,
                    )
                )
        self._schedule_override_expiry()

    async def async_close(self) -> None:
        """Stop timers and finish in-flight work before the BLE client disconnects."""
        async with self.linking_lock:
            self._closed = True
            self._async_cancel_retry()
            self._cancel_override_timer()
            if self._resync is not None:
                self._resync.cancel()
                await asyncio.gather(self._resync, return_exceptions=True)
            async with self._lock:
                for unsubscribe in self._unsubscribes:
                    unsubscribe()

    def _check_open(self) -> None:
        if self._closed:
            raise HomeAssistantError("Chihiros device is unloading")

    @staticmethod
    def _validate_times(start: datetime.time, end: datetime.time) -> None:
        try:
            validate_schedule_window(start, end)
        except ValueError as ex:
            raise HomeAssistantError(str(ex)) from ex

    def _check_snapshot(self, expected: Mapping[int, Co2ScheduleRow]) -> None:
        self._check_open()
        if self._pending_clear is not None:
            raise HomeAssistantError("The CO2 schedule is awaiting recovery; try again after it is cleared")
        current = {
            row_id: Co2ScheduleRow(
                datetime.time(row.start.hour, row.start.minute),
                datetime.time(row.end.hour, row.end.minute),
                bool(row.enabled),
            )
            for row_id, row in self._rows.items()
        }
        if current != expected:
            raise HomeAssistantError("The CO2 schedule has changed; reload it before saving")

    def _replacement_rows(
        self, periods: list[tuple[int | None, Co2ScheduleRow]]
    ) -> tuple[dict[int, Co2ScheduleRow], int]:
        rows: dict[int, Co2ScheduleRow] = {}
        next_row = self._next_row
        for row_id, row in periods:
            self._validate_times(*row.window)
            if row_id is None:
                row_id = next_row
                next_row += 1
            elif row_id not in self._rows:
                raise HomeAssistantError("The CO2 schedule contains an unknown row")
            rows[row_id] = row
        if len(rows) != len(periods):
            raise HomeAssistantError("The CO2 schedule contains a duplicate row")
        return rows, next_row

    async def async_set_schedule(
        self,
        expected: Mapping[int, Co2ScheduleRow],
        periods: list[tuple[int | None, Co2ScheduleRow]],
    ) -> None:
        """Commit a complete editor snapshot under the schedule lock."""
        async with self._lock:
            self._check_snapshot(expected)
            if len(periods) > CO2_MAX_WINDOWS:
                raise HomeAssistantError(f"At most {CO2_MAX_WINDOWS} CO2 schedules can be configured")
            rows, next_row = self._replacement_rows(periods)
            old = _active_windows(self._rows)
            active = _active_windows(rows)
            # Changing disabled rows must not interrupt delivery. An explicit
            # resend of the unchanged program, however, must reach the controller.
            if sorted(old) != sorted(active) or (active and rows == expected):
                disabled = tuple(window for window in old if window not in active)
                await self._async_write(rows, disabled=disabled, next_row=next_row)
            elif rows != expected:
                await self._async_update_rows(rows, next_row=next_row)

    async def async_set_all_enabled(self, enabled: bool) -> None:
        """Enable or disable all saved schedule periods together."""
        async with self._lock:
            self._check_open()
            if self._pending_clear is not None:
                if enabled:
                    raise HomeAssistantError("Turn the CO2 schedule off to finish clearing it before enabling it")
                await self._async_write(self._rows, disabled=self._pending_clear)
                return
            if enabled and not self._rows:
                raise HomeAssistantError("Add at least one CO2 period before turning on the schedule")
            disabled = () if enabled else _active_windows(self._rows)
            rows = {row_id: replace(row, enabled=enabled) for row_id, row in self._rows.items()}
            await self._async_write(rows, disabled=disabled)

    async def _async_write(
        self,
        rows: dict[int, Co2ScheduleRow],
        *,
        disabled: tuple[Co2Window, ...] = (),
        next_row: int | None = None,
    ) -> None:
        """Journal all possibly installed windows before replacing the schedule."""
        if self._hass.state is CoreState.stopping:
            raise HomeAssistantError("Cannot update the CO2 schedule while Home Assistant is stopping")
        active = _active_windows(rows)
        try:
            validate_schedule_windows(active)
        except ValueError as ex:
            raise HomeAssistantError(f"Could not update the CO2 schedule of {self._client.name}: {ex}") from ex

        previous_rows, previous_clear = self._rows, self._pending_clear
        journal_rows = {row_id: replace(row, enabled=False) for row_id, row in previous_rows.items()}
        journal_clear = tuple(
            dict.fromkeys((*_active_windows(previous_rows), *active, *disabled, *(previous_clear or ())))
        )
        self._interrupted = None
        try:
            await self._async_save_state(self._stored_state(journal_rows, journal_clear))
        except asyncio.CancelledError:
            # The journal was saved, but nothing was sent. Keep the prior intent.
            await self._async_finish_write(journal_rows, journal_clear)
            raise

        await self._async_replace(rows, active, disabled, journal_rows, journal_clear, next_row)

    async def _async_replace(
        self,
        rows: dict[int, Co2ScheduleRow],
        active: tuple[Co2Window, ...],
        disabled: tuple[Co2Window, ...],
        journal_rows: dict[int, Co2ScheduleRow],
        journal_clear: tuple[Co2Window, ...],
        next_row: int | None,
    ) -> None:
        replacement = None
        try:
            await self._client.replace_schedule(active, disabled=disabled)
        except (ValueError, *_CO2_WRITE_ERRORS) as ex:
            raise HomeAssistantError(f"Could not update the CO2 schedule of {self._client.name}: {ex}") from ex
        else:
            replacement = rows
        finally:
            await self._async_finish_write(journal_rows, journal_clear, replacement, next_row)

    async def _async_finish_write(
        self,
        journal_rows: dict[int, Co2ScheduleRow],
        journal_clear: tuple[Co2Window, ...],
        replacement: dict[int, Co2ScheduleRow] | None = None,
        next_row: int | None = None,
    ) -> None:
        if replacement is not None:
            rows, pending = replacement, None
            commit = partial(self._async_publish_write, rows, pending, next_row)
        elif self._interrupted is not None:
            rows, pending = journal_rows, None if self._interrupted else journal_clear
            commit = partial(self._async_publish_write, rows, pending)
        else:
            rows, pending = self._rows, self._pending_clear
            commit = None

        try:
            await self._async_save_state(
                self._stored_state(rows, pending, next_row=next_row if replacement is not None else None),
                after_save=commit,
            )
        except HomeAssistantError:
            # The write-ahead record is still authoritative if the final save failed.
            self._async_publish_write(journal_rows, journal_clear)
            raise

    @callback
    def _async_interrupted(self, cleared: bool) -> None:
        self._interrupted = cleared

    @callback
    def _async_publish_write(
        self,
        rows: dict[int, Co2ScheduleRow],
        pending: tuple[Co2Window, ...] | None,
        next_row: int | None = None,
    ) -> None:
        self._rows, self._pending_clear = rows, pending
        if next_row is not None:
            self._next_row = next_row
        self._needs_replay = False
        if pending is None:
            self._async_reset_retry()
        else:
            self._async_schedule_retry()
        self._coordinator.async_update_listeners()

    async def _async_update_rows(
        self,
        rows: dict[int, Co2ScheduleRow],
        *,
        next_row: int | None = None,
    ) -> None:
        """Publish local row edits only after they are saved."""
        next_row = self._next_row if next_row is None else next_row

        def commit() -> None:
            self._rows, self._next_row = rows, next_row
            self._coordinator.async_update_listeners()

        await self._async_save_state(
            self._stored_state(rows, self._pending_clear, next_row=next_row), after_save=commit
        )

    def _stored_state(
        self,
        rows: Mapping[int, Co2ScheduleRow],
        pending: tuple[Co2Window, ...] | None,
        *,
        next_row: int | None = None,
    ) -> _StoredCo2Schedule:
        state: _StoredCo2Schedule = {
            "rows": {
                str(row_id): {
                    "enabled": row.enabled,
                    "start": row.start.isoformat(timespec="minutes"),
                    "end": row.end.isoformat(timespec="minutes"),
                }
                for row_id, row in rows.items()
            },
            "next_row": self._next_row if next_row is None else next_row,
            "pending_clear": (
                None
                if pending is None
                else [
                    (start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes")) for start, end in pending
                ]
            ),
        }
        self._add_optional_state(state)
        return state

    def _add_optional_state(self, state: _StoredCo2Schedule) -> None:
        if (override := self.override_state) is not None:
            state["override_until"], state["override_on"] = override
        if self._synced_scenes or self._synced_delay_minutes:
            state["synced_scenes"] = list(self._synced_scenes)
            state["synced_delay_minutes"] = self._synced_delay_minutes
            state["synced_pending"] = self.synced_pending
            state["synced_rotated"] = self.synced_rotated
        if self._manual_on is not None:
            state["manual_on"] = self._manual_on
        if self.synced_manual_on:
            state["synced_manual_on"] = True

    async def _async_save_state(
        self, state: _StoredCo2Schedule, *, after_save: Callable[[], None] | None = None
    ) -> None:
        """Complete an atomic Store-format write even if the caller is cancelled."""
        try:
            await async_write_program(self._store, state, after_save=after_save)
        except (HomeAssistantError, OSError) as ex:
            raise HomeAssistantError("Could not save the CO2 schedule") from ex

    @callback
    def _async_availability_changed(self) -> None:
        available, was_available = self._available, self._was_available
        self._was_available = available
        if not available:
            if was_available:
                self._unavailable_since = dt_util.utcnow()
            return
        if was_available:
            return
        if self._pending_clear is not None:
            self._needs_replay = False
            self._unavailable_since = None
            self._async_request_resync()
            return
        replay_mode = self._periodic_sync in (PERIODIC_SYNC_ON_RECONNECT, PERIODIC_SYNC_BOTH)
        if not self._seen_available:
            self._seen_available = True
            self._unavailable_since = None
            if replay_mode and self._replay_on_availability:
                self._needs_replay = self._has_enabled_rows()
                self._async_request_resync()
            return
        since = self._unavailable_since
        self._unavailable_since = None
        if (
            replay_mode
            and self._replay_on_availability
            and since is not None
            and dt_util.utcnow() - since >= PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
        ):
            self._needs_replay = self._has_enabled_rows()
            self._async_request_resync()

    def _has_enabled_rows(self) -> bool:
        return any(row.enabled for row in self._rows.values())

    def _should_resync(self) -> bool:
        if self._closed:
            return False
        if self._pending_clear is not None:
            return True
        return self._periodic_sync != PERIODIC_SYNC_OFF and self._has_enabled_rows()

    @callback
    def _async_nightly_resync(self, _now: datetime.datetime) -> None:
        if self._has_enabled_rows():
            self._needs_replay = True
        self._async_request_resync()

    @callback
    def _async_request_resync(self, _now: datetime.datetime | None = None) -> None:
        if not self._should_resync() or self._resync is not None:
            return
        self._async_cancel_retry()
        self._resync = self._hass.async_create_background_task(
            self._async_resync(), f"chihiros CO2 resync {self._coordinator.address}", eager_start=False
        )

    async def _async_resync(self) -> None:
        try:
            async with self._lock:
                if not self._should_resync():
                    return
                await self._async_apply_resync()
        except _CO2_RESYNC_ERRORS as ex:
            _LOGGER.warning("%s: Could not re-sync the CO2 controller: %s", self._coordinator.address, ex)
            self._async_schedule_retry()
            return
        finally:
            self._resync = None
        self._async_reset_retry()
        # Availability may have returned while a clock-only update was in flight.
        if self._needs_replay:
            self._async_request_resync()

    async def _async_apply_resync(self) -> None:
        if self._pending_clear is not None:
            await self._async_write(self._rows, disabled=self._pending_clear)
        elif self._needs_replay:
            await self._async_write(self._rows)
        else:
            await self._client.sync_clock()

    @callback
    def _async_schedule_retry(self) -> None:
        if self._cancel_retry is None and self._should_resync():
            self._cancel_retry = async_call_later(self._hass, self._retry_delay, self._async_retry)
            self._retry_delay = CO2_RESYNC_RETRY

    @callback
    def _async_retry(self, _now: datetime.datetime) -> None:
        self._cancel_retry = None
        self._async_request_resync()

    @callback
    def _async_cancel_retry(self) -> None:
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    @callback
    def _async_reset_retry(self) -> None:
        self._async_cancel_retry()
        self._retry_delay = CO2_RESYNC_FIRST_RETRY


class ChihirosCo2OverrideSensor(ChihirosCoordinatorEntity, SensorEntity):
    """Expose the persisted APRO override independently of schedule rows."""

    _attr_translation_key = "co2_temporary_override"
    _attr_icon = "mdi:timer-outline"

    def __init__(self, data: Co2ChihirosData) -> None:
        """Connect the override state to coordinator updates."""
        super().__init__(data, "co2_override")
        self._schedule = data.co2_schedule

    @property
    def available(self) -> bool:
        """The stored command remains known even when the device is unreachable."""
        return True

    @property
    def native_value(self) -> str:
        """Return the commanded override, not the physical valve state."""
        override = self._schedule.override_state
        return "inactive" if override is None else "on" if override[1] else "off"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the deadline and commanded state for the card and automations."""
        if (override := self._schedule.override_state) is not None:
            return {"override_until": override[0], "override_on": override[1]}
        return {}


class ChihirosCo2ScheduleSwitch(ChihirosCoordinatorEntity, SwitchEntity):
    """Enable or disable all saved daily CO2 schedule periods."""

    _attr_icon = "mdi:molecule-co2"
    _attr_translation_key = "co2_schedule"

    def __init__(self, data: Co2ChihirosData) -> None:
        """Initialize the CO2 schedule switch."""
        super().__init__(data, "co2_schedule")
        self._schedule = data.co2_schedule

    @property
    def is_on(self) -> bool | None:
        """Return whether any schedule period is active, or None during recovery."""
        return self._schedule.is_on

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose all saved periods, recovery flag, and active override for the card and automations."""
        attrs: dict[str, Any] = {
            "periods": [
                {
                    "row_id": row_id,
                    "start": row.start.isoformat(timespec="minutes"),
                    "end": row.end.isoformat(timespec="minutes"),
                    "enabled": row.enabled,
                }
                for row_id, row in sorted(self._schedule.rows.items())
            ],
            "needs_recovery": self._schedule.needs_recovery,
        }
        if (override := self._schedule.override_state) is not None:
            attrs["override_until"], attrs["override_on"] = override
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable all saved schedule periods."""
        await self._schedule.async_set_all_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable all saved schedule periods (or finish clearing after interruption)."""
        await self._schedule.async_set_all_enabled(False)


@callback
def async_remove_obsolete_co2_entities(hass: HomeAssistant, entry: ConfigEntry, address: str) -> None:
    """Remove obsolete per-row CO2 time and numbered schedule switch entities."""
    registry = er.async_get(hass)
    prefix = f"{address}_"
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not registry_entry.unique_id.startswith(prefix):
            continue
        suffix = registry_entry.unique_id.removeprefix(prefix)
        if (registry_entry.domain == "time" and suffix.startswith(("co2_start", "co2_end"))) or (
            registry_entry.domain == "switch" and suffix.startswith("co2_schedule_")
        ):
            registry.async_remove(registry_entry.entity_id)


class ChihirosCo2ManualSwitch(ChihirosCoordinatorEntity, SwitchEntity, RestoreEntity):
    """Manual valve toggle for New/Smart CO2 controllers (DYNCO2 / DYNSCO2)."""

    _attr_assumed_state = True
    _attr_icon = "mdi:molecule-co2"
    _attr_translation_key = "co2_manual"
    _attr_is_on = False

    def __init__(self, data: Co2ChihirosData) -> None:
        """Initialize the manual CO2 switch."""
        super().__init__(data, "co2_manual")
        self._device = data.device
        self._schedule = data.co2_schedule

    @property
    def is_on(self) -> bool | None:
        """Return the last commanded manual state shared with services and master sync."""
        return self._schedule.manual_on if self._schedule.manual_on is not None else self._attr_is_on

    @property
    def available(self) -> bool:
        """Return whether the device is reachable (or faked)."""
        return self.coordinator.always_available or super().available

    async def async_added_to_hass(self) -> None:
        """Restore the last commanded manual state when storage has none."""
        await super().async_added_to_hass()
        if (
            self._schedule.manual_on is None
            and (last_state := await self.async_get_last_state())
            and last_state.state in ("on", "off")
        ):
            self._attr_is_on = last_state.state == "on"

    async def _async_set_manual(self, *, on: bool) -> None:
        async with self._schedule.linking_lock:
            try:
                await self._device.set_linked_manual(on=on)
            except (ValueError, *_CO2_WRITE_ERRORS) as ex:
                raise HomeAssistantError(f"Could not set manual CO2 state for {self._device.name}: {ex}") from ex
            self._attr_is_on = on
            await self._schedule.async_set_manual_state(on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send manual ON (0x5A/0x27 [0x64])."""
        await self._async_set_manual(on=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send manual OFF (0x5A/0x27 [0x00])."""
        await self._async_set_manual(on=False)


def co2_manual_switch(data: Co2ChihirosData) -> list[SwitchEntity]:
    """Create the manual switch entity when the controller supports linked commands."""
    return [ChihirosCo2ManualSwitch(data)] if data.device.supports_linked_co2 else []
