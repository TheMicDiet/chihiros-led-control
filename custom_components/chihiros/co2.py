"""Write-only CO2 controller controls and entry-owned schedule recovery."""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections.abc import Callable
from typing import Any, TypedDict

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_entity_name, chihiros_unique_id
from .models import Co2ChihirosData
from .runtime import Co2ChihirosClient
from .vendor.chihiros_led_control.exceptions import CharacteristicMissingError
from .vendor.chihiros_led_control.models import Co2ControllerSpec
from .vendor.chihiros_led_control.protocol.co2 import validate_schedule_window

_LOGGER = logging.getLogger(__name__)

CO2_DAILY_RESYNC = datetime.time(3, 17)
CO2_RESYNC_FIRST_RETRY = datetime.timedelta(minutes=1)
CO2_RESYNC_RETRY = datetime.timedelta(minutes=15)
_CO2_WRITE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError)
_CO2_RESYNC_ERRORS = (*_CO2_WRITE_ERRORS, HomeAssistantError)


class _StoredCo2Schedule(TypedDict):
    enabled: bool | None
    start: str
    end: str
    needs_clear: bool


def co2_schedule_store(hass: HomeAssistant, entry_id: str) -> Store[_StoredCo2Schedule]:
    """Store schedule intent independently of entity availability or registry state."""
    return Store(hass, 1, f"{DOMAIN}.co2_schedule.{entry_id}", atomic_writes=True)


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
        self._enabled: bool | None = None
        self.start = datetime.time(9)
        self.end = datetime.time(17)
        self._needs_clear = False
        self._needs_replay = False
        self._closed = False
        self._was_available = False
        self._resync: asyncio.Task[None] | None = None
        self._cancel_retry: Callable[[], None] | None = None
        self._retry_delay = CO2_RESYNC_FIRST_RETRY
        self._unsubscribes = [client.add_schedule_interruption_callback(self._async_interrupted)]

    @property
    def is_on(self) -> bool | None:
        """Report the last known write, not the current valve position."""
        return None if self._needs_clear else self._enabled

    @property
    def _available(self) -> bool:
        return self._coordinator.always_available or self._coordinator.available

    async def async_load(self) -> None:
        """Restore the schedule before either platform can read it."""
        try:
            if (saved := await self._store.async_load()) is not None:
                self._restore(saved)
        except (HomeAssistantError, KeyError, TypeError, ValueError):
            _LOGGER.warning("%s: Could not restore the CO2 schedule", self._coordinator.address, exc_info=True)

    def _restore(self, saved: _StoredCo2Schedule) -> None:
        start = datetime.time.fromisoformat(saved["start"])
        end = datetime.time.fromisoformat(saved["end"])
        self._enabled = saved["enabled"]
        self.start, self.end = start, end
        self._needs_clear = saved["needs_clear"]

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
        self._async_availability_changed()

    async def async_close(self) -> None:
        """Stop timers and finish in-flight work before the BLE client disconnects."""
        self._closed = True
        self._async_cancel_retry()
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

    async def async_set_enabled(self, enabled: bool) -> None:
        """Apply the latest pair while holding the same lock as time edits."""
        async with self._lock:
            self._check_open()
            if enabled:
                self._validate_times(self.start, self.end)
            await self._async_write(enabled, self.start, self.end)

    async def async_set_time(self, value: datetime.time, *, is_start: bool) -> None:
        """Edit one time and only write to hardware if the schedule is enabled."""
        value = datetime.time(value.hour, value.minute)
        async with self._lock:
            self._check_open()
            start, end = (value, self.end) if is_start else (self.start, value)
            self._validate_times(start, end)
            if self.is_on is True:
                await self._async_write(True, start, end)
            else:
                self.start, self.end = start, end
                await self._async_save_state()

    async def _async_write(self, enabled: bool, start: datetime.time, end: datetime.time) -> None:
        """Write and record the result locked, including changes made by cleanup."""
        previous = self._stored_state()
        try:
            write = self._client.set_schedule if enabled else self._client.clear_schedule
            await write(start, end)
        except _CO2_WRITE_ERRORS as ex:
            raise HomeAssistantError(f"Could not update the CO2 schedule of {self._client.name}: {ex}") from ex
        else:
            self._enabled = enabled
            self.start, self.end = start, end
            self._needs_clear = False
            self._needs_replay = False
            self._async_reset_retry()
        finally:
            if self._needs_clear:
                self._async_schedule_retry()
            if previous != self._stored_state():
                await self._async_save_state()

    @callback
    def _async_interrupted(self, cleared: bool) -> None:
        """Never automatically re-enable a schedule after a destructive failure."""
        self._needs_replay = False
        self._needs_clear = not cleared
        if cleared:
            self._enabled = False

    def _stored_state(self) -> _StoredCo2Schedule:
        return {
            "enabled": self._enabled,
            "start": self.start.isoformat(timespec="minutes"),
            "end": self.end.isoformat(timespec="minutes"),
            "needs_clear": self._needs_clear,
        }

    async def _async_save_state(self) -> None:
        try:
            await self._store.async_save(self._stored_state())
        finally:
            self._coordinator.async_update_listeners()

    @callback
    def _async_availability_changed(self) -> None:
        available, was_available = self._available, self._was_available
        self._was_available = available
        if available and not was_available:
            # Availability is not a reboot signal. Replay only on profiles
            # known to lose their slots on reboot.
            self._needs_replay = self._replay_on_availability and self.is_on is True
            self._async_request_resync()

    def _should_resync(self) -> bool:
        return not self._closed and (self._enabled is True or self._needs_clear)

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
                if self._needs_clear or self._needs_replay:
                    await self._async_write(not self._needs_clear, self.start, self.end)
                else:
                    await self._client.sync_clock()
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


class ChihirosCo2Entity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Shared naming, availability and schedule access."""

    _attr_should_poll = False
    _attr_assumed_state = True

    def __init__(self, data: Co2ChihirosData, unique_id_suffix: str, name_suffix: str) -> None:
        """Initialize the CO2 entity."""
        super().__init__(data.coordinator)
        self._schedule = data.co2_schedule
        self._attr_name = chihiros_entity_name(data.device, name_suffix)
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, unique_id_suffix)
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    @property
    def available(self) -> bool:
        """Return whether the device is reachable (or faked)."""
        return self.coordinator.always_available or super().available


class ChihirosCo2ScheduleSwitch(ChihirosCo2Entity, SwitchEntity):
    """Enable or disable the daily CO2 schedule."""

    _attr_icon = "mdi:molecule-co2"

    def __init__(self, data: Co2ChihirosData) -> None:
        """Initialize the schedule switch."""
        super().__init__(data, "co2_schedule", "CO2")

    @property
    def is_on(self) -> bool | None:
        """Return the assumed schedule setting, not the valve position."""
        return self._schedule.is_on

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose the schedule times for automations."""
        return {
            "on_time": self._schedule.start.isoformat(timespec="minutes"),
            "off_time": self._schedule.end.isoformat(timespec="minutes"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write the daily on/off slots."""
        await self._schedule.async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear the daily on/off slots."""
        await self._schedule.async_set_enabled(False)


class ChihirosCo2Time(ChihirosCo2Entity, TimeEntity):
    """Daily valve opening or closing time."""

    def __init__(self, data: Co2ChihirosData, *, is_start: bool) -> None:
        """Initialize the schedule time."""
        if is_start:
            super().__init__(data, "co2_start", "CO2 on time")
            self._attr_icon = "mdi:clock-start"
        else:
            super().__init__(data, "co2_end", "CO2 off time")
            self._attr_icon = "mdi:clock-end"
        self._is_start = is_start

    @property
    def native_value(self) -> datetime.time:
        """Return the scheduled time."""
        return self._schedule.start if self._is_start else self._schedule.end

    async def async_set_value(self, value: datetime.time) -> None:
        """Store the time and rewrite the schedule while it is enabled."""
        await self._schedule.async_set_time(value, is_start=self._is_start)


def co2_switches(data: object) -> list[SwitchEntity]:
    """Return the CO2 switch for a CO2 controller entry."""
    if isinstance(data, Co2ChihirosData):
        return [ChihirosCo2ScheduleSwitch(data)]
    return []


def co2_times(data: object) -> list[TimeEntity]:
    """Return the CO2 schedule times for a CO2 controller entry."""
    if isinstance(data, Co2ChihirosData):
        return [ChihirosCo2Time(data, is_start=True), ChihirosCo2Time(data, is_start=False)]
    return []
