"""Family-specific Chihiros device drivers."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .base import BaseChihirosDevice
    from .co2 import ChihirosCo2Controller
    from .dosing import ChihirosDosingPump
    from .fan import ChihirosFan
    from .heater import ChihirosHeater
    from .led import ChihirosDevice
    from .stirrer import ChihirosMagStirrer

_LAZY_DRIVERS: dict[str, str] = {
    "BaseChihirosDevice": ".base",
    "ChihirosCo2Controller": ".co2",
    "ChihirosDevice": ".led",
    "ChihirosDosingPump": ".dosing",
    "ChihirosFan": ".fan",
    "ChihirosHeater": ".heater",
    "ChihirosMagStirrer": ".stirrer",
}


def __getattr__(name: str) -> Any:
    """Lazily import a family driver on first attribute access."""
    if (module_name := _LAZY_DRIVERS.get(name)) is not None:
        value = getattr(import_module(module_name, __name__), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BaseChihirosDevice",
    "ChihirosCo2Controller",
    "ChihirosDevice",
    "ChihirosDosingPump",
    "ChihirosFan",
    "ChihirosHeater",
    "ChihirosMagStirrer",
]
