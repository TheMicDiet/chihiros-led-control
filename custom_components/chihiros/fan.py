"""Fan platform for fan-equipped Chihiros devices such as the WRGB VIVID III."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, cast

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import DOMAIN
from .coordinator import ATTR_FAN_RPM
from .entity import ChihirosCoordinatorEntity
from .lib.chihiros_led_control.models import LedFeature
from .lib.chihiros_led_control.protocol.notifications import FanStatusNotification
from .models import ChihirosData
from .runtime import LedChihirosClient, has_led_feature
from .standalone_fan import standalone_fan_entities

_LOGGER = logging.getLogger(__name__)
ATTR_LAST_MANUAL_PERCENTAGE = "last_manual_percentage"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the fan platform for fan-equipped Chihiros devices."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    standalone = standalone_fan_entities(chihiros_data, "fan")
    if standalone:
        async_add_entities(standalone)
        return
    if not has_led_feature(chihiros_data.device, LedFeature.FAN):
        return
    device = cast(LedChihirosClient, chihiros_data.device)
    async_add_entities([ChihirosFanEntity(chihiros_data, device)])


@dataclass
class _FanExtraStoredData(ExtraStoredData):
    """Persist VIVID III fan state across offline restarts."""

    percentage: int
    last_manual_percentage: int
    preset_mode: str

    def as_dict(self) -> dict[str, Any]:
        """Serialize fan restore state."""
        return {
            "percentage": self.percentage,
            "last_manual_percentage": self.last_manual_percentage,
            "preset_mode": self.preset_mode,
        }


class ChihirosFanEntity(
    ChihirosCoordinatorEntity,
    FanEntity,
    RestoreEntity,
):
    """Representation of a Chihiros device fan with manual speed and a temperature auto preset."""

    _attr_has_entity_name = True
    _attr_translation_key = "fan"
    _attr_should_poll = False
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED | FanEntityFeature.PRESET_MODE | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
    )
    _attr_preset_modes = ["Auto", "Manual"]
    _notification_types = (FanStatusNotification,)

    def __init__(
        self,
        data: ChihirosData,
        chihiros_device: LedChihirosClient,
    ) -> None:
        """Initialize the fan entity."""
        super().__init__(data, "fan")
        self._device = chihiros_device
        self._attr_percentage = 0
        self._last_manual_percentage = 0
        self._attr_preset_mode = "Manual"
        self._command_lock = asyncio.Lock()
        self._command_revision = 0
        self._last_reported_rpm: int | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Skip state writes for fan status frames with unchanged RPM."""
        notification = self.coordinator.active_notification
        if notification is not None:
            if not isinstance(notification, FanStatusNotification):
                return
            rpm = self.coordinator.data.get(ATTR_FAN_RPM)
            if rpm == self._last_reported_rpm:
                return
            self._last_reported_rpm = rpm
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        """Handle entity about to be added to hass event."""
        await super().async_added_to_hass()
        if self._command_revision == 0:
            if (extra := await self.async_get_last_extra_data()) is not None:
                self._restore_extra(extra.as_dict())
            elif last_state := await self.async_get_last_state():
                self._restore_attributes(last_state)

    @property
    def extra_restore_state_data(self) -> _FanExtraStoredData:
        """Persist fan speed and preset even while the lamp is unavailable."""
        return _FanExtraStoredData(
            self._attr_percentage or 0,
            self._last_manual_percentage,
            self._attr_preset_mode or "Manual",
        )

    def _restore_extra(self, data: dict[str, Any]) -> None:
        percentage = data.get("percentage")
        if type(percentage) is int and 0 <= percentage <= 100:
            self._attr_percentage = percentage
        last_manual = data.get("last_manual_percentage")
        if type(last_manual) is int and 0 <= last_manual <= 100:
            self._last_manual_percentage = last_manual
        else:
            self._last_manual_percentage = self._attr_percentage or 0
        preset = data.get("preset_mode")
        if preset in self._attr_preset_modes:
            self._attr_preset_mode = preset

    def _restore_attributes(self, last_state: State) -> None:
        """Restore both visible fan state and the remembered manual speed."""
        self._attr_percentage = last_state.attributes.get("percentage") or 0
        self._last_manual_percentage = last_state.attributes.get(ATTR_LAST_MANUAL_PERCENTAGE) or self._attr_percentage
        preset = last_state.attributes.get("preset_mode")
        if preset in self._attr_preset_modes:
            self._attr_preset_mode = preset

    @property
    def is_on(self) -> bool:
        """Return whether the fan is running or auto control is enabled."""
        return bool(self._attr_preset_mode == "Auto" or (self._attr_percentage and self._attr_percentage > 0))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return measured RPM and the remembered nonzero manual speed."""
        attributes = {ATTR_LAST_MANUAL_PERCENTAGE: self._last_manual_percentage}
        fan_rpm = self.coordinator.data.get(ATTR_FAN_RPM)
        if fan_rpm is not None:
            attributes[ATTR_FAN_RPM] = fan_rpm
        return attributes

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the fan speed percentage and switch to manual mode."""
        _LOGGER.debug("Setting fan speed: %s to %s%%", self.name, percentage)
        applied_percentage = percentage
        minimum = self._device.model.min_fan_speed
        if 0 < applied_percentage < minimum:
            applied_percentage = minimum
        async with self._command_lock:
            await self._set_fan_speed(applied_percentage)
            self._command_revision += 1
            self._attr_percentage = applied_percentage
            if applied_percentage > 0:
                self._last_manual_percentage = applied_percentage
            self._attr_preset_mode = "Manual"
            self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Switch between temperature-controlled auto mode and manual speed."""
        _LOGGER.debug("Setting fan preset: %s to %s", self.name, preset_mode)
        async with self._command_lock:
            if preset_mode == "Auto":
                await self._set_auto_mode()
            else:
                # The percentage attribute is stale while auto mode is active.
                percentage = max(
                    self._device.model.min_fan_speed, self._last_manual_percentage or self._attr_percentage or 100
                )
                await self._set_fan_speed(percentage)
                self._attr_percentage = percentage
                self._last_manual_percentage = percentage
                self._attr_preset_mode = "Manual"
            self._command_revision += 1
            self.async_write_ha_state()

    async def _set_auto_mode(self) -> None:
        """Enable Auto and commit the preset only after a successful write."""
        try:
            async with self.coordinator.async_device_command():
                await self._device.set_fan_auto()
        except Exception as ex:
            raise HomeAssistantError(f"Failed to enable fan auto mode for {self.name}") from ex
        self._attr_preset_mode = "Auto"

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the fan."""
        del kwargs
        if preset_mode is not None and (preset_mode != "Manual" or percentage is None):
            await self.async_set_preset_mode(preset_mode)
            return
        if percentage is None:
            percentage = self._last_manual_percentage or 100
        await self.async_set_percentage(percentage)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the fan, including when temperature-controlled mode is active."""
        del kwargs
        await self.async_set_percentage(0)

    async def _set_fan_speed(self, percentage: int) -> None:
        """Send the fan speed command and raise on BLE failure."""
        try:
            async with self.coordinator.async_device_command():
                await self._device.set_fan_speed(percentage)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set fan speed for {self.name}") from ex
