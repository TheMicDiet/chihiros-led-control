"""The Chihiros card, served with the integration.

Home Assistant loads the bundled card when the frontend is enabled. The card
uses ``chihiros/device_entities`` to discover which entity plays each part,
then uses those entities' own states and services.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol
from aiohttp import hdrs, web
from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import CONF_CO2_DELAY_MINUTES, CONF_CO2_MASTER_ADDRESS, CONF_MASTER_ADDRESS, DOMAIN
from .coordinator import ATTR_FIRMWARE_VERSION
from .dosing import is_legacy_dosing_pump
from .models import (
    Co2ChihirosData,
    DosingChihirosData,
    FanChihirosData,
    HeaterChihirosData,
    LedChihirosData,
    StirrerChihirosData,
)
from .pump_weekdays import PUMP_DAY_OPTIONS
from .vendor.chihiros_led_control.models import supports_weekdays

CARD_URL = f"/{DOMAIN}_static"
CARD_FILE = "chihiros-card.js"
CARD_DIR = Path(__file__).parent / "www"
WS_DEVICE_ENTITIES = f"{DOMAIN}/device_entities"


def _pump_day_options_by_mask() -> tuple[str | None, ...]:
    """Index the existing select options by a Monday-first weekday mask."""
    weekdays = PUMP_DAY_OPTIONS["weekdays"].days + PUMP_DAY_OPTIONS["weekend"].days
    bits = {day: 1 << index for index, day in enumerate(weekdays)}
    options: list[str | None] = [None] * (1 << len(bits))
    for name, option in PUMP_DAY_OPTIONS.items():
        mask = len(options) - 1 if name == "everyday" else sum(bits[day] for day in option.days)
        options[mask] = name
    return tuple(options)


_PUMP_DAY_OPTIONS_BY_MASK = _pump_day_options_by_mask()

# Part of a channel → (platform, unique ID suffix after ``dosing_pump_N_``).
_CHANNEL_PARTS: dict[str, tuple[str, str]] = {
    "liquid": ("text", "liquid"),
    "schedule": ("switch", "schedule"),
    "schedule_save": ("button", "schedule_save"),
    "schedule_type": ("select", "schedule_type"),
    "days": ("select", "schedule_days"),
    "daily_dose": ("number", "daily_dose"),
    "dose_time": ("time", "dose_time"),
    "hourly_minute": ("number", "hourly_minute"),
    "container_size": ("number", "container_size"),
    "container_remaining": ("number", "container_remaining"),
    "container_refilled": ("button", "container_refilled"),
    "days_left": ("sensor", "container_days_left"),
    "dose": ("button", "dose"),
    "dose_volume": ("number", "dose_volume"),
    "dosed_today": ("sensor", "dosing_daily_ul"),
    **{f"timer_{n}_time": ("time", f"timer_{n}_time") for n in range(1, 5)},
    **{f"timer_{n}_ml": ("number", f"timer_{n}_ml") for n in range(1, 5)},
    **{f"window_{n}_{part}": ("time", f"window_{n}_{part}") for n in (1, 2) for part in ("start", "end")},
    **{f"window_{n}_count": ("number", f"window_{n}_count") for n in (1, 2)},
}


class ChihirosCardAsset(HomeAssistantView):
    """Serve the public JavaScript module at a stable, revalidated URL."""

    url = f"{CARD_URL}/{CARD_FILE}"
    name = f"{DOMAIN}:card"
    requires_auth = False

    @staticmethod
    async def get(request: web.Request) -> web.FileResponse:
        """Allow browsers to reuse the bundle after validating its Last-Modified timestamp."""
        return web.FileResponse(CARD_DIR / CARD_FILE, headers={hdrs.CACHE_CONTROL: "no-cache"})


@callback
def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and register its module without editing dashboard resources."""
    websocket_api.async_register_command(hass, ws_device_entities)
    if hass.http is not None:
        hass.http.register_view(ChihirosCardAsset())
        if frontend.DOMAIN in hass.config.components:
            frontend.add_extra_js_url(hass, ChihirosCardAsset.url)


def _device_data(hass: HomeAssistant, device_id: str) -> tuple[str, dr.DeviceEntry, Any] | None:
    registry = dr.async_get(hass)
    for entry_id, data in hass.data.get(DOMAIN, {}).items():
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            if device.id == device_id:
                return entry_id, device, data
    return None


_KIND_BY_DATA: tuple[tuple[type[Any], str], ...] = (
    (DosingChihirosData, "pump"),
    (HeaterChihirosData, "heater"),
    (Co2ChihirosData, "co2"),
    (StirrerChihirosData, "stirrer"),
    (FanChihirosData, "fan"),
    (LedChihirosData, "light"),
)


def _kind(data: Any) -> str:
    return next((kind for cls, kind in _KIND_BY_DATA if isinstance(data, cls)), "other")


def _light_options(data: LedChihirosData) -> dict[str, Any]:
    """Describe the scalar scene target and the limits of this lamp profile."""
    channels = data.device.colors
    primary = "white" if "white" in channels else min(channels, key=channels.__getitem__)
    minimum = data.device.model.spec.scene_min_firmware
    firmware = data.coordinator.data.get(ATTR_FIRMWARE_VERSION)
    return {
        "scene_channel": primary,
        "scene_channels": sorted(channels, key=channels.__getitem__),
        "supports_weekdays": data.device.model.supports_weekdays and supports_weekdays(data.device.name),
        "scene_supported": minimum is not None and (firmware is None or firmware >= minimum),
        "min_fan_speed": data.device.model.min_fan_speed,
    }


def _master_pump(hass: HomeAssistant, entry_id: str) -> str | None:
    """Identify the linked pump even if its own integration entry is currently offline."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry and entry.domain == DOMAIN:
        return entry.data.get(CONF_MASTER_ADDRESS)
    return None


def _co2_options(hass: HomeAssistant, entry_id: str, data: Co2ChihirosData) -> dict[str, Any]:
    """Describe CO2 override and master-light linking capabilities for the card."""
    supports_linked = bool(getattr(data.device, "supports_linked_co2", False))
    options: dict[str, Any] = {
        "supports_override": bool(getattr(data.device, "supports_temporary_override", False)),
        "supports_linked_co2": supports_linked,
    }
    if not supports_linked:
        return options
    entry = hass.config_entries.async_get_entry(entry_id)
    master_addr = entry.data.get(CONF_CO2_MASTER_ADDRESS) if entry else None
    delay = int(entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0) if entry else 0
    lights = [
        {"address": light.device.address, "name": light.title or light.device.name}
        for light in hass.data.get(DOMAIN, {}).values()
        if isinstance(light, LedChihirosData)
    ]
    lights.sort(key=lambda item: item["name"].lower())
    target = str(master_addr or "").upper()
    master_name = next((item["name"] for item in lights if item["address"].upper() == target), None)
    options.update(
        linked_master=master_addr,
        linked_master_name=master_name,
        linked_delay_minutes=delay,
        synced_scenes=data.co2_schedule.synced_scenes,
        available_lights=lights,
    )
    return options


def _device_options(hass: HomeAssistant, entry_id: str, data: Any, device: dr.DeviceEntry) -> dict[str, Any]:
    """Return family-specific metadata included in the card layout response."""
    kind = _kind(data)
    if kind == "light":
        return _light_options(data)
    if kind == "co2":
        return _co2_options(hass, entry_id, data)
    return {}


def device_entities(hass: HomeAssistant, device_id: str) -> dict[str, Any] | None:
    """Return a Chihiros device's kind, name and entities; ``None`` for no Chihiros device.

    ``parts`` maps each entity's unique ID, without the device address, to its entity ID.
    A dosing pump and a magnetic stirrer also get ``channels``: per channel, the entity ID of each named part.
    """
    found = _device_data(hass, device_id)
    if found is None:
        return None
    entry_id, device, data = found
    prefix = f"{data.coordinator.address}_"
    entries = er.async_entries_for_device(er.async_get(hass), device.id, include_disabled_entities=True)
    parts = {
        entry.unique_id.removeprefix(prefix): entry.entity_id
        for entry in entries
        if entry.platform == DOMAIN and entry.unique_id.startswith(prefix)
    }
    lights = sorted(
        entry.entity_id
        for entry in entries
        if entry.platform == DOMAIN and entry.domain == "light" and entry.disabled_by is None
    )
    result = {"kind": _kind(data), "name": device.name_by_user or device.name, "parts": parts, "lights": lights}
    result.update(_device_options(hass, entry_id, data, device))
    if result["kind"] == "pump":
        result["legacy_pump"] = is_legacy_dosing_pump(data.device)
        result["day_options"] = _PUMP_DAY_OPTIONS_BY_MASK
        result["channels"] = [
            {
                "channel": pump_number,
                "entities": {
                    part: parts.get(f"dosing_pump_{pump_number}_{suffix}")
                    for part, (_platform, suffix) in _CHANNEL_PARTS.items()
                },
            }
            for pump_number in range(1, data.containers.pump_count + 1)
        ]
    if result["kind"] == "stirrer":
        master = _master_pump(hass, entry_id)
        result["linked"] = bool(master)
        result["master"] = master
        result["channels"] = [
            {
                "channel": number,
                "entities": {
                    "switch": parts.get(f"stir_channel_{number}"),
                    "speed": parts.get(f"stir_channel_{number}_speed"),
                    "pre_run": parts.get(f"stir_channel_{number}_pre_run"),
                },
            }
            for number in range(1, len(data.stirrer_states) + 1)
        ]
    return result


@websocket_api.websocket_command({vol.Required("type"): WS_DEVICE_ENTITIES, vol.Required("device_id"): str})
@callback
def ws_device_entities(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Answer what the card shows for a device."""
    result = device_entities(hass, msg["device_id"])
    if result is None:
        connection.send_error(msg["id"], "not_found", "No Chihiros device with this ID")
        return
    connection.send_result(msg["id"], result)
