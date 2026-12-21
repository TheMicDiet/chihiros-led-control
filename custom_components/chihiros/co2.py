"""Write-only CO2 controller controls and entry-owned schedule recovery."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, TypedDict, cast

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_point_in_time, async_track_time_change
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .models import Co2ChihirosData
from .runtime import Co2ChihirosClient
from .storage import async_write_program
from .vendor.chihiros_led_control.exceptions import CharacteristicMissingError
from .vendor.chihiros_led_control.models import Co2ControllerSpec
from .vendor.chihiros_led_control.protocol.co2 import (
    CO2_MAX_WINDOWS,
    Co2Window,
    validate_schedule_window,
    validate_schedule_windows,
)

_LOGGER = logging.getLogger(__name__)

CO2_DAILY_RESYNC = datetime.time(3, 17)
CO2_RESYNC_FIRST_RETRY = datetime.timedelta(minutes=1)
CO2_RESYNC_RETRY = datetime.timedelta(minutes=15)
_CO2_WRITE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError)
_CO2_RESYNC_ERRORS = (*_CO2_WRITE_ERRORS, HomeAssistantError)

_ROW_ENTITIES = (("switch", "co2_schedule"), ("time", "co2_start"), ("time", "co2_end"))
_PRIMARY_ROW = 1


@dataclass(frozen=True)
class Co2ScheduleRow:
    """One local schedule window and its last known setting."""

    start: datetime.time = datetime.time(9)
    end: datetime.time = datetime.time(17)
    enabled: bool | None = None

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
    manual_on: bool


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


def co2_schedule_name(row_id: int) -> str:
    """Name a schedule without renumbering existing rows after removal."""
    return "CO2 schedule" if row_id == _PRIMARY_ROW else f"Schedule {row_id}"


def _row_unique_id(address: str, suffix: str, row_id: int) -> str:
    return chihiros_unique_id(address, suffix if row_id == _PRIMARY_ROW else f"{suffix}_{row_id}")


def _restore_row(saved: _StoredCo2Row) -> Co2ScheduleRow:
    return Co2ScheduleRow(
        datetime.time.fromisoformat(saved["start"]),
        datetime.time.fromisoformat(saved["end"]),
        saved["enabled"],
    )


def _active_windows(rows: Mapping[int, Co2ScheduleRow]) -> tuple[Co2Window, ...]:
    return tuple(row.window for row in rows.values() if row.enabled)


class Co2Schedule:
    """Serialize schedule commands and own recovery for one config entry."""

    def __init__(self, client: Co2ChihirosClient, coordinator: ChihirosDataUpdateCoordinator, entry_id: str) -> None:
        """Initialize an unknown switch and the default editable times."""
        self._client = client
        spec = client.model.spec
        self._replay_on_availability = isinstance(spec, Co2ControllerSpec) and spec.replay_on_availability
        self._coordinator = coordinator
        self._hass = coordinator.hass
        self._store = co2_schedule_store(self._hass, entry_id)
        self._lock = asyncio.Lock()
        self._rows = {_PRIMARY_ROW: Co2ScheduleRow()}
        self._next_row = _PRIMARY_ROW + 1
        self._pending_clear: tuple[Co2Window, ...] | None = None
        self._interrupted: bool | None = None
        self._needs_replay = False
        self._row_listeners: set[Callable[[int], None]] = set()
        self._closed = False
        self._was_available = False
        self._resync: asyncio.Task[None] | None = None
        self._cancel_retry: Callable[[], None] | None = None
        self._retry_delay = CO2_RESYNC_FIRST_RETRY
        self._override_until: datetime.datetime | None = None
        self._override_on: bool | None = None
        self._cancel_override_expiry: Callable[[], None] | None = None
        self._synced_scenes: list[dict[str, Any]] = []
        self._synced_delay_minutes = 0
        self._manual_on: bool | None = None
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
        deadline = datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=minutes, seconds=seconds)
        async with self._lock:
            self._check_open()
            self._override_until = deadline
            self._override_on = on
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
            self._schedule_override_expiry()
        self._coordinator.async_update_listeners()

    async def async_clear_override_state(self) -> None:
        """Clear and persist cancellation of the temporary override and notify listeners."""
        async with self._lock:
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

    async def async_set_manual_state(self, on: bool) -> None:
        """Persist the latest commanded manual state and notify listeners."""
        async with self._lock:
            self._check_open()
            self._manual_on = on
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
        self._coordinator.async_update_listeners()

    @property
    def synced_scenes(self) -> list[dict[str, Any]]:
        """Return the last un-delayed master-light scenes synced to this controller."""
        return list(self._synced_scenes)

    @property
    def synced_delay_minutes(self) -> int:
        """Return the delay offset applied when the stored scenes were written."""
        return self._synced_delay_minutes

    async def async_set_synced_scenes(self, scenes: list[dict[str, Any]], *, delay_minutes: int = 0) -> None:
        """Persist the latest synced master-light scene snapshot and applied delay."""
        async with self._lock:
            self._check_open()
            self._synced_scenes = list(scenes)
            self._synced_delay_minutes = delay_minutes
            await self._async_save_state(self._stored_state(self._rows, self._pending_clear))
        self._coordinator.async_update_listeners()

    def _restore_synced_scenes(self, saved: _StoredCo2Schedule) -> None:
        raw = saved.get("synced_scenes")
        if isinstance(raw, list):
            self._synced_scenes = [dict(item) for item in raw if isinstance(item, dict)]
        raw_delay = saved.get("synced_delay_minutes")
        if isinstance(raw_delay, int) and not isinstance(raw_delay, bool):
            self._synced_delay_minutes = raw_delay

    @property
    def rows(self) -> Mapping[int, Co2ScheduleRow]:
        """Return the persisted windows in their display order."""
        return self._rows

    def is_on(self, row_id: int) -> bool | None:
        """Report the last known write, not the current valve position."""
        row = self._rows.get(row_id)
        return None if row is None or self._pending_clear is not None else bool(row.enabled)

    @callback
    def async_listen_rows(self, listener: Callable[[int], None]) -> Callable[[], None]:
        """Subscribe to newly created schedule rows."""
        self._row_listeners.add(listener)
        return lambda: self._row_listeners.discard(listener)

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
            row = _restore_row(saved)
            if saved["needs_clear"]:
                self._pending_clear = (row.window,)
                row = replace(row, enabled=False)
            self._rows = {_PRIMARY_ROW: row}
            return

        rows = {int(row_id): _restore_row(row) for row_id, row in saved["rows"].items()}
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
        """Start schedule recovery and daily clock sync after platforms are set up."""
        self._unsubscribes.append(self._coordinator.async_add_listener(self._async_availability_changed))
        resync_time = CO2_DAILY_RESYNC
        self._unsubscribes.append(
            async_track_time_change(
                self._hass, self._async_request_resync, hour=resync_time.hour, minute=resync_time.minute, second=0
            )
        )
        self._schedule_override_expiry()
        self._async_availability_changed()

    async def async_close(self) -> None:
        """Stop timers and finish in-flight work before the BLE client disconnects."""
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

    def _get_row(self, row_id: int) -> Co2ScheduleRow:
        self._check_open()
        if (row := self._rows.get(row_id)) is None:
            raise HomeAssistantError("The CO2 schedule no longer exists")
        return row

    @staticmethod
    def _validate_times(start: datetime.time, end: datetime.time) -> None:
        try:
            validate_schedule_window(start, end)
        except ValueError as ex:
            raise HomeAssistantError(str(ex)) from ex

    async def async_add_schedule(self, start: datetime.time, end: datetime.time) -> None:
        """Add a disabled row without changing the controller."""
        start, end = datetime.time(start.hour, start.minute), datetime.time(end.hour, end.minute)
        self._validate_times(start, end)
        async with self._lock:
            self._check_open()
            if len(self._rows) >= CO2_MAX_WINDOWS:
                raise HomeAssistantError(f"At most {CO2_MAX_WINDOWS} CO2 schedules can be configured")
            row_id = self._next_row
            rows = {**self._rows, row_id: Co2ScheduleRow(start, end, False)}
            await self._async_update_rows(
                rows, next_row=row_id + 1, after_save=lambda: self._async_notify_new_row(row_id)
            )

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

    @callback
    def _async_sync_entities(self, removed: set[int], added: set[int]) -> None:
        for row_id in removed:
            self._async_remove_row_entities(row_id)
        for row_id in sorted(added):
            self._async_notify_new_row(row_id)

    async def async_set_schedule(
        self,
        expected: Mapping[int, Co2ScheduleRow],
        periods: list[tuple[int | None, Co2ScheduleRow]],
    ) -> None:
        """Commit a complete editor snapshot under the same lock as native entity writes."""
        async with self._lock:
            self._check_snapshot(expected)
            if len(periods) > CO2_MAX_WINDOWS:
                raise HomeAssistantError(f"At most {CO2_MAX_WINDOWS} CO2 schedules can be configured")
            rows, next_row = self._replacement_rows(periods)
            publish = partial(
                self._async_sync_entities, self._rows.keys() - rows.keys(), rows.keys() - self._rows.keys()
            )
            old = _active_windows(self._rows)
            active = _active_windows(rows)
            # Changing disabled rows must not interrupt delivery. An explicit
            # resend of the unchanged program, however, must reach the controller.
            if sorted(old) != sorted(active) or (active and rows == expected):
                disabled = tuple(window for window in old if window not in active)
                await self._async_write(rows, disabled=disabled, next_row=next_row, after_save=publish)
            elif rows != expected:
                await self._async_update_rows(rows, next_row=next_row, after_save=publish)

    @callback
    def _async_notify_new_row(self, row_id: int) -> None:
        for listener in tuple(self._row_listeners):
            listener(row_id)

    async def async_remove_schedule(self, row_id: int) -> None:
        """Remove a row, clearing its hardware window if it was enabled."""
        async with self._lock:
            row = self._get_row(row_id)
            rows = {key: value for key, value in self._rows.items() if key != row_id}
            if row.enabled:
                await self._async_write(
                    rows, disabled=(row.window,), after_save=lambda: self._async_remove_row_entities(row_id)
                )
            else:
                await self._async_update_rows(rows, after_save=lambda: self._async_remove_row_entities(row_id))

    @callback
    def _async_remove_row_entities(self, row_id: int) -> None:
        registry = er.async_get(self._hass)
        for domain, suffix in _ROW_ENTITIES:
            unique_id = _row_unique_id(self._coordinator.address, suffix, row_id)
            if (entity_id := registry.async_get_entity_id(domain, DOMAIN, unique_id)) is not None:
                registry.async_remove(entity_id)

    async def async_set_enabled(self, row_id: int, enabled: bool) -> None:
        """Replace the active windows while holding the same lock as time edits."""
        async with self._lock:
            row = self._get_row(row_id)
            if self._pending_clear is not None:
                if enabled:
                    raise HomeAssistantError("Turn the CO2 schedule off to finish clearing it before enabling it")
                await self._async_write(self._rows, disabled=self._pending_clear)
                return
            rows = {**self._rows, row_id: replace(row, enabled=enabled)}
            await self._async_write(rows, disabled=() if enabled else (row.window,))

    async def async_set_time(self, row_id: int, value: datetime.time, *, is_start: bool) -> None:
        """Save a time locally without rewriting the active schedule."""
        value = datetime.time(value.hour, value.minute)
        async with self._lock:
            row = self._get_row(row_id)
            if row.enabled:
                raise HomeAssistantError("Turn off this CO2 schedule before changing its times")
            updated = replace(row, start=value) if is_start else replace(row, end=value)
            self._validate_times(*updated.window)
            await self._async_update_rows({**self._rows, row_id: updated})

    async def _async_write(
        self,
        rows: dict[int, Co2ScheduleRow],
        *,
        disabled: tuple[Co2Window, ...] = (),
        next_row: int | None = None,
        after_save: Callable[[], None] | None = None,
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

        await self._async_replace(rows, active, disabled, journal_rows, journal_clear, next_row, after_save)

    async def _async_replace(
        self,
        rows: dict[int, Co2ScheduleRow],
        active: tuple[Co2Window, ...],
        disabled: tuple[Co2Window, ...],
        journal_rows: dict[int, Co2ScheduleRow],
        journal_clear: tuple[Co2Window, ...],
        next_row: int | None,
        after_save: Callable[[], None] | None,
    ) -> None:
        replacement = None
        try:
            await self._client.replace_schedule(active, disabled=disabled)
        except (ValueError, *_CO2_WRITE_ERRORS) as ex:
            raise HomeAssistantError(f"Could not update the CO2 schedule of {self._client.name}: {ex}") from ex
        else:
            replacement = rows
        finally:
            await self._async_finish_write(journal_rows, journal_clear, replacement, after_save, next_row)

    async def _async_finish_write(
        self,
        journal_rows: dict[int, Co2ScheduleRow],
        journal_clear: tuple[Co2Window, ...],
        replacement: dict[int, Co2ScheduleRow] | None = None,
        after_save: Callable[[], None] | None = None,
        next_row: int | None = None,
    ) -> None:
        if replacement is not None:
            rows, pending = replacement, None
            commit = partial(self._async_publish_write, rows, pending, after_save, next_row)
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
        after_save: Callable[[], None] | None = None,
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
        if after_save is not None:
            after_save()
        self._coordinator.async_update_listeners()

    async def _async_update_rows(
        self,
        rows: dict[int, Co2ScheduleRow],
        *,
        next_row: int | None = None,
        after_save: Callable[[], None] | None = None,
    ) -> None:
        """Publish local row edits only after they are saved."""
        next_row = self._next_row if next_row is None else next_row

        def commit() -> None:
            self._rows, self._next_row = rows, next_row
            if after_save is not None:
                after_save()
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
        if self._manual_on is not None:
            state["manual_on"] = self._manual_on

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
        if available and not was_available:
            # Availability is not a reboot signal. Replay only on profiles
            # known to lose their slots on reboot.
            self._needs_replay = self._replay_on_availability and self._has_enabled_rows()
            self._async_request_resync()

    def _has_enabled_rows(self) -> bool:
        return any(row.enabled for row in self._rows.values())

    def _should_resync(self) -> bool:
        return not self._closed and (self._pending_clear is not None or self._has_enabled_rows())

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


class ChihirosCo2OverrideSensor(CoordinatorEntity[ChihirosDataUpdateCoordinator], SensorEntity):
    """Expose the persisted APRO override independently of schedule rows."""

    _attr_has_entity_name = True
    _attr_name = "CO2 temporary override"
    _attr_icon = "mdi:timer-outline"

    def __init__(self, data: Co2ChihirosData) -> None:
        """Connect the override state to coordinator updates."""
        super().__init__(data.coordinator)
        self._schedule = data.co2_schedule
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, "co2_override")
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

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


class ChihirosCo2Entity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Shared naming, availability and schedule access."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, data: Co2ChihirosData, row_id: int, unique_id_suffix: str) -> None:
        """Initialize the CO2 entity."""
        super().__init__(data.coordinator)
        self._schedule = data.co2_schedule
        self._row_id = row_id
        self._attr_translation_key = unique_id_suffix if row_id == _PRIMARY_ROW else f"{unique_id_suffix}_row"
        if row_id != _PRIMARY_ROW:
            self._attr_translation_placeholders = {"period": str(row_id)}
        self._attr_unique_id = _row_unique_id(data.coordinator.address, unique_id_suffix, row_id)
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    async def async_added_to_hass(self) -> None:
        """Remove a registry entry if its row was deleted while entity setup was queued."""
        await super().async_added_to_hass()
        if self._row_id not in self._schedule.rows:
            er.async_get(self.hass).async_remove(self.entity_id)

    @property
    def available(self) -> bool:
        """Return whether the device is reachable (or faked)."""
        return self._row_id in self._schedule.rows and (self.coordinator.always_available or super().available)


class ChihirosCo2ScheduleSwitch(ChihirosCo2Entity, SwitchEntity):
    """Enable or disable the daily CO2 schedule."""

    _attr_icon = "mdi:molecule-co2"

    def __init__(self, data: Co2ChihirosData, row_id: int) -> None:
        """Initialize the schedule switch."""
        super().__init__(data, row_id, "co2_schedule")

    @property
    def is_on(self) -> bool | None:
        """Return the assumed schedule setting, not the valve position."""
        return self._schedule.is_on(self._row_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose the schedule times and active temporary override for automations."""
        if (row := self._schedule.rows.get(self._row_id)) is None:
            return None
        attrs: dict[str, Any] = {
            "on_time": row.start.isoformat(timespec="minutes"),
            "off_time": row.end.isoformat(timespec="minutes"),
        }
        if (override := self._schedule.override_state) is not None:
            attrs["override_until"], attrs["override_on"] = override
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write the daily on/off slots."""
        await self._schedule.async_set_enabled(self._row_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear the daily on/off slots."""
        await self._schedule.async_set_enabled(self._row_id, False)


class ChihirosCo2Time(ChihirosCo2Entity, TimeEntity):
    """Daily valve opening or closing time."""

    _attr_assumed_state = True

    def __init__(self, data: Co2ChihirosData, row_id: int, *, is_start: bool) -> None:
        """Initialize the schedule time."""
        super().__init__(data, row_id, "co2_start" if is_start else "co2_end")
        self._attr_icon = "mdi:clock-start" if is_start else "mdi:clock-end"
        self._is_start = is_start

    @property
    def native_value(self) -> datetime.time | None:
        """Return the scheduled time."""
        if (row := self._schedule.rows.get(self._row_id)) is None:
            return None
        return row.start if self._is_start else row.end

    async def async_set_value(self, value: datetime.time) -> None:
        """Store the time while its schedule is off."""
        await self._schedule.async_set_time(self._row_id, value, is_start=self._is_start)


def co2_switches(data: Co2ChihirosData, row_id: int) -> tuple[SwitchEntity, ...]:
    """Create the switch for one CO2 schedule."""
    return (ChihirosCo2ScheduleSwitch(data, row_id),)


def co2_times(data: Co2ChihirosData, row_id: int) -> tuple[TimeEntity, ...]:
    """Create the start and end time entities for one CO2 schedule."""
    return ChihirosCo2Time(data, row_id, is_start=True), ChihirosCo2Time(data, row_id, is_start=False)


class ChihirosCo2ManualSwitch(
    PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator], SwitchEntity, RestoreEntity
):
    """Manual valve toggle for New/Smart CO2 controllers (DYNCO2 / DYNSCO2)."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_assumed_state = True
    _attr_icon = "mdi:molecule-co2"
    _attr_translation_key = "co2_manual"
    _attr_is_on = False

    def __init__(self, data: Co2ChihirosData) -> None:
        """Initialize the manual CO2 switch."""
        super().__init__(data.coordinator)
        self._device = data.device
        self._schedule = data.co2_schedule
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, "co2_manual")
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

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


@callback
def async_setup_co2_entities(
    data: Co2ChihirosData,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[Co2ChihirosData, int], Iterable[Entity]],
) -> None:
    """Expose the existing and future rows on a CO2 entity platform."""

    @callback
    def add_schedule(row_id: int) -> None:
        if entry.state is ConfigEntryState.LOADED:
            async_add_entities(factory(data, row_id))

    entry.async_on_unload(data.co2_schedule.async_listen_rows(add_schedule))
    async_add_entities([entity for row_id in data.co2_schedule.rows for entity in factory(data, row_id)])
