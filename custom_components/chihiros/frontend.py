"""The Chihiros card, served with the integration.

The card (``www/chihiros-card.js``) is registered on every dashboard when
the integration loads, so it needs no separate install. It asks the
``chihiros/device_entities`` websocket command what kind of device it shows and
which entity plays which part, and uses the entities' own states and services.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .models import Co2ChihirosData, DosingChihirosData, HeaterChihirosData, StirrerChihirosData

CARD_URL = f"/{DOMAIN}_static"
CARD_FILE = "chihiros-card.js"
CARD_DIR = Path(__file__).parent / "www"
WS_DEVICE_ENTITIES = f"{DOMAIN}/device_entities"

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


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and load it on every dashboard; the file's hash keeps browsers from using an old copy."""
    websocket_api.async_register_command(hass, ws_device_entities)
    if hass.http is None:
        return
    content = await hass.async_add_executor_job((CARD_DIR / CARD_FILE).read_bytes)
    version = hashlib.sha256(content).hexdigest()[:8]
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(CARD_DIR), False)])
    if "frontend" in hass.config.components:  # loaded first, as an after-dependency, when it runs at all
        add_extra_js_url(hass, f"{CARD_URL}/{CARD_FILE}?v={version}")


def _device_data(hass: HomeAssistant, device_id: str) -> tuple[dr.DeviceEntry, Any] | None:
    registry = dr.async_get(hass)
    for entry_id, data in hass.data.get(DOMAIN, {}).items():
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            if device.id == device_id:
                return device, data
    return None


def _kind(data: Any, lights: list[str]) -> str:
    if isinstance(data, DosingChihirosData):
        return "pump"
    if isinstance(data, HeaterChihirosData):
        return "heater"
    if isinstance(data, Co2ChihirosData):
        return "co2"
    if isinstance(data, StirrerChihirosData):
        return "stirrer"
    return "light" if lights else "other"


def device_entities(hass: HomeAssistant, device_id: str) -> dict[str, Any] | None:
    """Return a Chihiros device's kind, name and entities; ``None`` for no Chihiros device.

    ``parts`` maps each entity's unique ID, without the device address, to its entity ID.
    A dosing pump and a magnetic stirrer also get ``channels``: per channel, the entity ID of each named part.
    """
    found = _device_data(hass, device_id)
    if found is None:
        return None
    device, data = found
    prefix = f"{data.coordinator.address}_"
    entries = er.async_entries_for_device(er.async_get(hass), device.id, include_disabled_entities=True)
    parts = {
        entry.unique_id.removeprefix(prefix): entry.entity_id
        for entry in entries
        if entry.platform == DOMAIN and entry.unique_id.startswith(prefix)
    }
    lights = sorted(entry.entity_id for entry in entries if entry.domain == "light" and entry.disabled_by is None)
    result = {"kind": _kind(data, lights), "name": device.name_by_user or device.name, "parts": parts, "lights": lights}
    if result["kind"] == "pump":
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
