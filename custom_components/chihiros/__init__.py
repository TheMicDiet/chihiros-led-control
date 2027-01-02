"""Chihiros Home Assistant integration setup."""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.file import WriteError

from .calibration_flow import calibration_issue_id
from .co2 import Co2Schedule, async_remove_obsolete_co2_entities, co2_schedule_store
from .co2_linking import async_notify_light_entries_changed
from .co2_services import async_register_co2_service, async_remove_co2_service
from .const import DOMAIN
from .container import legacy_dosing_containers_store
from .coordinator import HEATER_STATUS_INTERVAL, ChihirosDataUpdateCoordinator, commanded_mode_store
from .dose_estimate import async_start_dose_counting
from .dose_history import DoseHistory
from .dosing import (
    DosingCalibrationTracker,
    DosingDailyTotals,
    DosingProgrammingTracker,
    async_remove_excess_pump_entities,
    dosing_calibration_store,
    dosing_daily_totals_store,
    dosing_programming_store,
    entry_pump_count,
    is_legacy_dosing_pump,
)
from .dosing_services import async_register_dosing_service, async_remove_dosing_service
from .fake import async_start_fake_simulation
from .frontend import async_register_card
from .heater_schedule import (
    HeaterScheduleStore,
    async_register_heater_service,
    async_remove_heater_service,
    async_remove_obsolete_heater_entities,
    heater_schedule_store,
)
from .led_controls import LightScheduleStore, light_schedule_store
from .led_schedule import async_remove_obsolete_light_entities
from .lib.chihiros_led_control.models import DeviceKind, LedFeature
from .light import async_register_level_service, async_remove_level_service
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
    StirrerChihirosData,
)
from .number import FanTemperaturePair, async_register_vivid_fan_service, async_remove_vivid_fan_service
from .periodic_sync import (
    async_register_sync_service,
    async_remove_sync_service,
    build_periodic_sync_scheduler,
)
from .runtime import (
    Co2ChihirosClient,
    FanChihirosClient,
    HeaterChihirosClient,
    LedChihirosClient,
    has_led_feature,
    resolve_chihiros_runtime,
)
from .schedule_services import async_register_schedule_services, async_remove_schedule_services
from .standalone_fan import FanScheduleStore, async_register_fan_service, async_remove_fan_service, fan_schedule_store
from .stirrer import (
    async_remove_excess_stirrer_entities,
    entry_stirrer_channel_count,
    set_stirrer_pre_run_entities_enabled,
    stirrer_states,
)
from .stirrer_services import async_register_stirrer_service, async_remove_stirrer_service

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
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the optional Chihiros dashboard card."""
    await async_register_card(hass)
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
        _async_start_family_data(hass, entry, data, cleanup)
        if cancel_simulation := async_start_fake_simulation(hass, data):
            entry.async_on_unload(cancel_simulation)
        cleanup.pop_all()
    return True


def _async_start_family_data(
    hass: HomeAssistant, entry: ConfigEntry, data: ChihirosData, cleanup: AsyncExitStack
) -> None:
    """Arm timers and status polling only after all platforms have loaded."""
    if isinstance(data, DosingChihirosData):
        data.coordinator.async_start_status_refresh()
        entry.async_on_unload(async_start_dose_counting(hass, data))
    elif isinstance(data, HeaterChihirosData):
        data.coordinator.async_start_status_refresh(HEATER_STATUS_INTERVAL)
    elif isinstance(data, LedChihirosData):
        data.light_schedule.temporary.start(data)
        data.light_schedule.acclimation.start(data)
        last_options = dict(entry.options)

        async def _on_light_updated(hass: HomeAssistant, updated: ConfigEntry) -> None:
            nonlocal last_options
            current = hass.data[DOMAIN].get(updated.entry_id)
            if isinstance(current, LedChihirosData) and current.title != updated.title:
                current.title = updated.title
                async_notify_light_entries_changed(hass)
            if dict(updated.options) != last_options:
                last_options = dict(updated.options)
                await hass.config_entries.async_reload(updated.entry_id)

        entry.async_on_unload(entry.add_update_listener(_on_light_updated))
        async_notify_light_entries_changed(hass)
    elif isinstance(data, StirrerChihirosData):
        set_stirrer_pre_run_entities_enabled(hass, data.coordinator.address, len(data.stirrer_states), enabled=True)
    elif isinstance(data, Co2ChihirosData):
        data.co2_schedule.async_start()
    started_entries: set[str] = hass.data.setdefault(f"{DOMAIN}_sync_started", set())
    run_on_first_available = entry.entry_id not in started_entries
    started_entries.add(entry.entry_id)
    if (
        scheduler := build_periodic_sync_scheduler(hass, entry, data, run_on_first_available=run_on_first_available)
    ) is not None:
        data.periodic_sync = scheduler
        cleanup.push_async_callback(scheduler.async_close)
        scheduler.async_start()


async def _async_create_entry_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: ChihirosDataUpdateCoordinator,
    cleanup: AsyncExitStack,
) -> ChihirosData:
    """Load family records while registering cleanup before their first await."""
    client = coordinator.api
    address = coordinator.address
    kind = client.device_kind
    if kind is DeviceKind.MAG_STIRRER:
        channel_count = entry_stirrer_channel_count(entry)
        async_remove_excess_stirrer_entities(hass, entry, address, channel_count)
        programming = DosingProgrammingTracker(hass, address)
        await programming.async_load()
        states = stirrer_states(programming.device_settings, channel_count)
        return StirrerChihirosData(entry.title, client, coordinator, states, programming)
    if kind is DeviceKind.DOSING_PUMP:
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
    if kind is DeviceKind.CO2_CONTROLLER:
        async_remove_obsolete_co2_entities(hass, entry, address)
        schedule = Co2Schedule(cast(Co2ChihirosClient, client), coordinator, entry.entry_id)
        cleanup.push_async_callback(schedule.async_close)
        await schedule.async_load()
        return Co2ChihirosData(entry.title, client, coordinator, schedule)
    if kind is DeviceKind.HEATER:
        async_remove_obsolete_heater_entities(hass, entry, address)
        heater_store = HeaterScheduleStore(hass, address)
        cleanup.push_async_callback(heater_store.async_close)
        await heater_store.async_load()
        await heater_store.async_restore_protector(hass, address, cast(HeaterChihirosClient, client))
        return HeaterChihirosData(entry.title, cast(HeaterChihirosClient, client), coordinator, heater_store)
    if kind is DeviceKind.FAN:
        fan_store = FanScheduleStore(hass, address)
        await fan_store.async_load()
        await fan_store.async_migrate_temp_pair(hass, address)
        return FanChihirosData(entry.title, cast(FanChihirosClient, client), coordinator, fan_store)
    if kind is DeviceKind.LED:
        async_remove_obsolete_light_entities(hass, entry, address)
        led_store = LightScheduleStore(hass, address)
        cleanup.push_async_callback(led_store.async_close)
        await led_store.async_load()
        fan_pair = FanTemperaturePair() if has_led_feature(client, LedFeature.FAN) else None
        return LedChihirosData(entry.title, cast(LedChihirosClient, client), coordinator, led_store, fan_pair)
    return ChihirosData(entry.title, client, coordinator)


def _async_remove_entry_data(hass: HomeAssistant, entry_id: str) -> None:
    """Withdraw failed setup state and its capability-dependent services."""
    if isinstance(hass.data.get(DOMAIN, {}).pop(entry_id, None), LedChihirosData):
        async_notify_light_entries_changed(hass)
    _async_update_services(hass)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry, unwinding every resource even on cancellation."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        chihiros_data: ChihirosData = hass.data[DOMAIN].pop(entry.entry_id)
        if isinstance(chihiros_data, LedChihirosData):
            async_notify_light_entries_changed(hass)
        async with AsyncExitStack() as stack:
            stack.push_async_callback(chihiros_data.device.disconnect)
            stack.callback(_async_update_services, hass)
            stack.callback(ir.async_delete_issue, hass, DOMAIN, calibration_issue_id(entry.entry_id))
            stack.push_async_callback(_async_close_family_data_safe, entry.title, chihiros_data)
            stack.push_async_callback(chihiros_data.coordinator.async_close)
            if isinstance(chihiros_data, Co2ChihirosData):
                stack.push_async_callback(chihiros_data.co2_schedule.async_close)
            if chihiros_data.periodic_sync is not None:
                stack.push_async_callback(chihiros_data.periodic_sync.async_close)
    return unload_ok


async def _async_close_family_data_safe(title: str, chihiros_data: ChihirosData) -> None:
    """Stop family trackers and log storage write errors without aborting teardown."""
    try:
        await _async_close_family_data(chihiros_data)
    except WriteError:
        _LOGGER.exception("Could not save device state while unloading %s", title)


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
    if started := hass.data.get(f"{DOMAIN}_sync_started"):
        started.discard(entry.entry_id)
    ir.async_delete_issue(hass, DOMAIN, calibration_issue_id(entry.entry_id))
    await commanded_mode_store(hass, entry.entry_id).async_remove()
    await co2_schedule_store(hass, entry.entry_id).async_remove()
    if entry.unique_id is not None:
        await light_schedule_store(hass, entry.unique_id).async_remove()
        await heater_schedule_store(hass, entry.unique_id).async_remove()
        await fan_schedule_store(hass, entry.unique_id).async_remove()
        await dosing_daily_totals_store(hass, entry.unique_id).async_remove()
        await dosing_calibration_store(hass, entry.unique_id).async_remove()
        await dosing_programming_store(hass, entry.unique_id).async_remove()
        await legacy_dosing_containers_store(hass, entry.unique_id).async_remove()


_FAMILY_SERVICES = (
    (DeviceKind.CO2_CONTROLLER, async_register_co2_service, async_remove_co2_service),
    (DeviceKind.LED, async_register_schedule_services, async_remove_schedule_services),
    (DeviceKind.LED, async_register_level_service, async_remove_level_service),
    (DeviceKind.LED, async_register_vivid_fan_service, async_remove_vivid_fan_service),
    (DeviceKind.DOSING_PUMP, async_register_dosing_service, async_remove_dosing_service),
    (DeviceKind.DOSING_PUMP, async_register_pump_services, async_remove_pump_services),
    (DeviceKind.MAG_STIRRER, async_register_stirrer_service, async_remove_stirrer_service),
    (DeviceKind.MAG_STIRRER, async_register_stirrer_link_services, async_remove_stirrer_link_services),
    (DeviceKind.FAN, async_register_fan_service, async_remove_fan_service),
    (DeviceKind.HEATER, async_register_heater_service, async_remove_heater_service),
)


def _async_update_services(hass: HomeAssistant) -> None:
    """Register services for the capabilities of configured devices."""
    kinds = {data.device.device_kind for data in hass.data.get(DOMAIN, {}).values()}
    if kinds:
        async_register_sync_service(hass)
    else:
        async_remove_sync_service(hass)
    for kind, register, remove in _FAMILY_SERVICES:
        (register if kind in kinds else remove)(hass)
