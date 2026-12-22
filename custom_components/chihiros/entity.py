"""Shared Home Assistant entity helpers for Chihiros."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from .const import MANUFACTURER
from .coordinator import ChihirosDataUpdateCoordinator
from .runtime import BaseChihirosClient

if TYPE_CHECKING:
    from .models import ChihirosData


class ChihirosCoordinatorEntity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Base for entities that follow Chihiros Bluetooth availability."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, data: ChihirosData, suffix: str) -> None:
        """Register the entity's coordinator and device identity."""
        super().__init__(data.coordinator)
        address = data.coordinator.address
        self._attr_device_info = chihiros_device_info(data.device, address)
        self._attr_unique_id = chihiros_unique_id(address, suffix)

    @property
    def available(self) -> bool:
        """Keep simulated devices available without BLE advertisements."""
        return self.coordinator.always_available or super().available


def chihiros_device_info(device: BaseChihirosClient, address: str) -> DeviceInfo:
    """Return Home Assistant device metadata for a Chihiros device."""
    return DeviceInfo(
        connections={(dr.CONNECTION_BLUETOOTH, address)},
        manufacturer=MANUFACTURER,
        model=device.model_name,
        name=device.name,
    )


def chihiros_unique_id(address: str, suffix: str) -> str:
    """Return a consistent Chihiros unique id."""
    return f"{address}_{suffix}"
