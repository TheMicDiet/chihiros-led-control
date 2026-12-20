"""Home Assistant service for replacing a CO2 controller's schedule."""

from __future__ import annotations

import datetime
import re
from typing import Any

import voluptuous as vol
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

from .co2 import Co2ScheduleRow
from .const import DOMAIN
from .models import Co2ChihirosData
from .service_utils import DEVICE_SELECTOR_SCHEMA, resolve_service_device
from .vendor.chihiros_led_control.exceptions import CharacteristicMissingError

_OVERRIDE_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError, ValueError)

SERVICE_SET_CO2_SCHEDULE = "set_co2_schedule"
SERVICE_CO2_TEMPORARY_OVERRIDE = "co2_temporary_override"
SERVICE_CO2_CANCEL_OVERRIDE = "co2_cancel_override"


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
    expected = {row["row_id"]: _schedule_row(row) for row in call.data["expected"]}
    if len(expected) != len(call.data["expected"]):
        raise HomeAssistantError("The expected CO2 schedule contains a duplicate row")
    periods = [(row.get("row_id"), _schedule_row(row)) for row in call.data["periods"]]
    await data.co2_schedule.async_set_schedule(expected, periods)


SET_CO2_OVERRIDE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=180)),
        vol.Required("on"): vol.Boolean(),
        vol.Optional("seconds", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=59)),
    }
)


def _require_apro_co2(data: Any) -> Co2ChihirosData:
    if not isinstance(data, Co2ChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a CO2 controller")
    if not data.device.supports_temporary_override:
        raise HomeAssistantError("Temporary override is only supported on APRO CO2 controllers (DYAPRCO2)")
    return data


async def _async_co2_temporary_override(call: ServiceCall) -> None:
    data = _require_apro_co2(resolve_service_device(call.hass, call.data))
    minutes = int(call.data["minutes"])
    seconds = int(call.data["seconds"])
    on = bool(call.data["on"])
    try:
        await data.device.set_temporary_override(minutes, on=on, duration_seconds=seconds)
    except _OVERRIDE_ERRORS as ex:
        raise HomeAssistantError(f"Could not start temporary CO2 override: {ex}") from ex
    await data.co2_schedule.async_set_override_state(minutes, on=on, seconds=seconds)


async def _async_co2_cancel_override(call: ServiceCall) -> None:
    data = _require_apro_co2(resolve_service_device(call.hass, call.data))
    try:
        await data.device.cancel_temporary_override()
    except _OVERRIDE_ERRORS as ex:
        raise HomeAssistantError(f"Could not cancel temporary CO2 override: {ex}") from ex
    await data.co2_schedule.async_clear_override_state()


def async_register_co2_service(hass: HomeAssistant) -> None:
    """Register the services while a CO2 controller is configured."""
    if not hass.services.has_service(DOMAIN, SERVICE_SET_CO2_SCHEDULE):
        hass.services.async_register(
            DOMAIN, SERVICE_SET_CO2_SCHEDULE, _async_set_co2_schedule, schema=SET_CO2_SCHEDULE_SCHEMA
        )
    if not hass.services.has_service(DOMAIN, SERVICE_CO2_TEMPORARY_OVERRIDE):
        hass.services.async_register(
            DOMAIN, SERVICE_CO2_TEMPORARY_OVERRIDE, _async_co2_temporary_override, schema=SET_CO2_OVERRIDE_SCHEMA
        )
    if not hass.services.has_service(DOMAIN, SERVICE_CO2_CANCEL_OVERRIDE):
        hass.services.async_register(
            DOMAIN, SERVICE_CO2_CANCEL_OVERRIDE, _async_co2_cancel_override, schema=vol.Schema(DEVICE_SELECTOR_SCHEMA)
        )


def async_remove_co2_service(hass: HomeAssistant) -> None:
    """Remove the services after the last CO2 controller is unloaded."""
    for service in (SERVICE_SET_CO2_SCHEDULE, SERVICE_CO2_TEMPORARY_OVERRIDE, SERVICE_CO2_CANCEL_OVERRIDE):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
