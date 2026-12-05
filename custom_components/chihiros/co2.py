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
from typing import Any, cast

from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_entity_name, chihiros_unique_id
from .models import Co2ChihirosData, Co2ScheduleState
from .runtime import Co2ChihirosClient, is_device_kind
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


def _parse_time(value: object) -> datetime.time | None:
    """Parse a restored HH:MM[:SS] value, ignoring anything else."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.time.fromisoformat(value).replace(second=0, microsecond=0)
    except ValueError:
        return None


def is_co2_controller(device: object) -> bool:
    """Return whether a runtime client is a Chihiros CO2 controller."""
    return is_device_kind(device, DeviceKind.CO2_CONTROLLER)


async def async_write_co2_schedule(
    client: Co2ChihirosClient,
    schedule: Co2ScheduleState,
    *,
    enabled: bool,
    start: datetime.time,
    end: datetime.time,
) -> None:
    """Write the schedule, then commit it locally only after the device accepted it."""
    try:
        if enabled:
            await client.set_schedule(start, end)
        else:
            await client.clear_schedule(start, end)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    except Exception as ex:
        schedule.enabled = None
        raise HomeAssistantError(f"Could not update the CO2 schedule of {client.name}: {ex}") from ex
    schedule.enabled = enabled
    schedule.start = start
    schedule.end = end


class ChihirosCo2Entity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Shared naming, availability and schedule access."""

    _attr_should_poll = False
    _attr_assumed_state = True

    def __init__(self, data: Co2ChihirosData, unique_id_suffix: str, name_suffix: str) -> None:
        """Initialize the CO2 entity."""
        super().__init__(data.coordinator)
        self._client = cast(Co2ChihirosClient, data.device)
        self._schedule = data.co2_schedule
        self._attr_name = chihiros_entity_name(data.device, name_suffix)
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, unique_id_suffix)
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    @property
    def available(self) -> bool:
        """Return whether the device is reachable (or faked)."""
        if self.coordinator.always_available:
            return True
        return super().available

    async def _async_write(self, *, enabled: bool, start: datetime.time, end: datetime.time) -> None:
        async with self._schedule.lock:
            try:
                await async_write_co2_schedule(self._client, self._schedule, enabled=enabled, start=start, end=end)
            finally:
                self.coordinator.async_update_listeners()


class ChihirosCo2ScheduleSwitch(ChihirosCo2Entity, SwitchEntity, RestoreEntity):
    """Enable or disable the daily CO2 schedule."""

    _attr_icon = "mdi:molecule-co2"

    def __init__(self, data: Co2ChihirosData) -> None:
        """Initialize the schedule switch."""
        super().__init__(data, "co2_schedule", "CO2")
        self._was_available = False
        self._cancel_retry: Any = None
        self._failed_resyncs = 0

    async def async_added_to_hass(self) -> None:
        """Restore the last written state, then keep the device schedule and clock in step."""
        await super().async_added_to_hass()
        if (state := await self.async_get_last_state()) is not None:
            self._restore(state)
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

    def _restore(self, state: State) -> None:
        """Restore the schedule; the switch also restores the times, so a re-sync never races the time entities."""
        if state.state in (STATE_ON, STATE_OFF):
            self._schedule.enabled = state.state == STATE_ON
        for attribute, field in ((ATTR_ON_TIME, "start"), (ATTR_OFF_TIME, "end")):
            if (restored := _parse_time(state.attributes.get(attribute))) is not None:
                setattr(self._schedule, field, restored)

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
                await async_write_co2_schedule(
                    self._client, schedule, enabled=True, start=schedule.start, end=schedule.end
                )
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
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose the times this switch writes, for restoration and automations."""
        return {
            ATTR_ON_TIME: self._schedule.start.isoformat(timespec="minutes"),
            ATTR_OFF_TIME: self._schedule.end.isoformat(timespec="minutes"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write the daily on/off slots."""
        await self._async_write(enabled=True, start=self._schedule.start, end=self._schedule.end)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear both slots so the valve stays closed."""
        self._async_cancel_retry()
        await self._async_write(enabled=False, start=self._schedule.start, end=self._schedule.end)


class ChihirosCo2Time(ChihirosCo2Entity, TimeEntity, RestoreEntity):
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

    async def async_added_to_hass(self) -> None:
        """Restore the last written time without re-sending it."""
        await super().async_added_to_hass()
        if (state := await self.async_get_last_state()) is None:
            return
        if (restored := _parse_time(state.state)) is None:
            return
        if self._is_start:
            self._schedule.start = restored
        else:
            self._schedule.end = restored

    @property
    def native_value(self) -> datetime.time:
        """Return the scheduled time."""
        return self._schedule.start if self._is_start else self._schedule.end

    async def async_set_value(self, value: datetime.time) -> None:
        """Store the time and rewrite the schedule while it is enabled."""
        value = value.replace(second=0, microsecond=0)
        start = value if self._is_start else self._schedule.start
        end = self._schedule.end if self._is_start else value
        if self._schedule.enabled:
            await self._async_write(enabled=True, start=start, end=end)
            return
        if start == end:
            raise HomeAssistantError("CO2 on and off time must differ")
        self._schedule.start = start
        self._schedule.end = end
        self.coordinator.async_update_listeners()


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
