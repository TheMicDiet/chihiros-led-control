"""The Chihiros card, served with the integration.

Home Assistant loads the bundled card when the frontend is enabled. The card
uses ``chihiros/device_entities`` to discover which entity plays each part,
then uses those entities' own states and services.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any

import voluptuous as vol
from aiohttp import hdrs, web
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .calibration_flow import calibration_issue_id
from .co2_linking import co2_linked_card_state
from .const import CONF_MASTER_ADDRESS, DOMAIN
from .coordinator import ATTR_FIRMWARE_VERSION
from .dosing import is_legacy_dosing_pump
from .entity import chihiros_unique_id
from .led_card_profiles import lamp_card_options
from .lib.chihiros_led_control.models import LedProtocol, supports_weekdays
from .models import (
    Co2ChihirosData,
    DosingChihirosData,
    FanChihirosData,
    HeaterChihirosData,
    LedChihirosData,
    StirrerChihirosData,
)
from .service_utils import device_config_entry_ids

CARD_URL = f"/{DOMAIN}_static"
CARD_FILE = "chihiros-card.js"
CARD_DIR = Path(__file__).parent / "www"
WS_DEVICE_ENTITIES = f"{DOMAIN}/device_entities"

_CARD_MODULE_URL: str | None = None


def _card_version(path: Path) -> str:
    """Return a short content hash for cache-busting the registered module URL."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12] if path.is_file() else ""


def _resolve_card_module_url() -> str:
    """Build and cache the card module URL synchronously (run in executor from async_setup)."""
    global _CARD_MODULE_URL
    if _CARD_MODULE_URL is None:
        version = _card_version(CARD_DIR / CARD_FILE)
        _CARD_MODULE_URL = f"{CARD_URL}/{CARD_FILE}?v={version}" if version else f"{CARD_URL}/{CARD_FILE}"
    return _CARD_MODULE_URL


def __getattr__(name: str) -> Any:
    """Compute ``CARD_MODULE_URL`` lazily if imported before ``async_register_card``."""
    if name == "CARD_MODULE_URL":
        return _resolve_card_module_url()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Part of a channel → (platform, unique ID suffix after ``dosing_pump_N_``).
_CHANNEL_PARTS: dict[str, tuple[str, str]] = {
    "liquid": ("text", "liquid"),
    "schedule": ("switch", "schedule"),
    "container_size": ("number", "container_size"),
    "container_remaining": ("number", "container_remaining"),
    "container_refilled": ("button", "container_refilled"),
    "days_left": ("sensor", "container_days_left"),
    "dose": ("button", "dose"),
    "dose_volume": ("number", "dose_volume"),
    "dosed_today": ("sensor", "dosing_daily_ul"),
    "total_dosed": ("sensor", "dosing_lifetime_ul"),
    "last_calibration": ("sensor", "last_calibration"),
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


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and register its module without blocking the event loop."""
    websocket_api.async_register_command(hass, ws_device_entities)
    if hass.http is not None:
        hass.http.register_view(ChihirosCardAsset())
        if frontend.DOMAIN in hass.config.components:
            url = _CARD_MODULE_URL or await hass.async_add_executor_job(_resolve_card_module_url)
            frontend.add_extra_js_url(hass, url)


def _device_data(hass: HomeAssistant, device_id: str) -> tuple[str, dr.DeviceEntry, Any] | None:
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    data_by_entry = hass.data.get(DOMAIN, {})
    for entry_id in device_config_entry_ids(device):
        if entry_id in data_by_entry:
            return entry_id, device, data_by_entry[entry_id]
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


@lru_cache(maxsize=64)
def _power_profile_tables(
    max_power: int,
    power_constant: float,
    power_loss: float,
    max_led_power: float,
    profile_channels: tuple[tuple[int, Any], ...],
    channel_items: tuple[tuple[str, int], ...],
) -> dict[str, Any]:
    """Precompute immutable power curve tables shared across card WebSocket calls."""
    curves = dict(profile_channels)
    watts = {
        name: tuple(curves[ch].power_at(level) for level in range(curves[ch].max_level + 1))
        for name, ch in channel_items
    }
    tables: dict[str, Any] = {
        "max_power": max_power,
        "power_loss": power_loss,
        "factor": 1.0 + power_constant,
        "raw_budget": max_led_power,
        "watts": watts,
    }
    if not any(curve.linear for curve in curves.values()):
        tables["minimum_watts"] = {name: curves[ch].minimum_watts for name, ch in channel_items}
    return tables


def _light_options(data: LedChihirosData) -> dict[str, Any]:
    """Describe the scalar scene target and the limits of this lamp profile."""
    channels = data.device.model.color_channels
    channel_items = tuple(channels.items())
    primary = "white" if "white" in channels else min(channels, key=channels.__getitem__)
    minimum = data.device.model.spec.scene_min_firmware
    firmware = data.coordinator.data.get(ATTR_FIRMWARE_VERSION)
    profile = data.device.power_profile
    power_profile: dict[str, Any] | None = None
    if profile is not None:
        basis, display = profile.active_limits(fan_present=data.device.fan_present)
        power_profile = {
            **_power_profile_tables(
                profile.max_power,
                profile.power_constant,
                profile.power_loss,
                profile.max_led_power(),
                tuple(profile.channels.items()),
                channel_items,
            ),
            "display_basis": basis,
            "max_show_power": display,
        }
    return {
        "power_profile": power_profile,
        "channel_maxima": (
            {name: data.device.model.spec.max_level(ch) for name, ch in channel_items} if profile is not None else None
        ),
        "scene_channel": primary,
        "scene_channels": sorted(channels, key=channels.__getitem__),
        "curve_channels": dict(channels),
        "curve_time_step": 1 if data.device.model.spec.protocol is LedProtocol.SEA_LED else 30,
        "supports_weekdays": data.device.model.supports_weekdays and supports_weekdays(data.device.name),
        "scene_supported": minimum is not None and (firmware is None or firmware >= minimum),
        "min_fan_speed": data.device.model.min_fan_speed,
        **lamp_card_options(data.device.name, data.device.model, channels),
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
    options.update(co2_linked_card_state(hass, entry, data))
    return options


def _device_options(hass: HomeAssistant, entry_id: str, data: Any) -> dict[str, Any]:
    """Return family-specific metadata included in the card layout response."""
    if isinstance(data, LedChihirosData):
        return _light_options(data)
    if isinstance(data, Co2ChihirosData):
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
    registry = er.async_get(hass)
    entries = er.async_entries_for_device(registry, device.id, include_disabled_entities=True)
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
    result.update(_device_options(hass, entry_id, data))
    if result["kind"] == "pump":
        result["legacy_pump"] = is_legacy_dosing_pump(data.device)
        result["calibration_issue"] = calibration_issue_id(entry_id)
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
        result["master"] = master
        result["linked"] = bool(master)
        result["available_pumps"] = sorted(
            (
                {"address": candidate.device.address, "name": candidate.title}
                for candidate in hass.data.get(DOMAIN, {}).values()
                if isinstance(candidate, DosingChihirosData)
            ),
            key=lambda pump: (pump["name"].casefold(), pump["address"]),
        )
        result["channels"] = [
            {
                "channel": number,
                "entities": {
                    "switch": parts.get(f"stir_channel_{number}"),
                    "speed": parts.get(f"stir_channel_{number}_speed"),
                    "pre_run": parts.get(f"stir_channel_{number}_pre_run"),
                    "name": parts.get(f"stir_channel_{number}_name"),
                    "liquid": (
                        registry.async_get_entity_id(
                            "text", DOMAIN, chihiros_unique_id(master, f"dosing_pump_{number}_liquid")
                        )
                        if master
                        else None
                    ),
                },
            }
            for number in range(1, len(data.stirrer_states) + 1)
        ]
    return result


def _filter_card_response(result: dict[str, Any], user: Any) -> dict[str, Any] | None:
    """Restrict entity IDs and admin-only metadata to what ``user`` is allowed to read."""
    if user is None or user.is_admin:
        return result
    can_read = lambda eid: bool(eid and user.permissions.check_entity(eid, POLICY_READ))  # noqa: E731
    parts = {key: eid for key, eid in result["parts"].items() if can_read(eid)}
    if not parts:
        return None
    filtered: dict[str, Any] = {
        **result,
        "parts": parts,
        "lights": [eid for eid in result["lights"] if can_read(eid)],
    }
    for secret_key in ("calibration_issue", "available_pumps", "available_lights", "master", "linked_master"):
        filtered.pop(secret_key, None)
    if "linked_master_name" in filtered:
        filtered["linked_master_name"] = None
    if result["kind"] == "co2" and "co2_master_light" not in parts:
        filtered.pop("linked", None)
        filtered.pop("synced_scenes", None)
        filtered.pop("synced_delay_minutes", None)
        filtered.pop("linked_delay_minutes", None)
    if "channels" in filtered:
        filtered["channels"] = [
            {
                "channel": ch["channel"],
                "entities": {part: eid if can_read(eid) else None for part, eid in ch["entities"].items()},
            }
            for ch in filtered["channels"]
        ]
    return filtered


@websocket_api.websocket_command({vol.Required("type"): WS_DEVICE_ENTITIES, vol.Required("device_id"): str})
@callback
def ws_device_entities(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Answer what the card shows for a device."""
    result = device_entities(hass, msg["device_id"])
    if result is None:
        connection.send_error(msg["id"], "not_found", "No Chihiros device with this ID")
        return
    filtered = _filter_card_response(result, connection.user)
    if filtered is None:
        connection.send_error(msg["id"], "unauthorized", "You do not have permission to view this device")
        return
    connection.send_result(msg["id"], filtered)
