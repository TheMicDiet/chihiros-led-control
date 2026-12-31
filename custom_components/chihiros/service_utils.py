"""Shared helpers for Home Assistant services."""

from __future__ import annotations

import datetime
import math
from collections.abc import Sequence
from typing import Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .entity import chihiros_unique_id
from .lib.chihiros_led_control.weekday_encoding import (
    WeekdaySelect,
    encode_selected_weekdays,
)
from .models import ChihirosData, LedChihirosData

ATTR_ADDRESS = "address"
ATTR_ENTRY_ID = "entry_id"
ATTR_DEVICE_ID = "device_id"
ATTR_WEEKDAYS = "weekdays"
ATTR_FREQUENCY = "frequency"

WEEKDAY_VALUES = [weekday.value for weekday in WeekdaySelect]


def _single_device_id(value: Any) -> str:
    """Accept a single device ID string or a 1-element list from HA's target selector."""
    if isinstance(value, list):
        if len(value) != 1:
            raise vol.Invalid("Select a single Chihiros device")
        value = value[0]
    if not isinstance(value, str) or not value:
        raise vol.Invalid("Expected a non-empty device_id")
    return value


DEVICE_SELECTOR_SCHEMA = {
    vol.Exclusive(ATTR_DEVICE_ID, "device"): _single_device_id,
    vol.Exclusive(ATTR_ENTRY_ID, "device"): vol.All(str, vol.Length(min=1)),
    vol.Exclusive(ATTR_ADDRESS, "device"): vol.All(str, vol.Length(min=1)),
}


def finite_float(value: Any) -> float:
    """Convert a finite number, rejecting booleans and invalid input."""
    if isinstance(value, bool):
        raise vol.Invalid("Expected a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as ex:
        raise vol.Invalid("Expected a finite number") from ex
    if not math.isfinite(result):
        raise vol.Invalid("Expected a finite number")
    return result


def pump_channel(value: Any) -> int:
    """Convert a whole one-based channel number without truncation."""
    number = finite_float(value)
    if not number.is_integer():
        raise vol.Invalid("Channel must be a whole number")
    return int(number)


def config_entry_for_address(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    """Find a Chihiros config entry by its Bluetooth address."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if str(entry.data.get(CONF_ADDRESS, "")).upper() == address.upper():
            return entry
    return None


def device_config_entry_ids(device: dr.DeviceEntry) -> tuple[str, ...]:
    """Return a device's config entry IDs across HA 2025.11–2026.12+ without deprecation warnings."""
    if hasattr(device, "config_entry_id"):
        return (device.config_entry_id,) if device.config_entry_id is not None else ()
    return tuple(device.config_entries)  # type: ignore[attr-defined]


def _resolve_by_device_id(hass: HomeAssistant, entries: dict[str, ChihirosData], device_id: str) -> ChihirosData:
    """Find one configured Chihiros device by Home Assistant device ID."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise HomeAssistantError(f"Chihiros device not found: {device_id}")
    for entry_id in device_config_entry_ids(device):
        if entry_id in entries:
            return entries[entry_id]
    raise HomeAssistantError(f"Chihiros config entry not found for device {device.name}")


def resolve_service_device(hass: HomeAssistant, data: dict[str, Any]) -> ChihirosData:
    """Resolve a service call to one configured Chihiros device."""
    entries: dict[str, ChihirosData] = hass.data.get(DOMAIN, {})

    if device_id := data.get(ATTR_DEVICE_ID):
        return _resolve_by_device_id(hass, entries, device_id)
    if entry_id := data.get(ATTR_ENTRY_ID):
        if entry_id in entries:
            return entries[entry_id]
        raise HomeAssistantError(f"Chihiros config entry not found: {entry_id}")
    if address := data.get(ATTR_ADDRESS):
        normalized = address.upper()
        for chihiros_data in entries.values():
            if chihiros_data.device.address.upper() == normalized:
                return chihiros_data
        raise HomeAssistantError(f"Chihiros device address not found: {address}")
    if len(entries) == 1:
        return next(iter(entries.values()))
    if not entries:
        raise HomeAssistantError("No Chihiros devices are configured")
    raise HomeAssistantError("Multiple Chihiros devices are configured; provide a device, entry_id, or address")


async def async_require_entities_control(call: ServiceCall, entity_ids: Sequence[str | None]) -> None:
    """Require POLICY_CONTROL on every affected entity for non-admin user contexts."""
    if (user_id := call.context.user_id) is None:
        return
    user = await call.hass.auth.async_get_user(user_id)
    if user is None:
        raise UnknownUser(context=call.context, permission=POLICY_CONTROL, user_id=user_id)
    if user.is_admin:
        return
    if not entity_ids or any(not eid or not user.permissions.check_entity(eid, POLICY_CONTROL) for eid in entity_ids):
        raise Unauthorized(context=call.context, permission=POLICY_CONTROL, user_id=user_id)


async def async_require_device_control(
    call: ServiceCall, data: ChihirosData, entities: Sequence[tuple[str, str]]
) -> None:
    """Require POLICY_CONTROL on the named ``(platform, unique_id_suffix)`` entities of ``data``."""
    if call.context.user_id is None:
        return
    registry = er.async_get(call.hass)
    entity_ids = [
        registry.async_get_entity_id(platform, DOMAIN, chihiros_unique_id(data.coordinator.address, suffix))
        for platform, suffix in entities
    ]
    await async_require_entities_control(call, entity_ids)


async def async_require_light_control(call: ServiceCall, data: LedChihirosData) -> None:
    """Require control of the unified light or every channel affected by a lamp-wide write."""
    if call.context.user_id is None:
        return
    if data.rgb_light is not None:
        await async_require_entities_control(call, [data.rgb_light.entity_id])
        return
    await async_require_device_control(call, data, [("light", color) for color in data.device.colors])


def _parse_start_time_parts(value: str) -> tuple[int, int, int]:
    """Parse string time components and reject malformed precision."""
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        raise vol.Invalid(f"Invalid start time {value!r}, expected HH:MM")
    try:
        hour, minute, second = (int(part) for part in (*parts, "0")[:3])
    except ValueError as ex:
        raise vol.Invalid(f"Invalid start time {value!r}, expected HH:MM") from ex
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and second == 0):
        raise vol.Invalid(f"Invalid start time {value!r}, expected HH:MM")
    return hour, minute, second


def parse_start_minutes(value: str | datetime.time) -> int:
    """Parse a minute-precision ``HH:MM`` or ``HH:MM:00`` time."""
    if isinstance(value, datetime.time):
        if value.second or value.microsecond:
            raise vol.Invalid(f"Invalid start time {value!r}, expected HH:MM")
        return value.hour * 60 + value.minute
    hour, minute, _ = _parse_start_time_parts(str(value))
    return hour * 60 + minute


def frequency_from_service_data(data: dict[str, Any], *, default: int = 127) -> int:
    """Resolve the weekday repetition from service data as a bitmask.

    Accepts the user-friendly ``weekdays`` selector (a list of weekday
    names, ``everyday`` included) and falls back to the raw ``frequency``
    bitmask for advanced callers. Neither given means every day.
    """
    weekdays = data.get(ATTR_WEEKDAYS)
    if weekdays is not None:
        if not weekdays:
            raise vol.Invalid("At least one weekday is required")
        return encode_selected_weekdays([WeekdaySelect(day) for day in weekdays])
    frequency = data.get(ATTR_FREQUENCY)
    if frequency is None:
        return default
    return int(frequency)
