"""Home Assistant service to program a magnetic stirrer's timer schedule."""

from __future__ import annotations

import datetime
import functools
from typing import Any

import voluptuous as vol
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import WriteError

from .const import CONF_MASTER_ADDRESS, DOMAIN
from .dosing import serialize_points
from .models import StirrerChihirosData
from .service_utils import (
    ATTR_WEEKDAYS,
    DEVICE_SELECTOR_SCHEMA,
    WEEKDAY_VALUES,
    frequency_from_service_data,
    parse_start_minutes,
    pump_channel,
    resolve_service_device,
)
from .stirrer import STIRRER_CHANNEL_MAX, stirrer_client
from .vendor.chihiros_led_control.protocol.dosing import DOSING_SCHEDULE_MAX_POINTS, DosingWorkPoint
from .vendor.chihiros_led_control.protocol.stirrer import (
    stirrer_dosage_for_minutes,
    validate_stirrer_work_points,
)

SERVICE_SET_STIR_SCHEDULE = "set_stir_schedule"
ATTR_CHANNEL = "channel"
ATTR_STIR_POINTS = "points"
ATTR_FREQUENCY = "frequency"
ATTR_ACTIVE = "active"
ATTR_FIRST_SETTING = "first_setting"

# App-side run-time limit (DOSING_CONTROL.md §6.5): work points are capped at
# 999 minutes (duplicateJudge's iteration bound).
STIRRER_MAX_MINUTES = 999

STIR_POINT_SCHEMA = vol.Schema(
    {
        vol.Required("start"): vol.Any(str, datetime.time),
        vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=STIRRER_MAX_MINUTES)),
    }
)

_CHANNEL_VALIDATOR = vol.All(pump_channel, vol.Range(min=1, max=STIRRER_CHANNEL_MAX))

STIRRER_MAX_POINTS = DOSING_SCHEDULE_MAX_POINTS
STIR_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_CHANNEL): _CHANNEL_VALIDATOR,
        vol.Required(ATTR_STIR_POINTS): vol.All([dict], vol.Length(min=1, max=STIRRER_MAX_POINTS), [STIR_POINT_SCHEMA]),
        vol.Exclusive(ATTR_WEEKDAYS, "repeat"): vol.All(list, vol.Length(min=1), [vol.In(WEEKDAY_VALUES)]),
        vol.Exclusive(ATTR_FREQUENCY, "repeat"): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional(ATTR_ACTIVE, default=True): vol.Boolean(),
        # Standalone stirrer programming in the vendor app always uses true.
        vol.Optional(ATTR_FIRST_SETTING, default=True): vol.Boolean(),
    }
)


def _validate_channel(data: StirrerChihirosData, channel: int) -> None:
    """Reject channels the configured stirrer does not expose."""
    configured = len(data.stirrer_states)
    if channel >= configured:
        raise HomeAssistantError(f"{data.device.name} has {configured} stir channels configured")


def validate_stir_points(points: list[dict[str, Any]]) -> list[DosingWorkPoint]:
    """Validate stir points using the app's dose-derived overlap rule."""
    parsed: list[DosingWorkPoint] = []
    for point in points:
        try:
            start = parse_start_minutes(point["start"])
        except vol.Invalid as ex:
            raise HomeAssistantError(str(ex)) from ex
        minutes = int(point["minutes"])
        parsed.append(
            DosingWorkPoint(
                start // 60,
                start % 60,
                volume_ml=stirrer_dosage_for_minutes(minutes),
            )
        )
    parsed.sort(key=lambda point: (point.start_hour, point.start_minute))
    try:
        validate_stirrer_work_points(parsed)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    return parsed


def _require_standalone_stirrer(hass: HomeAssistant, data: StirrerChihirosData) -> None:
    """Reject timer writes while a pump owns the schedule."""
    address = data.device.address.upper()
    for entry in hass.config_entries.async_entries(DOMAIN):
        if str(entry.data.get(CONF_ADDRESS, "")).upper() != address:
            continue
        if entry.data.get(CONF_MASTER_ADDRESS):
            raise HomeAssistantError(f"{data.device.name} is linked to a master pump; unlink it before programming")
        return
    raise HomeAssistantError(f"Config entry for {data.device.name} not found")


async def _async_set_stir_schedule(hass: HomeAssistant, call: ServiceCall) -> None:
    """Program one stirrer channel in timer mode."""
    data = resolve_service_device(hass, call.data)
    if not isinstance(data, StirrerChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a magnetic stirrer")
    if not call.data[ATTR_FIRST_SETTING]:
        raise HomeAssistantError("Standalone stirrer schedules require first_setting: true")
    channel = int(call.data[ATTR_CHANNEL]) - 1
    _validate_channel(data, channel)
    points = validate_stir_points(call.data[ATTR_STIR_POINTS])
    frequency = frequency_from_service_data(call.data)
    active = bool(call.data[ATTR_ACTIVE])
    async with data.dosing_programming.channel_lock(-1):
        _require_standalone_stirrer(hass, data)
        async with data.dosing_programming.channel_lock(channel):
            try:
                await stirrer_client(data.device).set_stir_schedule(channel, points, frequency=frequency, active=active)
            except ValueError as ex:
                raise HomeAssistantError(str(ex)) from ex
            try:
                await data.dosing_programming.async_record(
                    channel,
                    {
                        "active": active,
                        "compensate": False,
                        "dose_per_day_ml": 0.0,
                        "frequency": frequency,
                        "mode": "timer",
                        "points": serialize_points(points),
                        "first_setting": True,
                    },
                )
            except WriteError as ex:
                raise HomeAssistantError(f"Stirrer was programmed, but recording the schedule failed: {ex}") from ex
            finally:
                data.coordinator.async_update_listeners()


def async_register_stirrer_service(hass: HomeAssistant) -> None:
    """Register the stirrer services for configured stirrers."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_STIR_SCHEDULE):
        return
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_STIR_SCHEDULE,
        functools.partial(_async_set_stir_schedule, hass),
        schema=STIR_SCHEDULE_SCHEMA,
    )


def async_remove_stirrer_service(hass: HomeAssistant) -> None:
    """Remove the stirrer services if registered."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_STIR_SCHEDULE):
        hass.services.async_remove(DOMAIN, SERVICE_SET_STIR_SCHEDULE)
