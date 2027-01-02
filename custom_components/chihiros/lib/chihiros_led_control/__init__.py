"""Chihiros LED control library."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from .exceptions import UnsupportedDeviceError
from .models import DeviceKind, DeviceModel, LedControllerMode, LedFeature, LedLevelScale, LedProtocol
from .registry import detect_model

if TYPE_CHECKING:
    from .devices import (
        ChihirosCo2Controller,
        ChihirosDevice,
        ChihirosDosingPump,
        ChihirosFan,
        ChihirosHeater,
        ChihirosMagStirrer,
    )
    from .factory import (
        create_device,
        get_device_from_address,
        needs_device_type,
        resolve_model,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "ChihirosCo2Controller": (".devices.co2", "ChihirosCo2Controller"),
    "ChihirosDevice": (".devices.led", "ChihirosDevice"),
    "ChihirosDosingPump": (".devices.dosing", "ChihirosDosingPump"),
    "ChihirosFan": (".devices.fan", "ChihirosFan"),
    "ChihirosHeater": (".devices.heater", "ChihirosHeater"),
    "ChihirosMagStirrer": (".devices.stirrer", "ChihirosMagStirrer"),
    "create_device": (".factory", "create_device"),
    "get_device_from_address": (".factory", "get_device_from_address"),
    "needs_device_type": (".factory", "needs_device_type"),
    "resolve_model": (".factory", "resolve_model"),
}


def __getattr__(name: str) -> Any:
    """Lazily load BLE device drivers and factory helpers on first attribute access."""
    if (target := _LAZY_EXPORTS.get(name)) is not None:
        module_name, attr_name = target
        value = getattr(import_module(module_name, __name__), attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ChihirosCo2Controller",
    "ChihirosDevice",
    "ChihirosDosingPump",
    "ChihirosFan",
    "ChihirosHeater",
    "ChihirosMagStirrer",
    "DeviceKind",
    "DeviceModel",
    "LedControllerMode",
    "LedFeature",
    "LedLevelScale",
    "LedProtocol",
    "UnsupportedDeviceError",
    "create_device",
    "detect_model",
    "get_device_from_address",
    "needs_device_type",
    "resolve_model",
]
