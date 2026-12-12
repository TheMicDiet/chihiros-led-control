"""Chihiros Home Assistant integration setup."""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .co2 import Co2Schedule, co2_schedule_store
from .const import CONF_MASTER_ADDRESS, DOMAIN
from .container import DosingContainerTracker
from .coordinator import ChihirosDataUpdateCoordinator, commanded_mode_store
from .dosing import (
    DosingCalibrationTracker,
    DosingDailyTotals,
    DosingProgrammingTracker,
    async_remove_excess_pump_entities,
    entry_pump_count,
    entry_stirrer_channel_count,
)
from .dosing_services import async_register_dosing_service, async_remove_dosing_service
from .heater_schedule import async_create_heater_schedule
from .led_controls import LightControls, supports_light_controls
from .led_schedule import async_remove_replaced_mode_entities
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
    HeaterChihirosData,
    LedChihirosData,
    StirrerChannelState,
    StirrerChihirosData,
)
from .runtime import Co2ChihirosClient, is_device_kind, resolve_chihiros_runtime
from .schedule_services import async_register_schedule_services, async_remove_schedule_services
from .stirrer import set_stirrer_pre_run_entities_enabled
from .stirrer_services import async_register_stirrer_service, async_remove_stirrer_service
from .vendor.chihiros_led_control.models import DeviceKind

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
        if isinstance(data, DosingChihirosData):
            coordinator.async_start_dosing_refresh()
        if isinstance(data, StirrerChihirosData) and entry.data.get(CONF_MASTER_ADDRESS):
            set_stirrer_pre_run_entities_enabled(hass, runtime.address, len(data.stirrer_states), enabled=True)
        if isinstance(data, Co2ChihirosData):
            data.co2_schedule.async_start()
        cleanup.pop_all()
    return True


async def _async_create_entry_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: ChihirosDataUpdateCoordinator,
    cleanup: AsyncExitStack,
) -> ChihirosData:
    """Load family records while registering cleanup before their first await."""
    client = coordinator.api
    address = coordinator.address
    if is_device_kind(client, DeviceKind.MAG_STIRRER):
        states = [StirrerChannelState() for _ in range(entry_stirrer_channel_count(entry))]
        programming = DosingProgrammingTracker(hass, address)
        await programming.async_load()
        return StirrerChihirosData(entry.title, client, coordinator, states, programming)
    if is_device_kind(client, DeviceKind.DOSING_PUMP):
        totals = DosingDailyTotals(hass, address, entry_pump_count(entry, client))
        async_remove_excess_pump_entities(hass, entry, address, totals.pump_count)
        cleanup.callback(totals.async_close)
        await totals.async_load()
        programming = DosingProgrammingTracker(hass, address)
        await programming.async_load()
        calibration = DosingCalibrationTracker(hass, address)
        await calibration.async_load()
        containers = DosingContainerTracker(hass, address, totals.pump_count)
        await containers.async_load()
        return DosingChihirosData(
            entry.title, client, coordinator, totals, [1.0] * totals.pump_count, programming, calibration, containers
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
    if is_device_kind(client, DeviceKind.CO2_CONTROLLER):
        schedule = Co2Schedule(cast(Co2ChihirosClient, client), coordinator, entry.entry_id)
        cleanup.push_async_callback(schedule.async_close)
        await schedule.async_load()
        return Co2ChihirosData(entry.title, client, coordinator, schedule)
    if is_device_kind(client, DeviceKind.HEATER):
        store = await async_create_heater_schedule(hass, coordinator.address)
        return HeaterChihirosData(entry.title, client, coordinator, heater_schedule=store)
    if is_device_kind(client, DeviceKind.LED):
        return await _async_create_led_data(hass, entry, coordinator, cleanup)
    return ChihirosData(entry.title, client, coordinator)


async def _async_create_led_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: ChihirosDataUpdateCoordinator,
    cleanup: AsyncExitStack,
) -> LedChihirosData:
    """Attach the Home Assistant-side light controls to lamps that store scene schedules."""
    client = coordinator.api
    async_remove_replaced_mode_entities(hass, entry, coordinator.address)
    data = LedChihirosData(entry.title, client, coordinator)
    if supports_light_controls(client):
        controls = LightControls(hass, coordinator, client, data.cancel_fades)
        cleanup.push_async_callback(controls.async_close)
        await controls.async_load()
        data.light_controls = controls
    return data


def _async_remove_entry_data(hass: HomeAssistant, entry_id: str) -> None:
    """Withdraw failed setup state and its capability-dependent services."""
    hass.data.get(DOMAIN, {}).pop(entry_id, None)
    _async_update_services(hass)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        chihiros_data: ChihirosData = hass.data[DOMAIN].pop(entry.entry_id)
        if isinstance(chihiros_data, Co2ChihirosData):
            await chihiros_data.co2_schedule.async_close()
        await chihiros_data.coordinator.async_close()
        await _async_close_family_data(chihiros_data)
        _async_update_services(hass)
        await chihiros_data.device.disconnect()
    return unload_ok


async def _async_close_family_data(chihiros_data: ChihirosData) -> None:
    """Stop the family's Home Assistant-side features and write their pending state."""
    if isinstance(chihiros_data, LedChihirosData):
        chihiros_data.cancel_fades()
        if chihiros_data.light_controls is not None:
            await chihiros_data.light_controls.async_close()
    if isinstance(chihiros_data, DosingChihirosData):
        chihiros_data.dosing_totals.async_close()
        if chihiros_data.containers is not None:
            await chihiros_data.containers.async_flush()


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Discard command history when the device is removed, not on reload."""
    await commanded_mode_store(hass, entry.entry_id).async_remove()
    await co2_schedule_store(hass, entry.entry_id).async_remove()


def _async_update_services(hass: HomeAssistant) -> None:
    """Register services for the capabilities of configured devices."""
    if _has_light_devices(hass):
        async_register_schedule_services(hass)
    else:
        async_remove_schedule_services(hass)
    if _has_dosing_devices(hass):
        async_register_dosing_service(hass)
        async_register_pump_services(hass)
    else:
        async_remove_dosing_service(hass)
        async_remove_pump_services(hass)
    if _has_stirrer_devices(hass):
        async_register_stirrer_service(hass)
        async_register_stirrer_link_services(hass)
    else:
        async_remove_stirrer_service(hass)
        async_remove_stirrer_link_services(hass)


def _has_light_devices(hass: HomeAssistant) -> bool:
    return any(is_device_kind(data.device, DeviceKind.LED) for data in hass.data.get(DOMAIN, {}).values())


def _has_dosing_devices(hass: HomeAssistant) -> bool:
    return any(is_device_kind(data.device, DeviceKind.DOSING_PUMP) for data in hass.data.get(DOMAIN, {}).values())


def _has_stirrer_devices(hass: HomeAssistant) -> bool:
    return any(is_device_kind(data.device, DeviceKind.MAG_STIRRER) for data in hass.data.get(DOMAIN, {}).values())
