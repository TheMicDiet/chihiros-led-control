"""Chihiros Home Assistant integration setup."""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.file import WriteError

from .co2 import Co2Schedule, co2_schedule_store
from .co2_linking import async_notify_light_entries_changed
from .co2_services import async_register_co2_service, async_remove_co2_service
from .const import CONF_MASTER_ADDRESS, DOMAIN
from .coordinator import HEATER_STATUS_INTERVAL, ChihirosDataUpdateCoordinator, commanded_mode_store
from .dose_estimate import async_start_dose_counting
from .dose_history import DoseHistory
from .dosing import (
    DosingCalibrationTracker,
    DosingDailyTotals,
    DosingProgrammingTracker,
    async_remove_excess_pump_entities,
    entry_pump_count,
    is_legacy_dosing_pump,
)
from .dosing_services import async_register_dosing_service, async_remove_dosing_service
from .fake import FakeHeaterDevice, FakeLedDevice
from .frontend import async_register_card
from .heater_schedule import HeaterScheduleStore, heater_schedule_store
from .led_controls import LightScheduleStore, light_schedule_store
from .led_schedule import async_remove_obsolete_light_entities
from .master_slave_services import (
    async_register_pump_services,
    async_register_stirrer_link_services,
    async_remove_pump_services,
    async_remove_stirrer_link_services,
)
from .models import (
    ChihirosData,
    Co2ChihirosData,
    DosingChihirosData,
    FanChihirosData,
    HeaterChihirosData,
    LedChihirosData,
    StirrerChannelState,
    StirrerChihirosData,
)
from .runtime import (
    Co2ChihirosClient,
    FanChihirosClient,
    HeaterChihirosClient,
    LedChihirosClient,
    resolve_chihiros_runtime,
)
from .schedule_services import async_register_schedule_services, async_remove_schedule_services
from .standalone_fan import FanScheduleStore, async_register_fan_service, async_remove_fan_service, fan_schedule_store
from .stirrer import entry_stirrer_channel_count, set_stirrer_pre_run_entities_enabled
from .stirrer_services import async_register_stirrer_service, async_remove_stirrer_service
from .vendor.chihiros_led_control.models import DeviceKind

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.LIGHT,
    Platform.SWITCH,
    Platform.SENSOR,
    Platform.NUMBER,
    Platform.BUTTON,
    Platform.FAN,
    Platform.SELECT,
    Platform.TEXT,
    Platform.TIME,
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the optional Chihiros dashboard card."""
    async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Chihiros, releasing every acquired resource if setup fails."""
    runtime = await resolve_chihiros_runtime(hass, entry)
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(runtime.client.disconnect)
        coordinator = ChihirosDataUpdateCoordinator(
            hass,
            runtime.client,
            runtime.address,
            always_available=runtime.always_available,
        )
        cleanup.push_async_callback(coordinator.async_close)
        await coordinator.async_load_commanded_mode(entry.entry_id)
        coordinator.async_start_bluetooth()
        data = await _async_create_entry_data(hass, entry, coordinator, cleanup)
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = data
        cleanup.callback(_async_remove_entry_data, hass, entry.entry_id)
        _async_update_services(hass)
        cleanup.push_async_callback(hass.config_entries.async_unload_platforms, entry, PLATFORMS)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        _async_start_family_data(hass, entry, data)
        if isinstance(data, HeaterChihirosData) and isinstance(data.device, FakeHeaterDevice):
            data.device.async_start_simulation(coordinator.commanded_mode, data.heater_schedule.saved_scenes)
            entry.async_on_unload(async_track_time_change(hass, data.device.async_advance_minute, second=0))
        elif isinstance(data, LedChihirosData) and isinstance(data.device, FakeLedDevice):
            data.device.async_start_simulation(coordinator.commanded_mode, data.light_schedule)
            entry.async_on_unload(async_track_time_change(hass, data.device.async_advance_minute, second=0))
        cleanup.pop_all()
    return True


def _async_start_status_refresh(data: ChihirosData) -> None:
    """Poll devices whose readings change without a notification: pump counters and heater readings."""
    if isinstance(data, DosingChihirosData):
        data.coordinator.async_start_status_refresh()
    elif isinstance(data, HeaterChihirosData):
        data.coordinator.async_start_status_refresh(HEATER_STATUS_INTERVAL)


def _async_start_family_data(hass: HomeAssistant, entry: ConfigEntry, data: ChihirosData) -> None:
    """Arm timers only after all platforms have loaded."""
    _async_start_status_refresh(data)
    if isinstance(data, LedChihirosData):
        data.light_schedule.temporary.start(data)
        data.light_schedule.acclimation.start(data)
        entry.async_on_unload(entry.add_update_listener(_async_light_entry_updated))
        async_notify_light_entries_changed(hass)
    elif isinstance(data, DosingChihirosData):
        entry.async_on_unload(async_start_dose_counting(hass, data))
    elif isinstance(data, StirrerChihirosData) and entry.data.get(CONF_MASTER_ADDRESS):
        set_stirrer_pre_run_entities_enabled(hass, data.coordinator.address, len(data.stirrer_states), enabled=True)
    elif isinstance(data, Co2ChihirosData):
        data.co2_schedule.async_start()


async def _async_light_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    data = hass.data[DOMAIN].get(entry.entry_id)
    if isinstance(data, LedChihirosData) and data.title != entry.title:
        data.title = entry.title
        async_notify_light_entries_changed(hass)


async def _async_create_entry_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: ChihirosDataUpdateCoordinator,
    cleanup: AsyncExitStack,
) -> ChihirosData:
    """Load family records while registering cleanup before their first await."""
    client = coordinator.api
    address = coordinator.address
    if client.device_kind is DeviceKind.MAG_STIRRER:
        states = [StirrerChannelState() for _ in range(entry_stirrer_channel_count(entry))]
        programming = DosingProgrammingTracker(hass, address)
        await programming.async_load()
        return StirrerChihirosData(entry.title, client, coordinator, states, programming)
    if client.device_kind is DeviceKind.DOSING_PUMP:
        totals = DosingDailyTotals(hass, address, entry_pump_count(entry, client))
        async_remove_excess_pump_entities(hass, entry, address, totals.pump_count)
        cleanup.push_async_callback(totals.async_close)
        await totals.async_load()
        programming = DosingProgrammingTracker(hass, address, DoseHistory(legacy_pump=is_legacy_dosing_pump(client)))
        await programming.async_load()
        calibration = DosingCalibrationTracker(hass, address)
        await calibration.async_load()
        coordinator.dosing_counter_observer = totals.containers.async_observe
        return DosingChihirosData(
            entry.title, client, coordinator, totals, [1.0] * totals.pump_count, programming, calibration
        )
    return await _async_create_other_data(hass, entry, coordinator, cleanup)


async def _async_create_other_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: ChihirosDataUpdateCoordinator,
    cleanup: AsyncExitStack,
) -> ChihirosData:
    """Create the data of CO2 controllers, heaters and lamps."""
    client = coordinator.api
    if client.device_kind is DeviceKind.CO2_CONTROLLER:
        schedule = Co2Schedule(cast(Co2ChihirosClient, client), coordinator, entry.entry_id)
        cleanup.push_async_callback(schedule.async_close)
        await schedule.async_load()
        return Co2ChihirosData(entry.title, client, coordinator, schedule)
    if client.device_kind is DeviceKind.HEATER:
        store = HeaterScheduleStore(hass, coordinator.address)
        await store.async_load()
        return HeaterChihirosData(entry.title, cast(HeaterChihirosClient, client), coordinator, store)
    if client.device_kind is DeviceKind.FAN:
        fan_store = FanScheduleStore(hass, coordinator.address)
        await fan_store.async_load()
        await fan_store.async_migrate_temp_pair(hass, coordinator.address)
        return FanChihirosData(entry.title, cast(FanChihirosClient, client), coordinator, fan_store)
    if client.device_kind is DeviceKind.LED:
        return await _async_create_led_data(hass, entry, coordinator)
    return ChihirosData(entry.title, client, coordinator)


async def _async_create_led_data(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: ChihirosDataUpdateCoordinator
) -> LedChihirosData:
    """Load the lamp's draft and write history without sending device commands."""
    async_remove_obsolete_light_entities(hass, entry, coordinator.address)
    store = LightScheduleStore(hass, coordinator.address)
    await store.async_load()
    return LedChihirosData(entry.title, cast(LedChihirosClient, coordinator.api), coordinator, store)


def _async_remove_entry_data(hass: HomeAssistant, entry_id: str) -> None:
    """Withdraw failed setup state and its capability-dependent services."""
    if isinstance(hass.data.get(DOMAIN, {}).pop(entry_id, None), LedChihirosData):
        async_notify_light_entries_changed(hass)
    _async_update_services(hass)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        chihiros_data: ChihirosData = hass.data[DOMAIN].pop(entry.entry_id)
        if isinstance(chihiros_data, LedChihirosData):
            async_notify_light_entries_changed(hass)
        if isinstance(chihiros_data, Co2ChihirosData):
            await chihiros_data.co2_schedule.async_close()
        await chihiros_data.coordinator.async_close()
        try:
            await _async_close_family_data(chihiros_data)
        except WriteError:
            _LOGGER.exception("Could not save device state while unloading %s", entry.title)
        finally:
            _async_update_services(hass)
            await chihiros_data.device.disconnect()
    return unload_ok


async def _async_close_family_data(chihiros_data: ChihirosData) -> None:
    """Stop family trackers and flush pending settings before reload."""
    if isinstance(chihiros_data, LedChihirosData):
        chihiros_data.light_schedule.temporary.close()
        chihiros_data.light_schedule.acclimation.close()
        await chihiros_data.light_schedule.async_close()
    elif isinstance(chihiros_data, HeaterChihirosData):
        await chihiros_data.heater_schedule.async_close()
    elif isinstance(chihiros_data, DosingChihirosData):
        await chihiros_data.dosing_totals.async_close()


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Discard command history when the device is removed, not on reload."""
    await commanded_mode_store(hass, entry.entry_id).async_remove()
    await co2_schedule_store(hass, entry.entry_id).async_remove()
    if entry.unique_id is not None:
        await light_schedule_store(hass, entry.unique_id).async_remove()
        await heater_schedule_store(hass, entry.unique_id).async_remove()
        await fan_schedule_store(hass, entry.unique_id).async_remove()


_FAMILY_SERVICES = (
    (DeviceKind.CO2_CONTROLLER, async_register_co2_service, async_remove_co2_service),
    (DeviceKind.LED, async_register_schedule_services, async_remove_schedule_services),
    (DeviceKind.DOSING_PUMP, async_register_dosing_service, async_remove_dosing_service),
    (DeviceKind.DOSING_PUMP, async_register_pump_services, async_remove_pump_services),
    (DeviceKind.MAG_STIRRER, async_register_stirrer_service, async_remove_stirrer_service),
    (DeviceKind.MAG_STIRRER, async_register_stirrer_link_services, async_remove_stirrer_link_services),
    (DeviceKind.FAN, async_register_fan_service, async_remove_fan_service),
)


def _async_update_services(hass: HomeAssistant) -> None:
    """Register services for the capabilities of configured devices."""
    kinds = {data.device.device_kind for data in hass.data.get(DOMAIN, {}).values()}
    for kind, register, remove in _FAMILY_SERVICES:
        (register if kind in kinds else remove)(hass)
