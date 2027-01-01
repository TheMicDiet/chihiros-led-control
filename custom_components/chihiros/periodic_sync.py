"""Optional per-device periodic re-sync for power-loss recovery.

Disabled by default so Home Assistant never overwrites changes made in the
My Chihiros app without explicit user opt-in. Dosing pumps are excluded
from automatic schedule replay to avoid overdosing or DYDOSE inhibit issues.
"""

from __future__ import annotations

import asyncio
import datetime
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .co2_linking import async_sync_co2_from_master
from .const import (
    CONF_CO2_MASTER_ADDRESS,
    CONF_MASTER_ADDRESS,
    CONF_PERIODIC_SYNC,
    DOMAIN,
    PERIODIC_SYNC_BOTH,
    PERIODIC_SYNC_NIGHTLY,
    PERIODIC_SYNC_OFF,
    PERIODIC_SYNC_ON_RECONNECT,
    PERIODIC_SYNC_OPTIONS,
    PERIODIC_SYNC_RECONNECT_MIN_OUTAGE,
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
from .standalone_fan import FAN_PRESET_AUTO, FAN_PRESET_TIMED, _async_replace_fan_schedule, _schedule_periods

_LOGGER = logging.getLogger(__name__)
PERIODIC_SYNC_TIME = datetime.time(3, 17)


def supports_reconnect_sync(data: ChihirosData) -> bool:
    """Return whether this device family can lose volatile schedules on power loss."""
    if isinstance(data, Co2ChihirosData):
        spec = data.device.model.spec
        return isinstance(spec, Co2ControllerSpec) and spec.replay_on_availability
    if isinstance(data, LedChihirosData):
        return _is_lite_led(data)
    return False


def normalize_periodic_sync(value: object, *, allow_reconnect: bool = True) -> str:
    """Return a supported periodic sync mode, downgrading reconnect modes when disallowed."""
    candidate = str(value).lower() if value is not None else PERIODIC_SYNC_OFF
    if candidate not in PERIODIC_SYNC_OPTIONS:
        return PERIODIC_SYNC_OFF
    if not allow_reconnect:
        if candidate == PERIODIC_SYNC_BOTH:
            return PERIODIC_SYNC_NIGHTLY
        if candidate == PERIODIC_SYNC_ON_RECONNECT:
            return PERIODIC_SYNC_OFF
    return candidate


def entry_periodic_sync(entry: ConfigEntry, *, allow_reconnect: bool = True) -> str:
    """Read the configured periodic sync mode for one config entry."""
    return normalize_periodic_sync(
        entry.options.get(CONF_PERIODIC_SYNC, PERIODIC_SYNC_OFF), allow_reconnect=allow_reconnect
    )


class PeriodicSyncScheduler:
    """Run an opt-in device re-sync nightly and/or when Bluetooth availability returns."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ChihirosDataUpdateCoordinator,
        mode: str,
        sync_fn: Callable[[], Awaitable[None]],
        *,
        label: str,
    ) -> None:
        """Initialize the scheduler without arming timers until ``async_start``."""
        self._hass = hass
        self._coordinator = coordinator
        self._mode = normalize_periodic_sync(mode)
        self._sync_fn = sync_fn
        self._label = label
        self._unsubscribes: list[Callable[[], None]] = []
        self._task: asyncio.Task[None] | None = None
        self._was_available = False
        self._seen_available = False
        self._unavailable_since: datetime.datetime | None = None
        self._closed = False

    @callback
    def async_start(self) -> None:
        """Arm the configured triggers; a no-op when mode is off."""
        if self._mode == PERIODIC_SYNC_OFF or self._closed:
            return
        if self._mode in (PERIODIC_SYNC_NIGHTLY, PERIODIC_SYNC_BOTH):
            self._unsubscribes.append(
                async_track_time_change(
                    self._hass,
                    self._async_trigger,
                    hour=PERIODIC_SYNC_TIME.hour,
                    minute=PERIODIC_SYNC_TIME.minute,
                    second=0,
                )
            )
        if self._mode in (PERIODIC_SYNC_ON_RECONNECT, PERIODIC_SYNC_BOTH):
            self._unsubscribes.append(self._coordinator.async_add_listener(self._async_availability_changed))
            self._async_availability_changed()

    async def async_close(self) -> None:
        """Unsubscribe triggers and cancel any in-flight sync task."""
        self._closed = True
        for unsub in self._unsubscribes:
            unsub()
        self._unsubscribes.clear()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    @callback
    def _async_availability_changed(self) -> None:
        available = self._coordinator.always_available or self._coordinator.available
        was_available = self._was_available
        self._was_available = available
        if not available:
            if was_available:
                self._unavailable_since = dt_util.utcnow()
            return
        if was_available:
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
    def _async_trigger(self, _now: datetime.datetime | None = None) -> None:
        if self._closed or self._task is not None:
            return
        self._task = self._hass.async_create_background_task(
            self._async_run(), f"chihiros periodic sync {self._label}", eager_start=False
        )

    async def _async_run(self) -> None:
        try:
            await self._sync_fn()
        except asyncio.CancelledError:
            raise
        except Exception as ex:  # noqa: BLE001 — background recovery must not crash HA
            _LOGGER.warning("%s: Periodic sync failed: %s", self._label, ex)
        finally:
            self._task = None


def _is_lite_led(data: LedChihirosData) -> bool:
    return data.device.model.replay_auto_on_reconnect or replay_auto_on_reconnect(data.device.name)


async def _sync_led(data: LedChihirosData) -> None:
    """Sync the lamp clock on flash-backed LEDs, or replay confirmed state on Lite LEDs."""
    store = data.light_schedule
    async with data.coordinator.async_device_command():
        if not _is_lite_led(data):
            await data.device.sync_clock()
            return
        if store.temporary.active or store.acclimation.active:
            return
        mode = data.coordinator.commanded_mode
        if mode == MODE_AUTO:
            if store.saved_kind not in ("unknown", "partial", "writing"):
                await _sync_led_auto(data)
        elif mode == MODE_MANUAL and data.valid_manual_levels(store.manual_levels):
            await data.device.set_brightness(store.manual_levels)
            data.coordinator.async_record_mode(MODE_MANUAL)


def _led_auto_payload(data: LedChihirosData) -> tuple[list[dict[str, Any]] | None, list[tuple[int, int, int]] | None]:
    store = data.light_schedule
    if store.saved_kind == "scene" and store.managed_periods:
        return store.managed_periods, None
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


async def _sync_led_auto(data: LedChihirosData) -> None:
    periods, points = _led_auto_payload(data)
    if periods is None and points is None:
        return
    store = data.light_schedule
    previous = store.saved_kind
    revision = data.device.schedule_revision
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
        if periods is not None:
            await _async_replace_schedule(data, periods)
        else:
            assert points is not None
            await data.device.set_auto_curve(points)
        completed = True
    finally:
        _finalize_led_sync(data, previous=previous, revision=revision, completed=completed)
        store.async_changed()
        data.coordinator.async_update_listeners()
        await store.async_flush()


def _finalize_led_sync(data: LedChihirosData, *, previous: str, revision: int, completed: bool) -> None:
    store = data.light_schedule
    if data.device.schedule_revision == revision:
        store.saved_kind = previous
    elif completed:
        store.saved_kind = previous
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


async def _sync_heater(data: HeaterChihirosData) -> None:
    """Sync the heater clock and refresh status without rewriting flash schedules."""
    async with data.coordinator.async_device_command():
        await data.device.query_status()


async def _sync_fan(data: FanChihirosData) -> None:
    """Re-apply confirmed standalone fan schedule or auto thresholds."""
    store = data.fan_store
    async with store.lock:
        if store.schedule_uncertain:
            return
        async with data.coordinator.async_device_command():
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


async def _sync_stirrer(hass: HomeAssistant, entry: ConfigEntry, data: StirrerChihirosData) -> None:
    """Re-apply confirmed stirrer settings and schedules without running motors."""
    master_address = str(entry.data.get(CONF_MASTER_ADDRESS, "") or "")
    linked = bool(master_address)
    async with data.dosing_programming.channel_lock(-1):
        for channel in range(len(data.stirrer_states)):
            async with data.dosing_programming.channel_lock(channel):
                await _sync_stirrer_channel(data, channel, linked=linked)
        if linked:
            await _sync_linked_stirrer(hass, data, master_address)


async def _sync_linked_stirrer(hass: HomeAssistant, data: StirrerChihirosData, master_address: str) -> None:
    master = _find_master_pump(hass, master_address)
    if master is None or not master.dosing_programming.channels:
        return
    try:
        await async_mirror_pump_to_stirrer(master, data, allow_empty=True)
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


async def _sync_linked_co2(hass: HomeAssistant, entry: ConfigEntry, data: Co2ChihirosData) -> None:
    if entry.data.get(CONF_CO2_MASTER_ADDRESS):
        await async_sync_co2_from_master(hass, entry, data)


def build_periodic_sync_scheduler(
    hass: HomeAssistant, entry: ConfigEntry, data: ChihirosData
) -> PeriodicSyncScheduler | None:
    """Build a scheduler for families that support opt-in periodic sync."""
    mode = entry_periodic_sync(entry, allow_reconnect=supports_reconnect_sync(data))
    if mode == PERIODIC_SYNC_OFF:
        return None
    sync_fn: Callable[[], Awaitable[None]] | None = None
    if isinstance(data, LedChihirosData):
        sync_fn = functools.partial(_sync_led, data)
    elif isinstance(data, HeaterChihirosData):
        sync_fn = functools.partial(_sync_heater, data)
    elif isinstance(data, FanChihirosData):
        sync_fn = functools.partial(_sync_fan, data)
    elif isinstance(data, StirrerChihirosData):
        sync_fn = functools.partial(_sync_stirrer, hass, entry, data)
    elif isinstance(data, Co2ChihirosData) and data.device.supports_linked_co2:
        sync_fn = functools.partial(_sync_linked_co2, hass, entry, data)
    if sync_fn is None:
        return None
    return PeriodicSyncScheduler(hass, data.coordinator, mode, sync_fn, label=data.coordinator.address)
