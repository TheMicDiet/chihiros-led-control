"""Native Home Assistant config entities for New/Smart CO2 (DYNCO2 / DYNSCO2)."""

from __future__ import annotations

from typing import Any

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers.entity import EntityCategory

from .co2_linking import (
    _async_sync_co2_from_light_locked,
    async_set_co2_master,
    async_sync_co2_from_master,
    co2_linked_card_state,
    find_light_data_by_address,
)
from .const import CONF_CO2_DELAY_MINUTES, CONF_CO2_MASTER_ADDRESS
from .entity import ChihirosCoordinatorEntity
from .lib.chihiros_led_control.exceptions import CharacteristicMissingError
from .models import ChihirosData, Co2ChihirosData

_UNLINKED_LABEL = "None"
_CO2_LINKED_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError, ValueError, HomeAssistantError)


class _Co2LinkedConfigEntity(ChihirosCoordinatorEntity):
    """Shared metadata and entry access for DYNCO2 / DYNSCO2 config entities."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: Co2ChihirosData, entry: ConfigEntry, suffix: str) -> None:
        super().__init__(data, suffix)
        self._data = data
        self._entry = entry
        self._attr_translation_key = suffix

    def _current_entry(self) -> ConfigEntry:
        return self.hass.config_entries.async_get_entry(self._entry.entry_id) or self._entry


class ChihirosCo2MasterSelect(_Co2LinkedConfigEntity, SelectEntity):
    """Select the linked master Chihiros light (or None to unlink)."""

    _attr_icon = "mdi:link-variant"

    def __init__(self, data: Co2ChihirosData, entry: ConfigEntry) -> None:
        """Initialize the master-light selector."""
        super().__init__(data, entry, "co2_master_light")
        self._linked_state: dict[str, Any] | None = None

    def async_write_ha_state(self) -> None:
        """Compute the shared state once for each entity state write."""
        self._linked_state = co2_linked_card_state(self.hass, self._current_entry(), self._data)
        super().async_write_ha_state()

    def _card_state(self) -> dict[str, Any]:
        if self._linked_state is None:
            self._linked_state = co2_linked_card_state(self.hass, self._current_entry(), self._data)
        return self._linked_state

    def _master_address(self) -> str:
        return str(self._current_entry().data.get(CONF_CO2_MASTER_ADDRESS) or "")

    def _light_choices(self) -> list[tuple[str, str]]:
        state = self._card_state()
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
        """Expose non-admin-safe linked-CO2 sync metadata (choices live on the filtered WS payload)."""
        state = self._card_state()
        return {
            "linked_delay_minutes": state["linked_delay_minutes"],
            "synced_scenes": state["synced_scenes"],
            "synced_delay_minutes": state["synced_delay_minutes"],
        }

    def _resolve_selected_address(self, option: str) -> str | None:
        addr = next((a for a, name in self._light_choices() if name == option), None)
        if addr is not None:
            return addr
        master_addr = self._master_address()
        if master_addr and option.upper() == master_addr.upper():
            return None
        raise HomeAssistantError(f"Light {option!r} is not available")

    async def _async_require_admin(self) -> None:
        if self._context is None or (user_id := self._context.user_id) is None:
            return
        user = await self.hass.auth.async_get_user(user_id)
        if user is None:
            raise UnknownUser(context=self._context, user_id=user_id)
        if not user.is_admin:
            raise Unauthorized(context=self._context, user_id=user_id)

    async def async_select_option(self, option: str) -> None:
        """Persist the master light choice and sync or cancel scenes (admin only)."""
        await self._async_require_admin()
        entry = self._current_entry()
        if option == _UNLINKED_LABEL:
            await async_set_co2_master(self.hass, entry, self._data, None, delay=0)
            return
        if (addr := self._resolve_selected_address(option)) is None:
            return
        light = find_light_data_by_address(self.hass, addr)
        if light is None:
            raise HomeAssistantError(f"Light {option!r} is not available")
        await async_set_co2_master(
            self.hass, entry, self._data, light, delay=int(entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0)
        )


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
        """Validate/sync the offset before persisting it under the linking lock."""
        delay = int(round(value))
        async with self._data.co2_schedule.linking_lock:
            entry = self._current_entry()
            master_addr = str(entry.data.get(CONF_CO2_MASTER_ADDRESS, ""))
            try:
                if master_addr and (light := find_light_data_by_address(self.hass, master_addr)) is not None:
                    await _async_sync_co2_from_light_locked(entry, self._data, light, force=True, delay_override=delay)
                self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CO2_DELAY_MINUTES: delay})
            except _CO2_LINKED_ERRORS as ex:
                raise HomeAssistantError(f"Could not update delay and sync CO2 scenes: {ex}") from ex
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
        await async_sync_co2_from_master(self.hass, self._current_entry(), self._data)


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
