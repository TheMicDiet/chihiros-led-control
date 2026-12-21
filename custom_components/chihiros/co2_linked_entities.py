"""Native Home Assistant config entities for New/Smart CO2 (DYNCO2 / DYNSCO2)."""

from __future__ import annotations

from typing import Any

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from .co2_linking import (
    async_cancel_synced_scenes,
    async_sync_co2_from_light,
    co2_linked_card_state,
    find_light_data_by_address,
)
from .const import CONF_CO2_DELAY_MINUTES, CONF_CO2_MASTER_ADDRESS
from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .models import ChihirosData, Co2ChihirosData
from .vendor.chihiros_led_control.exceptions import CharacteristicMissingError

_UNLINKED_LABEL = "None"
_CO2_LINKED_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError, ValueError, HomeAssistantError)


class _Co2LinkedConfigEntity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Shared metadata and entry access for DYNCO2 / DYNSCO2 config entities."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: Co2ChihirosData, entry: ConfigEntry, suffix: str) -> None:
        super().__init__(data.coordinator)
        self._data = data
        self._entry = entry
        self._attr_translation_key = suffix
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, suffix)
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)

    @property
    def available(self) -> bool:
        """Return whether the device is reachable (or faked)."""
        return self.coordinator.always_available or super().available

    def _current_entry(self) -> ConfigEntry:
        return self.hass.config_entries.async_get_entry(self._entry.entry_id) or self._entry


class ChihirosCo2MasterSelect(_Co2LinkedConfigEntity, SelectEntity):
    """Select the linked master Chihiros light (or None to unlink)."""

    _attr_icon = "mdi:link-variant"

    def __init__(self, data: Co2ChihirosData, entry: ConfigEntry) -> None:
        """Initialize the master-light selector."""
        super().__init__(data, entry, "co2_master_light")

    def _master_address(self) -> str:
        return str(self._current_entry().data.get(CONF_CO2_MASTER_ADDRESS) or "")

    def _light_choices(self) -> list[tuple[str, str]]:
        state = co2_linked_card_state(self.hass, self._current_entry(), self._data)
        return [(item["address"], item["name"]) for item in state["available_lights"]]

    @property
    def options(self) -> list[str]:
        """List available Chihiros lights plus None (and an unloaded master address)."""
        choices = self._light_choices()
        result = [_UNLINKED_LABEL, *(name for _addr, name in choices)]
        master_addr = self._master_address()
        if master_addr and all(addr.upper() != master_addr.upper() for addr, _name in choices):
            result.append(master_addr)
        return result

    @property
    def current_option(self) -> str:
        """Return the name of the linked master light, its address if unloaded, or None."""
        master_addr = self._master_address()
        if not master_addr:
            return _UNLINKED_LABEL
        for addr, name in self._light_choices():
            if addr.upper() == master_addr.upper():
                return name
        return master_addr

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose live linked-CO2 metadata for the dashboard card and automations."""
        return co2_linked_card_state(self.hass, self._current_entry(), self._data)

    def _resolve_selected_address(self, option: str) -> str | None:
        addr = next((a for a, name in self._light_choices() if name == option), None)
        if addr is not None:
            return addr
        master_addr = self._master_address()
        if master_addr and option.upper() == master_addr.upper():
            return None
        raise HomeAssistantError(f"Light {option!r} is not available")

    async def _async_unlink(self, entry: ConfigEntry) -> None:
        new_data = dict(entry.data)
        new_data.pop(CONF_CO2_MASTER_ADDRESS, None)
        new_data[CONF_CO2_DELAY_MINUTES] = 0
        self.hass.config_entries.async_update_entry(entry, data=new_data)
        try:
            await async_cancel_synced_scenes(self._data)
        except _CO2_LINKED_ERRORS as ex:
            raise HomeAssistantError(f"Unlinked master, but failed to cancel old CO2 scenes: {ex}") from ex
        finally:
            self.coordinator.async_update_listeners()

    async def async_select_option(self, option: str) -> None:
        """Persist the master light choice and sync or cancel scenes."""
        entry = self._current_entry()
        if option == _UNLINKED_LABEL:
            await self._async_unlink(entry)
            return
        if (addr := self._resolve_selected_address(option)) is None:
            return
        new_data = {**entry.data, CONF_CO2_MASTER_ADDRESS: addr}
        self.hass.config_entries.async_update_entry(entry, data=new_data)
        try:
            if (light := find_light_data_by_address(self.hass, addr)) is not None:
                await async_sync_co2_from_light(self._current_entry(), self._data, light, force=True)
        except _CO2_LINKED_ERRORS as ex:
            raise HomeAssistantError(f"Linked master, but syncing CO2 scenes failed: {ex}") from ex
        finally:
            self.coordinator.async_update_listeners()


class ChihirosCo2DelayNumber(_Co2LinkedConfigEntity, NumberEntity):
    """Delay offset (minutes) added to both start and end of linked scenes."""

    _attr_icon = "mdi:timer-outline"
    _attr_native_min_value = -720
    _attr_native_max_value = 720
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX

    def __init__(self, data: Co2ChihirosData, entry: ConfigEntry) -> None:
        """Initialize the delay offset number."""
        super().__init__(data, entry, "co2_delay_minutes")

    @property
    def native_value(self) -> float:
        """Return the configured offset in minutes."""
        return float(self._current_entry().data.get(CONF_CO2_DELAY_MINUTES, 0) or 0)

    async def async_set_native_value(self, value: float) -> None:
        """Persist the offset and re-sync immediately when linked."""
        entry = self._current_entry()
        delay = int(round(value))
        new_data = {**entry.data, CONF_CO2_DELAY_MINUTES: delay}
        self.hass.config_entries.async_update_entry(entry, data=new_data)
        master_addr = str(new_data.get(CONF_CO2_MASTER_ADDRESS, ""))
        try:
            if master_addr and (light := find_light_data_by_address(self.hass, master_addr)) is not None:
                await async_sync_co2_from_light(self._current_entry(), self._data, light, force=True)
        except _CO2_LINKED_ERRORS as ex:
            raise HomeAssistantError(f"Updated delay, but syncing CO2 scenes failed: {ex}") from ex
        finally:
            self.coordinator.async_update_listeners()


class ChihirosCo2SyncButton(_Co2LinkedConfigEntity, ButtonEntity):
    """Replay the linked master light's saved schedule onto this CO2 controller."""

    _attr_icon = "mdi:sync"

    def __init__(self, data: Co2ChihirosData, entry: ConfigEntry) -> None:
        """Initialize the sync-from-master button."""
        super().__init__(data, entry, "co2_sync_master")

    async def async_press(self) -> None:
        """Sync scenes from the currently linked master light."""
        entry = self._current_entry()
        master_addr = str(entry.data.get(CONF_CO2_MASTER_ADDRESS, ""))
        if not master_addr:
            raise HomeAssistantError(f"{self._data.device.name} is not linked to a master light")
        light = find_light_data_by_address(self.hass, master_addr)
        if light is None:
            raise HomeAssistantError(f"Linked master light {master_addr} is not loaded")
        try:
            await async_sync_co2_from_light(entry, self._data, light, force=True)
        except _CO2_LINKED_ERRORS as ex:
            raise HomeAssistantError(f"Could not sync CO2 scenes from master light: {ex}") from ex


def co2_linked_entities(data: ChihirosData, entry: ConfigEntry, platform: str) -> list[Any]:
    """Create native linked-CO2 config entities for the requested platform."""
    if not isinstance(data, Co2ChihirosData) or not data.device.supports_linked_co2:
        return []
    if platform == "select":
        return [ChihirosCo2MasterSelect(data, entry)]
    if platform == "number":
        return [ChihirosCo2DelayNumber(data, entry)]
    if platform == "button":
        return [ChihirosCo2SyncButton(data, entry)]
    return []
