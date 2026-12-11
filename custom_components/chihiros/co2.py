"""CO2 controller controls for Home Assistant.

The controller has no readback, so every value here is the last schedule
successfully written through Home Assistant. Values are restored as
assumptions on startup.

The controller keeps its own clock, which a power cut resets, so an enabled
schedule would then open the valve at the wrong time. While the schedule is
enabled, Home Assistant therefore rewrites it, which also re-syncs the clock,
whenever the controller becomes reachable again and once a day.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Mapping
from typing import Any, cast

from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .models import Co2ChihirosData, Co2ScheduleState
from .names import set_entity_name
from .runtime import Co2ChihirosClient, is_device_kind
from .vendor.chihiros_led_control.devices.co2 import co2_period_slots
from .vendor.chihiros_led_control.models import DeviceKind

_LOGGER = logging.getLogger(__name__)

# Daily re-sync time; early morning, well away from typical CO2 start times.
CO2_DAILY_RESYNC = datetime.time(3, 17)
# A failed background re-sync is retried while the schedule stays enabled: soon at first,
# since right after startup every Chihiros device competes for the Bluetooth proxy slots.
CO2_RESYNC_FIRST_RETRY = datetime.timedelta(minutes=1)
CO2_RESYNC_RETRY = datetime.timedelta(minutes=15)
ATTR_ON_TIME = "on_time"
ATTR_OFF_TIME = "off_time"
ATTR_PERIODS = "periods"
ATTR_WRITTEN = "written_slots"
ATTR_ENABLED = "enabled"


def _parse_time(value: object) -> datetime.time | None:
    """Parse a restored HH:MM[:SS] value, ignoring anything else."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.time.fromisoformat(value).replace(second=0, microsecond=0)
    except ValueError:
        return None


def _restored_periods(attributes: Any) -> list[tuple[datetime.time, datetime.time] | None]:
    """Return the periods stored in the switch attributes, also from the single-period version."""
    periods = attributes.get(ATTR_PERIODS)
    if not isinstance(periods, list):
        # Written by a version with one period.
        periods = [f"{attributes.get(ATTR_ON_TIME)}-{attributes.get(ATTR_OFF_TIME)}"]
    restored: list[tuple[datetime.time, datetime.time] | None] = []
    for text in periods:
        start, _, end = str(text).partition("-")
        begin, finish = _parse_time(start), _parse_time(end)
        restored.append((begin, finish) if begin is not None and finish is not None else None)
    return restored


def is_co2_controller(device: object) -> bool:
    """Return whether a runtime client is a Chihiros CO2 controller."""
    return is_device_kind(device, DeviceKind.CO2_CONTROLLER)


async def async_write_co2_schedule(
    client: Co2ChihirosClient,
    schedule: Co2ScheduleState,
    *,
    enabled: bool,
    periods: list[tuple[datetime.time, datetime.time]] | None = None,
) -> None:
    """Write the schedule, then commit it locally only after the device accepted it.

    Slots that are no longer used are marked empty; disabling empties them all.
    """
    periods = list(schedule.periods if periods is None else periods)
    active = [(start, end) for start, end in periods if start != end]
    try:
        slots = set(co2_period_slots(active)) if enabled else set()
        if enabled and not active:
            raise ValueError("Set at least one CO2 period")
        own = {at for pair in active for at in pair}
        clear = sorted((schedule.written | own) - slots)
        await client.set_periods(active if enabled else [], clear=clear)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    except Exception as ex:
        schedule.enabled = None
        raise HomeAssistantError(f"Could not update the CO2 schedule of {client.name}: {ex}") from ex
    schedule.enabled = enabled
    schedule.periods = periods
    schedule.written = frozenset(slots)


class ChihirosCo2Entity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Shared naming, availability and schedule access."""

    _attr_should_poll = False
    _attr_assumed_state = True

    def __init__(self, data: Co2ChihirosData, unique_id_suffix: str, name_suffix: str) -> None:
        """Initialize the CO2 entity."""
        super().__init__(data.coordinator)
        self._client = cast(Co2ChihirosClient, data.device)
        self._schedule = data.co2_schedule
        set_entity_name(self, name_suffix)
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, unique_id_suffix)
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    @property
    def available(self) -> bool:
        """Return whether the device is reachable (or faked)."""
        if self.coordinator.always_available:
            return True
        return super().available

    async def _async_write(
        self, *, enabled: bool, periods: list[tuple[datetime.time, datetime.time]] | None = None
    ) -> None:
        async with self._schedule.lock:
            try:
                await async_write_co2_schedule(self._client, self._schedule, enabled=enabled, periods=periods)
            finally:
                self.coordinator.async_update_listeners()


class Co2StoredSchedule(ExtraStoredData):
    """The schedule as stored for a restart, kept even while the controller is unreachable."""

    def __init__(self, data: dict[str, Any]) -> None:
        """Wrap the stored values."""
        self._data = data

    def as_dict(self) -> dict[str, Any]:
        """Return the stored values."""
        return self._data


class ChihirosCo2ScheduleSwitch(ChihirosCo2Entity, SwitchEntity, RestoreEntity):
    """Enable or disable the daily CO2 schedule."""

    # A plain on/off toggle in the UI instead of separate on and off buttons.
    _attr_assumed_state = False
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, data: Co2ChihirosData) -> None:
        """Initialize the schedule switch."""
        super().__init__(data, "co2_schedule", "Schedule")
        self._was_available = False
        self._cancel_retry: Any = None
        self._failed_resyncs = 0

    async def async_added_to_hass(self) -> None:
        """Restore the last written state, then keep the device schedule and clock in step."""
        await super().async_added_to_hass()
        # The extra data survives a shutdown while the controller is unreachable (e.g. a power cut
        # that also took the Bluetooth proxy down), when the saved state is only "unavailable".
        if (extra := await self.async_get_last_extra_data()) is not None:
            stored = extra.as_dict()
            enabled = stored.get(ATTR_ENABLED)
            self._restore(enabled if isinstance(enabled, bool) else None, stored)
        elif (state := await self.async_get_last_state()) is not None:
            self._restore({STATE_ON: True, STATE_OFF: False}.get(state.state), state.attributes)
        # Home Assistant may have been down through a power cut, so start in step.
        self._was_available = self.available
        if self._was_available:
            self._async_schedule_resync("Home Assistant started")
        self.async_on_remove(
            async_track_time_change(
                self.hass,
                self._async_daily_resync,
                hour=CO2_DAILY_RESYNC.hour,
                minute=CO2_DAILY_RESYNC.minute,
                second=0,
            )
        )
        self.async_on_remove(self._async_cancel_retry)

    def _restore(self, enabled: bool | None, attributes: Mapping[str, Any]) -> None:
        """Restore the schedule; the switch also restores the times, so a re-sync never races the time entities."""
        schedule = self._schedule
        if enabled is not None:
            schedule.enabled = enabled
        restored = _restored_periods(attributes)[: len(schedule.periods)]
        schedule.periods[: len(restored)] = [
            period or current for period, current in zip(restored, schedule.periods, strict=False)
        ]
        written = attributes.get(ATTR_WRITTEN)
        if isinstance(written, list):
            schedule.written = frozenset(at for text in written if (at := _parse_time(text)) is not None)
        elif schedule.enabled:
            schedule.written = frozenset(at for pair in schedule.active_periods() for at in pair)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Re-sync when the controller becomes reachable, e.g. after a power cut."""
        available = self.available
        if available and not self._was_available:
            self._async_schedule_resync("controller became reachable")
        self._was_available = available
        super()._handle_coordinator_update()

    async def _async_daily_resync(self, _now: datetime.datetime) -> None:
        self._async_schedule_resync("daily clock sync")

    @callback
    def _async_schedule_resync(self, reason: str) -> None:
        if self._schedule.enabled is not True:
            return
        self.hass.async_create_background_task(
            self._async_resync(reason), f"chihiros CO2 resync {self.coordinator.address}"
        )

    async def _async_resync(self, reason: str) -> None:
        """Rewrite the enabled schedule; the connection prelude also re-syncs the clock.

        The same schedule is written again, so a failure keeps it enabled and retries later.
        """
        self._async_cancel_retry()
        _LOGGER.debug("%s: Rewriting CO2 schedule (%s)", self.coordinator.address, reason)
        schedule = self._schedule
        async with schedule.lock:
            # A user command may have changed the schedule while this re-sync waited.
            if schedule.enabled is not True:
                return
            try:
                await async_write_co2_schedule(self._client, schedule, enabled=True)
            except HomeAssistantError as ex:
                schedule.enabled = True
                delay = CO2_RESYNC_RETRY if self._failed_resyncs else CO2_RESYNC_FIRST_RETRY
                self._failed_resyncs += 1
                _LOGGER.warning(
                    "%s: Could not re-sync the CO2 schedule (%s), retrying in %s: %s",
                    self.coordinator.address,
                    reason,
                    delay,
                    ex,
                )
                self._cancel_retry = async_call_later(self.hass, delay, self._async_retry)
            else:
                self._failed_resyncs = 0
            finally:
                self.coordinator.async_update_listeners()

    @callback
    def _async_retry(self, _now: datetime.datetime) -> None:
        self._cancel_retry = None
        self._async_schedule_resync("retry")

    @callback
    def _async_cancel_retry(self) -> None:
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    @property
    def is_on(self) -> bool | None:
        """Return the last schedule state written through Home Assistant."""
        return self._schedule.enabled

    @property
    def extra_restore_state_data(self) -> Co2StoredSchedule:
        """Store the schedule for a restart, whether or not the controller is reachable."""
        return Co2StoredSchedule({ATTR_ENABLED: self._schedule.enabled, **self.extra_state_attributes})

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the periods this switch writes, for restoration and automations."""
        return {
            ATTR_PERIODS: [
                f"{start.isoformat(timespec='minutes')}-{end.isoformat(timespec='minutes')}"
                for start, end in self._schedule.periods
            ],
            ATTR_WRITTEN: sorted(at.isoformat(timespec="minutes") for at in self._schedule.written),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write the daily on/off slots of every used period."""
        await self._async_write(enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear the slots so the valve stays closed."""
        self._async_cancel_retry()
        await self._async_write(enabled=False)


class ChihirosCo2Time(ChihirosCo2Entity, TimeEntity, RestoreEntity):
    """Opening or closing time of one daily valve period; equal times leave the period unused."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: Co2ChihirosData, period: int, *, is_start: bool) -> None:
        """Initialize the schedule time."""
        # Period 1 keeps the unique ids of the single-period version.
        suffix = "" if period == 0 else f"_{period + 1}"
        if is_start:
            super().__init__(data, f"co2_start{suffix}", f"CO2 period {period + 1} on time")
            self._attr_icon = "mdi:clock-start"
        else:
            super().__init__(data, f"co2_end{suffix}", f"CO2 period {period + 1} off time")
            self._attr_icon = "mdi:clock-end"
        self._period = period
        self._is_start = is_start

    @property
    def native_value(self) -> datetime.time:
        """Return the scheduled time."""
        start, end = self._schedule.periods[self._period]
        return start if self._is_start else end

    async def async_set_value(self, value: datetime.time) -> None:
        """Store the time and rewrite the schedule while it is enabled."""
        value = value.replace(second=0, microsecond=0)
        start, end = self._schedule.periods[self._period]
        periods = list(self._schedule.periods)
        periods[self._period] = (value, end) if self._is_start else (start, value)
        if self._schedule.enabled:
            await self._async_write(enabled=True, periods=periods)
            return
        self._schedule.periods = periods
        self.coordinator.async_update_listeners()


def co2_switches(data: object) -> list[SwitchEntity]:
    """Return the CO2 switch for a CO2 controller entry."""
    if isinstance(data, Co2ChihirosData):
        return [ChihirosCo2ScheduleSwitch(data)]
    return []


def co2_times(data: object) -> list[TimeEntity]:
    """Return the CO2 schedule times for a CO2 controller entry."""
    if isinstance(data, Co2ChihirosData):
        return [
            ChihirosCo2Time(data, period, is_start=is_start)
            for period in range(len(data.co2_schedule.periods))
            for is_start in (True, False)
        ]
    return []
