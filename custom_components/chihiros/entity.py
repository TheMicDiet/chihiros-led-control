"""Shared Home Assistant entity helpers for Chihiros."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from .const import MANUFACTURER
from .coordinator import ChihirosDataUpdateCoordinator
from .runtime import BaseChihirosClient

if TYPE_CHECKING:
    from .lib.chihiros_led_control.protocol.notifications import ParsedNotification
    from .models import ChihirosData


class ChihirosCoordinatorEntity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Base for entities that follow Chihiros Bluetooth availability."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _notification_types: tuple[type[ParsedNotification], ...] | None = ()

    def __init__(self, data: ChihirosData, suffix: str) -> None:
        """Register the entity's coordinator and device identity."""
        super().__init__(data.coordinator)
        address = data.coordinator.address
        self._attr_device_info = chihiros_device_info(data.device, address)
        self._attr_unique_id = chihiros_unique_id(address, suffix)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Skip state writes for passive BLE notifications this entity does not consume."""
        notification = self.coordinator.active_notification
        if notification is not None:
            types = self._notification_types
            if types is not None and not isinstance(notification, types):
                return
        super()._handle_coordinator_update()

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
