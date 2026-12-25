"""Runtime device resolution for the Home Assistant integration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util import dt as dt_util

from .dosing import entry_pump_count
from .fake import FAKE_DEVICES_BY_ADDRESS, create_fake_device, fake_devices_enabled, is_fake_address
from .lib.chihiros_led_control import create_device
from .lib.chihiros_led_control.devices import (
    ChihirosCo2Controller,
    ChihirosDevice,
    ChihirosDosingPump,
    ChihirosFan,
    ChihirosHeater,
    ChihirosMagStirrer,
)
from .lib.chihiros_led_control.devices.base import BaseChihirosDevice
from .lib.chihiros_led_control.exceptions import UnsupportedDeviceError
from .lib.chihiros_led_control.models import DeviceKind, LedFeature, LedSpec
from .lib.chihiros_led_control.protocol.notifications import ParsedNotification
from .lib.chihiros_led_control.transport import BleTransport

NotificationCallback = Callable[[ParsedNotification], None]

BaseChihirosClient = BaseChihirosDevice
LedChihirosClient = ChihirosDevice
DosingChihirosClient = ChihirosDosingPump
StirrerChihirosClient = ChihirosMagStirrer
Co2ChihirosClient = ChihirosCo2Controller
FanChihirosClient = ChihirosFan
HeaterChihirosClient = ChihirosHeater

ChihirosClient = (
    LedChihirosClient
    | DosingChihirosClient
    | StirrerChihirosClient
    | HeaterChihirosClient
    | Co2ChihirosClient
    | FanChihirosClient
)


def is_device_kind(device: object, kind: DeviceKind) -> bool:
    """Return whether a runtime device belongs to a family."""
    candidate = getattr(device, "device_kind", None)
    return candidate is kind or candidate == kind or candidate == kind.value


def has_led_feature(device: object, feature: LedFeature) -> bool:
    """Return whether an LED profile advertises an optional feature."""
    model = getattr(device, "model", None)
    spec = getattr(model, "spec", None)
    return isinstance(spec, LedSpec) and feature in spec.features


@dataclass(frozen=True)
class ChihirosRuntime:
    """Resolved runtime device data for a config entry."""

    client: ChihirosClient
    address: str
    always_available: bool = False


def _resolve_fake_runtime(address: str, entry: ConfigEntry) -> ChihirosRuntime:
    info = FAKE_DEVICES_BY_ADDRESS[address]
    client = create_fake_device(address, entry_pump_count(entry, info))
    return ChihirosRuntime(client=client, address=address, always_available=True)


async def resolve_chihiros_runtime(hass: HomeAssistant, entry: ConfigEntry) -> ChihirosRuntime:
    """Resolve a config entry to a real BLE client or development fake."""
    if entry.unique_id is None:
        raise ConfigEntryNotReady(f"Entry doesn't have any unique_id {entry.title}")
    address: str = entry.unique_id
    if fake_devices_enabled() and is_fake_address(address):
        return _resolve_fake_runtime(address, entry)
    return await _resolve_ble_runtime(hass, entry, address)


def _ble_transport(ble_device: Any) -> BleTransport | None:
    """Honor non-realtime simulated Bluetooth proxies without altering real hardware timing."""
    details = getattr(ble_device, "details", None)
    if isinstance(details, Mapping) and details.get("realtime") is False:
        return BleTransport(ble_device, realtime=False)
    return None


async def _resolve_ble_runtime(hass: HomeAssistant, entry: ConfigEntry, address: str) -> ChihirosRuntime:
    """Resolve a config entry to a real BLE client."""
    ble_device = bluetooth.async_ble_device_from_address(hass, address.upper(), True)
    if not ble_device:
        raise ConfigEntryNotReady(f"Could not find Chihiros BLE device with address {address}")
    if not ble_device.name:
        raise ConfigEntryNotReady(f"Found Chihiros BLE device with address {address} but can not find its name")
    try:
        client = create_device(
            ble_device,
            device_type=entry.data.get("device_type"),
            transport=_ble_transport(ble_device),
            clock=dt_util.now,
        )
    except UnsupportedDeviceError as ex:
        raise ConfigEntryNotReady(str(ex)) from ex
    return ChihirosRuntime(client=client, address=ble_device.address)
