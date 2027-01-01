"""Home Assistant service for replacing a CO2 controller's schedule."""

from __future__ import annotations

import datetime
import re
from typing import Any

import voluptuous as vol
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service

from .co2 import Co2ScheduleRow
from .co2_linking import (
    async_set_co2_master,
    async_sync_co2_from_master,
    entry_for_address,
)
from .const import DOMAIN
from .lib.chihiros_led_control.exceptions import CharacteristicMissingError
from .models import Co2ChihirosData, LedChihirosData
from .service_utils import (
    ATTR_ADDRESS,
    ATTR_DEVICE_ID,
    ATTR_ENTRY_ID,
    DEVICE_SELECTOR_SCHEMA,
    async_require_device_control,
    resolve_service_device,
)

_OVERRIDE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError, ValueError)

SERVICE_SET_CO2_SCHEDULE = "set_co2_schedule"
SERVICE_CO2_OVERRIDE = "co2_override"
SERVICE_CO2_SET_LINKED_SCENE = "co2_set_linked_scene"
SERVICE_SET_CO2_MASTER = "set_co2_master"
SERVICE_SYNC_CO2_FROM_MASTER = "sync_co2_from_master"


def _row_id(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise vol.Invalid("row_id must be a positive integer")
    return value


def _time(value: Any) -> datetime.time:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{2}:[0-9]{2}", value) is None:
        raise vol.Invalid("Time must be in HH:MM format")
    try:
        return datetime.time(int(value[:2]), int(value[3:]))
    except ValueError as ex:
        raise vol.Invalid("Time must be in HH:MM format") from ex


def _row_schema(*, existing: bool) -> vol.Schema:
    row_id = vol.Required("row_id") if existing else vol.Optional("row_id")
    return vol.Schema(
        {row_id: _row_id, vol.Required("start"): _time, vol.Required("end"): _time, vol.Required("enabled"): bool}
    )


SET_CO2_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required("expected"): [_row_schema(existing=True)],
        vol.Required("periods"): [_row_schema(existing=False)],
    }
)


def _schedule_row(row: dict[str, Any]) -> Co2ScheduleRow:
    return Co2ScheduleRow(row["start"], row["end"], row["enabled"])


async def _async_set_co2_schedule(call: ServiceCall) -> None:
    data = resolve_service_device(call.hass, call.data)
    if not isinstance(data, Co2ChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a CO2 controller")
    if data.device.supports_linked_co2:
        raise HomeAssistantError("Classic CO2 schedules are not supported on DYNCO2 / DYNSCO2 controllers")
    await async_require_device_control(call, data, [("switch", "co2_schedule")])
    expected = {row["row_id"]: _schedule_row(row) for row in call.data["expected"]}
    if len(expected) != len(call.data["expected"]):
        raise HomeAssistantError("The expected CO2 schedule contains a duplicate row")
    periods = [(row.get("row_id"), _schedule_row(row)) for row in call.data["periods"]]
    await data.co2_schedule.async_set_schedule(expected, periods)


def _override_mode(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, str) and (normalized := value.lower()) in ("on", "off", "cancel"):
        return normalized
    raise vol.Invalid("mode must be 'on', 'off', or 'cancel'")


def _validate_co2_override(data: dict[str, Any]) -> dict[str, Any]:
    if data["mode"] != "cancel" and "minutes" not in data:
        raise vol.Invalid("minutes is required when mode is 'on' or 'off'")
    return data


CO2_OVERRIDE_SCHEMA = vol.All(
    vol.Schema(
        {
            **DEVICE_SELECTOR_SCHEMA,
            vol.Required("mode"): _override_mode,
            vol.Optional("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=180)),
            vol.Optional("seconds", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=59)),
        }
    ),
    _validate_co2_override,
)


def _require_apro_co2(data: Any) -> Co2ChihirosData:
    if not isinstance(data, Co2ChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a CO2 controller")
    if not data.device.supports_temporary_override:
        raise HomeAssistantError("Temporary override is only supported on APRO CO2 controllers (DYAPRCO2)")
    return data


async def _async_co2_override(call: ServiceCall) -> None:
    data = _require_apro_co2(resolve_service_device(call.hass, call.data))
    await async_require_device_control(call, data, [("switch", "co2_schedule")])
    mode = call.data["mode"]
    async with data.co2_schedule.lock:
        data.co2_schedule.check_open()
        if mode == "cancel":
            try:
                await data.device.cancel_temporary_override()
            except _OVERRIDE_ERRORS as ex:
                raise HomeAssistantError(f"Could not cancel temporary CO2 override: {ex}") from ex
            await data.co2_schedule.async_clear_override_state_locked()
            return
        minutes = int(call.data["minutes"])
        seconds = int(call.data["seconds"])
        on = mode == "on"
        try:
            await data.device.set_temporary_override(minutes, on=on, duration_seconds=seconds)
        except _OVERRIDE_ERRORS as ex:
            raise HomeAssistantError(f"Could not start temporary CO2 override: {ex}") from ex
        await data.co2_schedule.async_set_override_state_locked(minutes, on=on, seconds=seconds)


SET_CO2_LINKED_SCENE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required("start"): _time,
        vol.Required("end"): _time,
        vol.Optional("weekdays", default=127): vol.All(vol.Coerce(int), vol.Range(min=1, max=127)),
        vol.Optional("offset_minutes", default=0): vol.All(vol.Coerce(int), vol.Range(min=-720, max=720)),
        vol.Optional("cancel", default=False): vol.Boolean(),
    }
)


def _require_linked_co2(data: Any) -> Co2ChihirosData:
    if not isinstance(data, Co2ChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a CO2 controller")
    if not data.device.supports_linked_co2:
        raise HomeAssistantError("Linked CO2 commands are only supported on DYNCO2 / DYNSCO2 controllers")
    return data


async def _async_co2_set_linked_scene(call: ServiceCall) -> None:
    data = _require_linked_co2(resolve_service_device(call.hass, call.data))
    await async_require_device_control(call, data, [("switch", "co2_manual")])
    try:
        await data.device.set_linked_scene(
            call.data["start"],
            call.data["end"],
            int(call.data["weekdays"]),
            cancel=bool(call.data["cancel"]),
            offset_minutes=int(call.data["offset_minutes"]),
        )
    except _OVERRIDE_ERRORS as ex:
        raise HomeAssistantError(f"Could not update linked CO2 scene: {ex}") from ex


SET_CO2_MASTER_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Exclusive("master_device_id", "master"): vol.All(str, vol.Length(min=1)),
        vol.Exclusive("master_entry_id", "master"): vol.All(str, vol.Length(min=1)),
        vol.Exclusive("master_address", "master"): vol.All(str, vol.Length(min=1)),
        vol.Optional("delay_minutes", default=0): vol.All(vol.Coerce(int), vol.Range(min=-720, max=720)),
        vol.Optional("sync_now", default=True): vol.Boolean(),
    }
)


def _resolve_master_light(hass: HomeAssistant, call_data: dict[str, Any]) -> LedChihirosData | None:
    for src_key, dst_key in (
        ("master_device_id", ATTR_DEVICE_ID),
        ("master_entry_id", ATTR_ENTRY_ID),
        ("master_address", ATTR_ADDRESS),
    ):
        if call_data.get(src_key):
            master = resolve_service_device(hass, {dst_key: call_data[src_key]})
            if not isinstance(master, LedChihirosData):
                raise HomeAssistantError(f"{master.device.name} is not a light")
            return master
    return None


async def _async_set_co2_master(call: ServiceCall) -> None:
    data = _require_linked_co2(resolve_service_device(call.hass, call.data))
    entry = entry_for_address(call.hass, data.device.address)
    if entry is None:
        raise HomeAssistantError(f"Could not find config entry for {data.device.name}")
    master = _resolve_master_light(call.hass, dict(call.data))
    await async_set_co2_master(
        call.hass, entry, data, master, delay=int(call.data["delay_minutes"]), sync_now=call.data["sync_now"]
    )


async def _async_sync_co2_from_master(call: ServiceCall) -> None:
    data = _require_linked_co2(resolve_service_device(call.hass, call.data))
    await async_require_device_control(call, data, [("switch", "co2_manual")])
    entry = entry_for_address(call.hass, data.device.address)
    if entry is None:
        raise HomeAssistantError(f"{data.device.name} is not linked to a master light")
    await async_sync_co2_from_master(call.hass, entry, data)


_CO2_SERVICES = (
    (SERVICE_SET_CO2_SCHEDULE, _async_set_co2_schedule, SET_CO2_SCHEDULE_SCHEMA, False),
    (SERVICE_CO2_OVERRIDE, _async_co2_override, CO2_OVERRIDE_SCHEMA, False),
    (SERVICE_CO2_SET_LINKED_SCENE, _async_co2_set_linked_scene, SET_CO2_LINKED_SCENE_SCHEMA, False),
    (SERVICE_SET_CO2_MASTER, _async_set_co2_master, SET_CO2_MASTER_SCHEMA, True),
    (SERVICE_SYNC_CO2_FROM_MASTER, _async_sync_co2_from_master, vol.Schema(DEVICE_SELECTOR_SCHEMA), False),
)


def async_register_co2_service(hass: HomeAssistant) -> None:
    """Register the services while a CO2 controller is configured."""
    for name, handler, schema, admin_only in _CO2_SERVICES:
        if hass.services.has_service(DOMAIN, name):
            continue
        if admin_only:
            async_register_admin_service(hass, DOMAIN, name, handler, schema=schema)
        else:
            hass.services.async_register(DOMAIN, name, handler, schema=schema)


def async_remove_co2_service(hass: HomeAssistant) -> None:
    """Remove the services after the last CO2 controller is unloaded."""
    for name, _handler, _schema, _admin_only in _CO2_SERVICES:
        if hass.services.has_service(DOMAIN, name):
            hass.services.async_remove(DOMAIN, name)
