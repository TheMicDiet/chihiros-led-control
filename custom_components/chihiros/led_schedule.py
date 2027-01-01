"""The lamp Schedule switch runs the stored program without replacing it."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import MODE_AUTO, MODE_MANUAL
from .entity import ChihirosCoordinatorEntity, chihiros_unique_id
from .fake import simulated_led_levels
from .lib.chihiros_led_control.models import LedControllerMode, LedSpec
from .models import LedChihirosData


@callback
def async_remove_obsolete_light_entities(hass: HomeAssistant, entry: ConfigEntry, address: str) -> None:
    """Remove superseded lamp controls and draft editors without touching Auto Mode."""
    registry = er.async_get(hass)
    obsolete = (
        ("switch", "led_schedule"),
        ("switch", "light_schedule"),
        ("select", "led_mode"),
        ("switch", "light_feeding"),
        ("number", "light_feeding_minutes"),
        ("switch", "light_sun_cycle"),
        ("time", "light_on_time"),
        ("time", "light_off_time"),
        ("number", "light_brightness"),
        ("number", "light_ramp_minutes"),
        ("button", "light_schedule_apply"),
        ("select", "light_curve_channel"),
        ("select", "light_curve_point"),
        ("number", "light_curve_minutes"),
        ("number", "light_curve_level"),
        ("button", "light_curve_add"),
        ("button", "light_curve_remove"),
        ("button", "light_curve_restore"),
        ("button", "light_curve_apply"),
    )
    for platform, suffix in obsolete:
        entity_id = registry.async_get_entity_id(platform, DOMAIN, chihiros_unique_id(address, suffix))
        if entity_id is not None and registry.async_get(entity_id).config_entry_id == entry.entry_id:
            registry.async_remove(entity_id)


class ChihirosAutoManualSwitch(ChihirosCoordinatorEntity, SwitchEntity):
    """Select automatic or manual mode; the device does not report its mode."""

    _attr_has_entity_name = True
    _attr_translation_key = "auto_mode"
    _attr_should_poll = False
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, data: LedChihirosData) -> None:
        """Keep the original Auto Mode identity."""
        super().__init__(data, "auto_mode")
        self._device = data.device
        self._data = data

    async def async_added_to_hass(self) -> None:
        """Track schedule/curve state updates published on this switch."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._data.light_schedule._signal, self.async_write_ha_state)
        )

    @property
    def is_on(self) -> bool | None:
        """Report the last successfully commanded mode, if known."""
        mode = self.coordinator.commanded_mode
        return None if mode is None else mode == MODE_AUTO

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose last HA-written schedule/curve state and optional demo levels."""
        store = self._data.light_schedule
        saved_curve = store.saved_curve
        attrs: dict[str, Any] = {
            "saved_kind": store.saved_kind,
            "saved_periods": [] if store.saved_kind == "cleared" else store.managed_periods,
            "saved_curve": saved_curve,
            "saved_point_count": sum(map(len, saved_curve.values())) if saved_curve is not None else None,
        }
        if (levels := simulated_led_levels(self._device)) is not None:
            attrs["simulated_levels"] = levels
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Run the stored schedule without programming scenes."""
        await self._async_command(MODE_AUTO)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Select manual mode without changing the saved schedule."""
        await self._async_command(MODE_MANUAL)

    def _is_redundant_mode(self, mode: str) -> bool:
        return self.coordinator.commanded_mode == mode and not self._data.light_schedule.temporary.active

    async def _async_command(self, mode: str) -> None:
        try:
            async with self.coordinator.async_mode_command(mode):
                redundant = self._is_redundant_mode(mode)
                if mode == MODE_AUTO:
                    spec = self._device.model.spec
                    firmware = self._device.firmware_version
                    supports_scenes = (
                        isinstance(spec, LedSpec)
                        and spec.scene_min_firmware is not None
                        and (firmware is None or firmware >= spec.scene_min_firmware)
                    )
                    controller = (
                        (self._data.light_schedule.auto_controller or self._device.controller_mode)
                        if supports_scenes
                        else LedControllerMode.CUSTOM_CURVE
                    )
                    await self._device.enable_auto_mode(dt_util.now(), controller_mode=controller)
                    self._data.light_schedule.auto_controller = controller
                else:
                    await self._device.set_manual_mode()
                if redundant:
                    return  # A redundant mode selection must not clear acclimatization or manual levels.
                self._data.light_schedule.supersede(self._data)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to switch the schedule of {self._device.name}") from ex
