"""Optional per-device periodic sync and explicit ``chihiros.sync_device`` service.

Disabled by default so Home Assistant never overwrites changes made in the
My Chihiros app without explicit user opt-in. Flash-backed families only offer
non-destructive clock sync (``off`` / ``clock``); volatile-RAM families
(``DYPCO2``, ``DYAPRCO2``, and Lite LEDs) additionally offer schedule replay
(``nightly`` / ``both``). Dosing pumps are excluded from automatic schedule
replay to avoid overdosing or DYDOSE inhibit issues.
"""

from __future__ import annotations

import asyncio
import datetime
import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.util import dt as dt_util

from .co2_linking import _async_sync_co2_from_light_locked, find_light_data_by_address
from .const import (
    CONF_CO2_MASTER_ADDRESS,
    CONF_MASTER_ADDRESS,
    CONF_PERIODIC_SYNC,
    DOMAIN,
    PERIODIC_SYNC_BOTH,
    PERIODIC_SYNC_CLOCK,
    PERIODIC_SYNC_LEGACY_ON_RECONNECT,
    PERIODIC_SYNC_NIGHTLY,
    PERIODIC_SYNC_OFF,
    PERIODIC_SYNC_RECONNECT_MIN_OUTAGE,
    PERIODIC_SYNC_RETRY_DELAYS,
    PERIODIC_SYNC_VOLATILE_OPTIONS,
)
from .coordinator import MODE_AUTO, MODE_MANUAL, ChihirosDataUpdateCoordinator
from .dosing import deserialize_points
from .lib.chihiros_led_control.models import Co2ControllerSpec, LedSpec, replay_auto_on_reconnect
from .lib.chihiros_led_control.protocol.stirrer import validate_stirrer_work_points
from .master_slave_services import async_mirror_pump_to_stirrer
from .models import (
    ChihirosData,
    Co2ChihirosData,
    DosingChihirosData,
    FanChihirosData,
    HeaterChihirosData,
    LedChihirosData,
    StirrerChihirosData,
    ha_led_level,
)
from .schedule_services import _async_replace_schedule
from .service_utils import (
    DEVICE_SELECTOR_SCHEMA,
    async_require_device_control,
    async_require_light_control,
    resolve_service_device,
)
from .standalone_fan import FAN_PRESET_AUTO, FAN_PRESET_TIMED, _async_replace_fan_schedule, _schedule_periods

_LOGGER = logging.getLogger(__name__)
PERIODIC_SYNC_TIME = datetime.time(3, 17)
SYNC_SCOPE_CLOCK = "clock"
SYNC_SCOPE_FULL = "full"
SYNC_SCOPE_OPTIONS = (SYNC_SCOPE_CLOCK, SYNC_SCOPE_FULL)
SERVICE_SYNC_DEVICE = "sync_device"
SYNC_DEVICE_SCHEMA = vol.Schema(
    {**DEVICE_SELECTOR_SCHEMA, vol.Optional("scope", default=SYNC_SCOPE_CLOCK): vol.In(SYNC_SCOPE_OPTIONS)}
)


@dataclass
class _LedRetryPayload:
    """In-memory copy of a Lite LED schedule retained while bounded retries run."""

    previous_kind: str
    periods: list[dict[str, Any]] | None
    points: list[tuple[int, int, int]] | None


@dataclass
class _LedSyncState:
    pending: _LedRetryPayload | None = None
    revision: tuple[int, int] | None = None

    def clear(self) -> None:
        self.pending = None
        self.revision = None


def supports_reconnect_sync(data: ChihirosData) -> bool:
    """Return whether this device family can lose volatile schedules on power loss."""
    if isinstance(data, Co2ChihirosData):
        spec = data.device.model.spec
        return isinstance(spec, Co2ControllerSpec) and spec.replay_on_availability
    if isinstance(data, LedChihirosData):
        return _is_lite_led(data)
    return False


def normalize_periodic_sync(value: object, *, allow_reconnect: bool = True) -> str:
    """Return a supported periodic sync mode, normalizing legacy or disallowed values."""
    candidate = str(value).lower() if value is not None else PERIODIC_SYNC_OFF
    if candidate == PERIODIC_SYNC_LEGACY_ON_RECONNECT:
        return PERIODIC_SYNC_BOTH if allow_reconnect else PERIODIC_SYNC_CLOCK
    if candidate not in PERIODIC_SYNC_VOLATILE_OPTIONS:
        return PERIODIC_SYNC_OFF
    if not allow_reconnect and candidate in (PERIODIC_SYNC_NIGHTLY, PERIODIC_SYNC_BOTH):
        return PERIODIC_SYNC_CLOCK
    return candidate


def entry_periodic_sync(entry: ConfigEntry, *, allow_reconnect: bool = True) -> str:
    """Read the configured periodic sync mode for one config entry."""
    return normalize_periodic_sync(
        entry.options.get(CONF_PERIODIC_SYNC, PERIODIC_SYNC_OFF), allow_reconnect=allow_reconnect
    )


def _sync_scope_for_mode(mode: str) -> str:
    return SYNC_SCOPE_CLOCK if mode == PERIODIC_SYNC_CLOCK else SYNC_SCOPE_FULL


class PeriodicSyncScheduler:
    """Run opt-in sync nightly and/or after real outages with availability-aware bounded retry."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ChihirosDataUpdateCoordinator,
        mode: str,
        sync_fn: Callable[[str, bool], Awaitable[None]],
        *,
        label: str,
        run_on_first_available: bool = True,
        on_exhausted: Callable[[], None] | None = None,
    ) -> None:
        """Initialize the scheduler without arming timers until ``async_start``."""
        self._hass = hass
        self._coordinator = coordinator
        self._mode = normalize_periodic_sync(mode)
        self._scope = _sync_scope_for_mode(self._mode)
        self._sync_fn = sync_fn
        self._label = label
        self._on_exhausted = on_exhausted
        self._unsubscribes: list[Callable[[], None]] = []
        self._task: asyncio.Task[None] | None = None
        self._cancel_retry: Callable[[], None] | None = None
        self._retry_index = 0
        self._pending_retry_scope: str | None = None
        self._was_available = False
        self._seen_available = not run_on_first_available
        self._unavailable_since: datetime.datetime | None = None
        self._closed = False

    @property
    def _is_available(self) -> bool:
        return self._coordinator.always_available or self._coordinator.available

    @callback
    def async_start(self) -> None:
        """Arm the configured triggers; a no-op when mode is off."""
        if self._mode == PERIODIC_SYNC_OFF or self._closed:
            return
        self._unsubscribes.append(
            async_track_time_change(
                self._hass,
                self._async_nightly_trigger,
                hour=PERIODIC_SYNC_TIME.hour,
                minute=PERIODIC_SYNC_TIME.minute,
                second=0,
            )
        )
        # Nightly-only devices still need a wakeup for a missed overnight run.
        self._unsubscribes.append(self._coordinator.async_add_listener(self._async_availability_changed))
        self._async_availability_changed()

    async def async_close(self) -> None:
        """Unsubscribe triggers, cancel retries, and stop any in-flight sync task."""
        self._closed = True
        self._cancel_retry_timer()
        for unsub in self._unsubscribes:
            unsub()
        self._unsubscribes.clear()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    @callback
    def _cancel_retry_timer(self) -> None:
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    @callback
    def _reset_retry(self) -> None:
        self._cancel_retry_timer()
        self._retry_index = 0
        self._pending_retry_scope = None

    @callback
    def _async_availability_changed(self) -> None:
        available = self._is_available
        was_available = self._was_available
        self._was_available = available
        if not available:
            if was_available:
                self._unavailable_since = dt_util.utcnow()
            return
        if was_available:
            return
        if self._pending_retry_scope is not None:
            scope = self._pending_retry_scope
            self._unavailable_since = None
            self._async_start_task(scope, is_retry=True)
            return
        if self._mode == PERIODIC_SYNC_NIGHTLY:
            return
        if not self._seen_available:
            self._seen_available = True
            self._unavailable_since = None
            self._async_trigger()
            return
        since = self._unavailable_since
        self._unavailable_since = None
        if since is not None and dt_util.utcnow() - since >= PERIODIC_SYNC_RECONNECT_MIN_OUTAGE:
            self._async_trigger()

    @callback
    def _async_nightly_trigger(self, _now: datetime.datetime | None = None) -> None:
        self._async_trigger()

    @callback
    def _async_trigger(self, _now: datetime.datetime | None = None) -> None:
        self._reset_retry()
        self._async_start_task(self._scope, is_retry=False)

    @callback
    def _async_start_task(self, scope: str, *, is_retry: bool) -> None:
        if self._closed or self._task is not None:
            return
        if not self._is_available:
            self._pending_retry_scope = scope
            return
        self._task = self._hass.async_create_background_task(
            self._async_run(scope, is_retry=is_retry),
            f"chihiros periodic sync {self._label}",
            eager_start=False,
        )

    async def _async_run(self, scope: str, *, is_retry: bool) -> None:
        try:
            await self._sync_fn(scope, is_retry)
        except asyncio.CancelledError:
            raise
        except Exception as ex:  # noqa: BLE001 — background recovery must not crash HA
            _LOGGER.warning("%s: Periodic sync (%s) failed: %s", self._label, scope, ex)
            self._schedule_retry(scope)
        else:
            self._reset_retry()
        finally:
            self._task = None

    @callback
    def _schedule_retry(self, scope: str) -> None:
        if self._closed:
            return
        if not self._is_available:
            self._pending_retry_scope = scope
            return
        if self._retry_index >= len(PERIODIC_SYNC_RETRY_DELAYS):
            _LOGGER.warning("%s: Giving up on periodic sync (%s) after retries", self._label, scope)
            self._reset_retry()
            if self._on_exhausted is not None:
                self._on_exhausted()
            return
        delay = PERIODIC_SYNC_RETRY_DELAYS[self._retry_index]
        self._retry_index += 1
        self._pending_retry_scope = scope
        self._cancel_retry_timer()
        self._cancel_retry = async_call_later(self._hass, delay, self._async_retry_fired)

    @callback
    def _async_retry_fired(self, _now: datetime.datetime) -> None:
        self._cancel_retry = None
        if self._pending_retry_scope is None:
            return
        self._async_start_task(self._pending_retry_scope, is_retry=True)


def _is_lite_led(data: LedChihirosData) -> bool:
    return data.device.model.replay_auto_on_reconnect or replay_auto_on_reconnect(data.device.name)


async def _sync_led(data: LedChihirosData, scope: str, is_retry: bool, retry_state: _LedSyncState) -> None:
    """Sync the lamp clock, or replay confirmed state on Lite LEDs when ``scope`` is full."""
    store = data.light_schedule
    async with data.coordinator.async_device_command():
        if scope == SYNC_SCOPE_CLOCK or not _is_lite_led(data):
            await data.device.sync_clock()
            return
        if store.temporary.active or store.acclimation.active:
            retry_state.clear()
            await data.device.sync_clock()
            return
        if is_retry and retry_state.pending is not None:
            if retry_state.revision != (data.coordinator.mode_revision, data.device.schedule_revision):
                retry_state.clear()
                return
            await _sync_led_auto(data, retry_state.pending, retry_state)
            return
        mode = data.coordinator.commanded_mode
        if mode == MODE_AUTO:
            await _sync_led_auto_mode(data, retry_state)
            return
        retry_state.clear()
        await data.device.sync_clock()
        if mode == MODE_MANUAL and data.valid_manual_levels(store.manual_levels):
            await data.device.set_brightness(store.manual_levels)
            data.coordinator.async_record_mode(MODE_MANUAL)


async def _sync_led_auto_mode(data: LedChihirosData, retry_state: _LedSyncState) -> None:
    periods, points = _led_auto_payload(data)
    if periods is None and points is None:
        retry_state.clear()
        await data.device.sync_clock()
        return
    await _sync_led_auto(data, _LedRetryPayload(data.light_schedule.saved_kind, periods, points), retry_state)


def _led_auto_payload(data: LedChihirosData) -> tuple[list[dict[str, Any]] | None, list[tuple[int, int, int]] | None]:
    store = data.light_schedule
    if store.saved_kind == "scene" and store.managed_periods:
        return [dict(period) for period in store.managed_periods], None
    if store.saved_kind == "curve" and (curve := store.saved_curve):
        spec = cast(LedSpec, data.device.model.spec)
        power_limited = data.device.power_profile is not None
        points = [
            (int(channel), int(minute), ha_led_level(spec, int(channel), int(level), power_limited=power_limited))
            for channel, raw_points in curve.items()
            for minute, level in raw_points
        ]
        if points:
            return None, points
    return None, None


async def _sync_led_auto(data: LedChihirosData, payload: _LedRetryPayload, retry_state: _LedSyncState) -> None:
    store = data.light_schedule
    # Scene replacement already includes the RTC frame; curve uploads do not.
    if payload.points is not None:
        await data.device.sync_clock()
    previous = store.saved_kind
    revision = data.device.schedule_revision
    retry_state.pending = payload
    retry_state.revision = (data.coordinator.mode_revision, revision)
    completed = False
    store.saved_kind = "writing"
    store.async_changed()
    try:
        await store.async_flush()
    except BaseException:
        store.saved_kind = previous
        store.async_changed()
        raise
    try:
        if payload.periods is not None:
            await _async_replace_schedule(data, payload.periods)
        else:
            assert payload.points is not None
            await data.device.set_auto_curve(payload.points)
        completed = True
    finally:
        _finalize_led_sync(data, previous=previous, payload=payload, revision=revision, completed=completed)
        if completed:
            retry_state.clear()
        else:
            retry_state.revision = (data.coordinator.mode_revision, data.device.schedule_revision)
        store.async_changed()
        data.coordinator.async_update_listeners()
        await store.async_flush()


def _finalize_led_sync(
    data: LedChihirosData, *, previous: str, payload: _LedRetryPayload, revision: int, completed: bool
) -> None:
    store = data.light_schedule
    if data.device.schedule_revision == revision:
        store.saved_kind = previous
    elif completed:
        store.saved_kind = payload.previous_kind
        if payload.periods is not None:
            store.managed_periods = [dict(period) for period in payload.periods]
        store.auto_controller = data.device.controller_mode
        data.coordinator.async_record_mode(MODE_AUTO)
    else:
        store.saved_kind = "partial"
        store.managed_periods = None
        store.auto_controller = None
        _LOGGER.warning(
            "%s: Lite LED schedule sync was interrupted; saved program retained in last_sent history",
            data.coordinator.address,
        )


async def _sync_heater(data: HeaterChihirosData, _scope: str, _is_retry: bool) -> None:
    """Explicitly sync the heater clock and refresh status without rewriting flash schedules."""
    async with data.coordinator.async_device_command():
        await data.device.sync_clock()
        await data.device.query_status()


async def _sync_fan(data: FanChihirosData, scope: str, _is_retry: bool) -> None:
    """Sync the fan clock, or re-apply confirmed schedule/thresholds on explicit full sync."""
    if scope == SYNC_SCOPE_CLOCK:
        async with data.coordinator.async_device_command():
            await data.device.sync_clock()
        return
    store = data.fan_store
    async with store.lock:
        async with data.coordinator.async_device_command():
            await data.device.sync_clock()
            if store.schedule_uncertain:
                return
            if store.mode == FAN_PRESET_TIMED and store.periods:
                await _async_replace_fan_schedule(data, _schedule_periods(store.periods), store.periods)
            elif store.mode == FAN_PRESET_AUTO and store.temp_pair_confirmed:
                low, high = store.temp_pair["low"], store.temp_pair["high"]
                if low is not None and high is not None:
                    await data.device.set_temperature_range(low, high)


def _find_master_pump(hass: HomeAssistant, master_address: str) -> DosingChihirosData | None:
    target = master_address.upper()
    for candidate in hass.data.get(DOMAIN, {}).values():
        if isinstance(candidate, DosingChihirosData) and candidate.device.address.upper() == target:
            return candidate
    return None


async def _sync_stirrer_clock(data: StirrerChihirosData, _scope: str, _is_retry: bool) -> None:
    async with data.coordinator.async_device_command():
        await data.device.sync_clock()


async def _sync_stirrer_full(call: ServiceCall, entry: ConfigEntry, data: StirrerChihirosData) -> None:
    """Authorize and replay the current owner's program without running motors."""
    async with data.dosing_programming.channel_lock(-1):
        master_address = str(entry.data.get(CONF_MASTER_ADDRESS, "") or "")
        if master_address and (user_id := call.context.user_id) is not None:
            user = await call.hass.auth.async_get_user(user_id)
            if user is None or not user.is_admin:
                raise Unauthorized(context=call.context)
        await _sync_stirrer_clock(data, SYNC_SCOPE_CLOCK, False)
        for channel in range(data.active_channel_count):
            async with data.dosing_programming.channel_lock(channel):
                try:
                    await _sync_stirrer_channel(data, channel, linked=bool(master_address))
                except (ValueError, KeyError, TypeError, ServiceValidationError) as ex:
                    _LOGGER.warning(
                        "%s: Skipping stirrer channel %d during sync: %s",
                        data.coordinator.address,
                        channel + 1,
                        ex,
                    )
        if master_address:
            await _sync_linked_stirrer(call.hass, data, master_address)


async def _sync_linked_stirrer(hass: HomeAssistant, data: StirrerChihirosData, master_address: str) -> None:
    master = _find_master_pump(hass, master_address)
    if master is None or not master.dosing_programming.channels:
        return
    try:
        await async_mirror_pump_to_stirrer(master, data, channel_count=data.active_channel_count)
    except ServiceValidationError as ex:
        _LOGGER.debug("%s: Skipping linked stirrer sync: %s", data.coordinator.address, ex)


async def _sync_stirrer_channel(data: StirrerChihirosData, channel: int, *, linked: bool) -> None:
    state = data.stirrer_states[channel]
    async with state.lock:
        pre_seconds, speed = state.pre_seconds, state.speed
        if pre_seconds is None or speed is None:
            return
        await data.device.set_pre_second(channel, pre_seconds, speed, restart=False)
    if linked:
        return
    record = data.dosing_programming.channel_record(channel)
    if not record or not record.get("points"):
        return
    points = deserialize_points(record["points"])
    validate_stirrer_work_points(points, pre_seconds=pre_seconds)
    await data.device.set_stir_schedule(
        channel,
        points,
        frequency=int(record.get("frequency", 127)),
        active=bool(record.get("active", True)),
    )


async def _sync_co2(
    hass: HomeAssistant, entry: ConfigEntry, data: Co2ChihirosData, scope: str, _is_retry: bool
) -> None:
    """Sync classic or linked CO2 controllers without cancelling unknown master schedules."""
    if not data.device.supports_linked_co2:
        if scope == SYNC_SCOPE_CLOCK:
            await data.co2_schedule.async_sync_clock()
        else:
            await data.co2_schedule.async_replay_enabled()
        return
    async with data.co2_schedule.linking_lock:
        await data.device.sync_clock()
        if scope == SYNC_SCOPE_CLOCK:
            return
        master_address = entry.data.get(CONF_CO2_MASTER_ADDRESS)
        if not master_address or (light := find_light_data_by_address(hass, master_address)) is None:
            return
        # Check after the last await: a queued sync must not interpret a failed
        # master write as an explicit request to clear installed scenes.
        store = light.light_schedule
        if store.saved_kind == "cleared" or (store.saved_kind == "scene" and store.managed_periods):
            await _async_sync_co2_from_light_locked(entry, data, light, force=True)


async def _sync_dosing(data: DosingChihirosData, scope: str) -> None:
    if scope != SYNC_SCOPE_CLOCK:
        raise ServiceValidationError("Full schedule sync is not supported on dosing pumps; use scope 'clock'")
    async with data.coordinator.async_device_command():
        await data.device.sync_clock()


def _build_sync_handler(
    hass: HomeAssistant, entry: ConfigEntry, data: ChihirosData
) -> tuple[Callable[[str, bool], Awaitable[None]] | None, Callable[[], None] | None]:
    if isinstance(data, LedChihirosData):
        retry_state = _LedSyncState()
        return functools.partial(_sync_led, data, retry_state=retry_state), retry_state.clear
    if isinstance(data, HeaterChihirosData):
        return functools.partial(_sync_heater, data), None
    if isinstance(data, FanChihirosData):
        return functools.partial(_sync_fan, data), None
    if isinstance(data, StirrerChihirosData):
        return functools.partial(_sync_stirrer_clock, data), None
    if isinstance(data, Co2ChihirosData):
        return functools.partial(_sync_co2, hass, entry, data), None
    return None, None


def build_periodic_sync_scheduler(
    hass: HomeAssistant, entry: ConfigEntry, data: ChihirosData, *, run_on_first_available: bool = True
) -> PeriodicSyncScheduler | None:
    """Build a scheduler for families that support opt-in periodic sync."""
    mode = entry_periodic_sync(entry, allow_reconnect=supports_reconnect_sync(data))
    if mode == PERIODIC_SYNC_OFF:
        return None
    sync_fn, on_exhausted = _build_sync_handler(hass, entry, data)
    if sync_fn is None:
        return None
    return PeriodicSyncScheduler(
        hass,
        data.coordinator,
        mode,
        sync_fn,
        label=data.coordinator.address,
        run_on_first_available=run_on_first_available,
        on_exhausted=on_exhausted,
    )


async def _async_require_sync_control(call: ServiceCall, data: ChihirosData) -> None:
    if isinstance(data, LedChihirosData):
        await async_require_light_control(call, data)
    elif isinstance(data, Co2ChihirosData):
        entity = "co2_manual" if data.device.supports_linked_co2 else "co2_schedule"
        await async_require_device_control(call, data, [("switch", entity)])
    elif isinstance(data, HeaterChihirosData):
        await async_require_device_control(call, data, [("select", "heater_mode")])
    elif isinstance(data, FanChihirosData):
        await async_require_device_control(call, data, [("fan", "fan")])
    elif isinstance(data, StirrerChihirosData):
        entities = [("switch", f"stir_channel_{idx + 1}") for idx in range(len(data.stirrer_states))]
        await async_require_device_control(call, data, entities)
    elif isinstance(data, DosingChihirosData):
        entities = [("button", f"dosing_pump_{idx + 1}_dose") for idx in range(data.dosing_totals.pump_count)]
        await async_require_device_control(call, data, entities)


def _find_entry_for_data(hass: HomeAssistant, data: ChihirosData) -> ConfigEntry | None:
    for entry_id, candidate in hass.data.get(DOMAIN, {}).items():
        if candidate is data:
            return hass.config_entries.async_get_entry(entry_id)
    return None


async def _handle_sync_device(call: ServiceCall) -> None:
    data = resolve_service_device(call.hass, call.data)
    await _async_require_sync_control(call, data)
    scope = str(call.data["scope"])
    if isinstance(data, DosingChihirosData):
        await _sync_dosing(data, scope)
        return
    entry = _find_entry_for_data(call.hass, data)
    if entry is None:
        raise HomeAssistantError(f"{data.device.name} is not loaded")
    if isinstance(data, StirrerChihirosData) and scope == SYNC_SCOPE_FULL:
        await _sync_stirrer_full(call, entry, data)
        return
    sync_fn, _ = _build_sync_handler(call.hass, entry, data)
    if sync_fn is None:
        raise HomeAssistantError(f"Sync is not supported for {data.device.name}")
    await sync_fn(scope, False)


def async_register_sync_service(hass: HomeAssistant) -> None:
    """Register the explicit ``chihiros.sync_device`` service."""
    if not hass.services.has_service(DOMAIN, SERVICE_SYNC_DEVICE):
        hass.services.async_register(DOMAIN, SERVICE_SYNC_DEVICE, _handle_sync_device, schema=SYNC_DEVICE_SCHEMA)


def async_remove_sync_service(hass: HomeAssistant) -> None:
    """Remove ``chihiros.sync_device`` when no Chihiros devices remain loaded."""
    if hass.services.has_service(DOMAIN, SERVICE_SYNC_DEVICE):
        hass.services.async_remove(DOMAIN, SERVICE_SYNC_DEVICE)
