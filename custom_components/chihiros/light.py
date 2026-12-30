"""LED BLE integration light platform."""

from __future__ import annotations

import logging
import math
from typing import Any, cast

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ATTR_RGBW_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .coordinator import MODE_MANUAL
from .entity import ChihirosCoordinatorEntity
from .lib.chihiros_led_control.models import LedSpec
from .models import ChihirosData, LedChihirosData
from .runtime import LedChihirosClient
from .service_utils import DEVICE_SELECTOR_SCHEMA, resolve_service_device

_LOGGER = logging.getLogger(__name__)
_SET_LEVELS = "set_led_levels"


def _single_entity_id(value: Any) -> str:
    """Accept a single entity ID string or a 1-element list from HA's target selector."""
    if isinstance(value, list):
        if len(value) != 1:
            raise vol.Invalid("Select a single Chihiros light entity")
        value = value[0]
    if not isinstance(value, str) or not value:
        raise vol.Invalid("Expected a non-empty entity_id")
    return value


def _level_int(value: Any) -> int:
    """Validate a raw channel level, rejecting booleans and non-integers."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 250:
        raise vol.Invalid("Expected an integer level between 0 and 250")
    return value


def _require_level_target(data: dict[str, Any]) -> dict[str, Any]:
    """Require an explicit target rather than selecting the only configured device."""
    if not any(key in data for key in ("entity_id", "device_id", "entry_id", "address")):
        raise vol.Invalid("Select a Chihiros light entity, device, entry, or address")
    return data


SET_LEVELS_SCHEMA = vol.All(
    vol.Schema(
        {
            **DEVICE_SELECTOR_SCHEMA,
            vol.Exclusive("entity_id", "device"): _single_entity_id,
            vol.Required("levels"): vol.All(list, [_level_int]),
        }
    ),
    _require_level_target,
)


def async_register_level_service(hass: HomeAssistant) -> None:
    """Expose model-unit control for power-limited RGB and RGBW lights."""
    if not hass.services.has_service(DOMAIN, _SET_LEVELS):
        hass.services.async_register(DOMAIN, _SET_LEVELS, _async_set_levels_service, schema=SET_LEVELS_SCHEMA)


def async_remove_level_service(hass: HomeAssistant) -> None:
    """Remove model-unit control when the last light unloads."""
    if hass.services.has_service(DOMAIN, _SET_LEVELS):
        hass.services.async_remove(DOMAIN, _SET_LEVELS)


def _resolve_level_light_by_entity_id(hass: HomeAssistant, entity_id: str) -> ChihirosRGBLightEntity:
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.platform != DOMAIN or entry.domain != "light":
        raise HomeAssistantError(f"Chihiros light entity not found: {entity_id}")
    data = hass.data.get(DOMAIN, {}).get(entry.config_entry_id)
    if not isinstance(data, LedChihirosData):
        raise HomeAssistantError(f"Chihiros light entity is not loaded: {entity_id}")
    if data.device.power_profile is None:
        raise HomeAssistantError("This model does not support dynamic power limits")
    if data.rgb_light is None or data.rgb_light.entity_id != entity_id:
        raise HomeAssistantError(f"Light entity {entity_id} is not loaded or does not support raw RGB/RGBW levels")
    return data.rgb_light


async def _async_set_levels_service(call: ServiceCall) -> None:
    """Route a complete blend to a power-limited RGB or RGBW lamp."""
    if entity_id := call.data.get("entity_id"):
        entity = _resolve_level_light_by_entity_id(call.hass, entity_id)
    else:
        data = resolve_service_device(call.hass, call.data)
        if not isinstance(data, LedChihirosData):
            raise HomeAssistantError(f"{data.device.name} is not a light")
        if data.device.power_profile is None:
            raise HomeAssistantError("This model does not support dynamic power limits")
        if data.rgb_light is None:
            raise HomeAssistantError(f"Light entity for {data.device.name} is not loaded or is disabled")
        entity = data.rgb_light
    if (user_id := call.context.user_id) is not None:
        user = await call.hass.auth.async_get_user(user_id)
        if user is None:
            raise UnknownUser(context=call.context, permission=POLICY_CONTROL, user_id=user_id)
        if not user.is_admin and not user.permissions.check_entity(entity.entity_id, POLICY_CONTROL):
            raise Unauthorized(context=call.context, permission=POLICY_CONTROL, user_id=user_id)
    await entity.async_set_levels(call.data["levels"])


def _channel_maximum(device: LedChihirosClient, color: str) -> int:
    """Return the raw model-unit maximum for native HA controls."""
    maximum = cast(LedSpec, device.model.spec).max_level(device.colors[color])
    # Power-limited models keep overdrive (> 100) for explicit channel levels;
    # native HA sliders stay on the linear 0..100 scale.
    if device.power_profile is not None:
        return min(maximum, 100)
    return maximum


def _fit_power_limit(device: LedChihirosClient, channels: dict[str, int]) -> dict[str, int]:
    """Scale levels proportionally by the minimum amount needed to fit ``max_power``."""
    profile = device.power_profile
    if profile is None:
        return channels
    by_id = {device.colors[name]: level for name, level in channels.items()}
    if not profile.exceeds_limit(by_id):
        return channels
    lo, hi = 0.0, 1.0
    for _ in range(24):
        mid = (lo + hi) / 2
        candidate = {ch: int(level * mid) for ch, level in by_id.items()}
        if profile.exceeds_limit(candidate):
            hi = mid
        else:
            lo = mid
    return {name: int(level * lo) for name, level in channels.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the light platform for LEDBLE."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    if not isinstance(chihiros_data, LedChihirosData):
        return
    device = chihiros_data.device
    _LOGGER.debug("Setup chihiros entry: %s", device.address)
    channels = device.colors
    has_unified_rgb = set(channels) in ({"red", "green", "blue"}, {"red", "green", "blue", "white"})
    # Pure RGB and WRGB devices expose a single unified entity that writes every
    # colour channel in one BLE transaction, so per-channel entities are not
    # created for them (per-channel writes collide on the wire). White-only,
    # partial colour, and multi-channel (>4 ch, e.g. NOVA) models get one
    # brightness entity per channel.
    entities = (
        [ChihirosRGBLightEntity(chihiros_data)]
        if has_unified_rgb
        else [ChihirosLightEntity(chihiros_data, color=color) for color in channels]
    )
    async_add_entities(entities)


class ChihirosLightEntity(
    ChihirosCoordinatorEntity,
    LightEntity,
    RestoreEntity,
):
    """Representation of Chihiros device."""

    _attr_has_entity_name = True
    _attr_is_on = False
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(
        self,
        data: LedChihirosData,
        color: str,
    ) -> None:
        """Initialise the entity."""
        super().__init__(data, color)
        self._data = data
        self._device = data.device
        self._color = color

        self._attr_translation_key = self._color
        self._attr_extra_state_attributes = {"color": self._color}

    async def async_added_to_hass(self) -> None:
        """Handle entity about to be added to hass event."""
        _LOGGER.debug("Called async_added_to_hass: %s", self.name)
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) and last_state.state in (STATE_ON, STATE_OFF):
            self._attr_is_on = last_state.state == STATE_ON
            self._attr_brightness = last_state.attributes.get("brightness")

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        if ATTR_BRIGHTNESS in kwargs:
            hass_brightness = int(kwargs[ATTR_BRIGHTNESS])
            brightness = math.ceil(hass_brightness * _channel_maximum(self._device, self._color) / 255)
            _LOGGER.debug("Turning on: %s to %s", self.name, brightness)
            await self._set_entity_brightness(brightness)
            self._attr_brightness = hass_brightness
        else:
            # Restore the last known brightness instead of snapping to full,
            # so toggling off/on keeps the previous level.
            hass_brightness = self._attr_brightness or 255
            brightness = math.ceil(hass_brightness * _channel_maximum(self._device, self._color) / 255)
            _LOGGER.debug("Turning on: %s to %s", self.name, brightness)
            await self._set_entity_brightness(brightness)
            self._attr_brightness = hass_brightness
        self._attr_is_on = True
        self.async_write_ha_state()
        _LOGGER.debug("Turned on: %s", self.name)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        _LOGGER.debug("Turning off: %s", self.name)
        await self._set_entity_brightness(0)
        self._attr_is_on = False
        # Keep _attr_brightness at its last level so toggling back on restores it.
        self.async_write_ha_state()
        _LOGGER.debug("Turned off: %s", self.name)

    async def _set_entity_brightness(self, brightness: int) -> None:
        """Set brightness and raise on BLE failure."""
        try:
            async with self.coordinator.async_mode_command(MODE_MANUAL):
                levels = {self._color: brightness}
                await self._device.set_brightness(levels)
                self.coordinator.async_record_mode(MODE_MANUAL, notify=False)
                self._data.light_schedule.supersede(self._data, levels)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set brightness for {self.name}") from ex


class ChihirosRGBLightEntity(
    ChihirosCoordinatorEntity,
    LightEntity,
    RestoreEntity,
):
    """Unified RGB/RGBW light entity for a Chihiros device.

    Exposes a single entity that sets all color channels simultaneously
    in one BLE transaction, avoiding packet collisions that occur when
    per-channel entities are triggered in parallel.
    """

    _attr_has_entity_name = True
    _attr_is_on = False
    _attr_should_poll = False

    def __init__(
        self,
        data: LedChihirosData,
    ) -> None:
        """Initialise the entity."""
        self._has_white = "white" in data.device.colors
        suffix = "rgbw" if self._has_white else "rgb"
        super().__init__(data, suffix)
        self._data = data
        self._device = data.device
        self._attr_color_mode = ColorMode.RGBW if self._has_white else ColorMode.RGB
        self._attr_supported_color_modes = {self._attr_color_mode}
        self._attr_translation_key = suffix

        self._attr_rgb_color: tuple[int, ...] = (255, 255, 255)
        if self._has_white:
            self._attr_rgbw_color: tuple[int, ...] | None = (255, 255, 255, 255)
        else:
            self._attr_rgbw_color = None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose raw model-unit channel levels so overdrive states remain visible."""
        if self._device.power_profile is None or self.coordinator.commanded_mode != MODE_MANUAL:
            return {}
        if self._data.light_schedule.temporary.active:
            levels = self._device.channel_levels
        else:
            levels = self._data.light_schedule.manual_levels
        if not self._data.valid_manual_levels(levels):
            return {}
        return {"raw_levels": dict(levels)}

    @callback
    def _clear_rgb_light(self) -> None:
        if self._data.rgb_light is self:
            self._data.rgb_light = None

    async def async_added_to_hass(self) -> None:
        """Handle entity about to be added to hass event."""
        _LOGGER.debug("Called async_added_to_hass: %s", self.name)
        await super().async_added_to_hass()
        self._data.rgb_light = self
        self.async_on_remove(self._clear_rgb_light)
        if (last_state := await self.async_get_last_state()) and last_state.state in (STATE_ON, STATE_OFF):
            self._attr_is_on = last_state.state == STATE_ON
            self._attr_brightness = last_state.attributes.get("brightness")
            if rgb := last_state.attributes.get("rgb_color"):
                self._attr_rgb_color = tuple(rgb)
            if rgbw := last_state.attributes.get("rgbw_color"):
                self._attr_rgbw_color = tuple(rgbw)

    def _manual_restore_levels(self) -> dict[str, int] | None:
        """Read the confirmed blend under the command lock, never from HA's display color."""
        if self._device.power_profile is None or self.coordinator.commanded_mode != MODE_MANUAL:
            return None
        store = self._data.light_schedule
        levels = self._device.channel_levels if store.temporary.active else store.manual_levels
        if not self._data.valid_manual_levels(levels):
            return None
        if any(levels.values()):
            return levels
        if not store.temporary.active and self._data.valid_manual_levels(store.last_manual_levels):
            return store.last_manual_levels
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        has_explicit_target = ATTR_BRIGHTNESS in kwargs or ATTR_RGBW_COLOR in kwargs or ATTR_RGB_COLOR in kwargs
        master_brightness = int(kwargs.get(ATTR_BRIGHTNESS, self._attr_brightness or 255))

        if ATTR_RGBW_COLOR in kwargs and self._has_white:
            color: tuple[int, ...] = tuple(int(c) for c in kwargs[ATTR_RGBW_COLOR])
        elif ATTR_RGB_COLOR in kwargs:
            # Home Assistant converts rgb_color -> rgbw_color (white=0) for
            # RGBW entities, so this branch is only reached on pure RGB models.
            color = tuple(int(c) for c in kwargs[ATTR_RGB_COLOR])
        elif self._has_white:
            color = self._attr_rgbw_color or (255, 255, 255, 255)
        else:
            color = self._attr_rgb_color or (255, 255, 255)

        # Write to the device before persisting any state attributes, so a
        # failed write never leaves the reported state out of sync with the
        # physical light.
        await self._set_rgb_brightness(color, master_brightness, restore=not has_explicit_target)
        _LOGGER.debug("Turned on: %s", self.name)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        _LOGGER.debug("Turning off: %s", self.name)
        channels = dict.fromkeys(self._device.colors, 0)
        await self._send_raw_channels(channels, error_prefix="Failed to turn off", turn_off=True)
        _LOGGER.debug("Turned off: %s", self.name)

    async def async_set_levels(self, levels: list[int]) -> None:
        """Apply exact RGB(W) levels without silently scaling an unsafe blend."""
        if self._device.power_profile is None:
            raise HomeAssistantError("This model does not support dynamic power limits")
        names = ("red", "green", "blue", "white") if self._has_white else ("red", "green", "blue")
        if len(levels) != len(names):
            raise HomeAssistantError(f"Expected {len(names)} channel levels")
        if not any(levels):
            await self.async_turn_off()
            return
        raw = dict(zip(names, levels, strict=True))
        await self._send_raw_channels(raw)

    def _sync_native_color_from_levels(self, levels: dict[str, int]) -> None:
        """Keep HA's native brightness and RGB(W) color aligned with raw channel levels."""
        names = ("red", "green", "blue", "white") if self._has_white else ("red", "green", "blue")
        ordered = [levels.get(name, 0) for name in names]
        peak = max(ordered, default=0)
        if peak <= 0:
            return
        color = tuple(round(level * 255 / peak) for level in ordered)
        self._attr_rgb_color = color[:3]
        if self._has_white:
            self._attr_rgbw_color = color
        self._attr_brightness = min(255, max(1, round(peak * 255 / 100)))

    def _scale_channel(self, channel: str, value: int, master_brightness: int) -> int:
        """Convert HA colour/brightness units to this channel's raw model units."""
        return math.ceil(value * master_brightness * _channel_maximum(self._device, channel) / (255 * 255))

    def _record_channels(
        self,
        channels: dict[str, int],
        native: tuple[tuple[int, ...], int] | None,
        *,
        turn_off: bool,
        previous: dict[str, int] | None,
    ) -> None:
        """Publish the complete native and raw state together, only after success."""
        store = self._data.light_schedule
        self._attr_is_on = not turn_off
        # The store already retains the current manual blend. Only Off needs a
        # separate copy because supersede replaces the current levels with zeros.
        store.last_manual_levels = previous.copy() if previous else {}
        if native is not None:
            color, self._attr_brightness = native
            self._attr_rgb_color = color[:3]
            if self._has_white:
                self._attr_rgbw_color = color
        elif not turn_off:
            self._sync_native_color_from_levels(channels)
        self.coordinator.async_record_mode(MODE_MANUAL, notify=False)
        store.supersede(self._data, channels)

    async def _send_raw_channels(
        self,
        channels: dict[str, int],
        *,
        error_prefix: str = "Failed to set brightness for",
        turn_off: bool = False,
        restore: bool = False,
        native: tuple[tuple[int, ...], int] | None = None,
    ) -> None:
        """Send an exact blend or fit a native request to the available power."""
        try:
            async with self.coordinator.async_mode_command(MODE_MANUAL):
                previous = self._manual_restore_levels() if turn_off else None
                if native is not None:
                    restored = self._manual_restore_levels() if restore else None
                    target = restored or _fit_power_limit(self._device, channels)
                    if target != channels:
                        native = None
                    channels = target
                await self._device.set_brightness(channels)
                self._record_channels(channels, native, turn_off=turn_off, previous=previous)
        except Exception as ex:
            raise HomeAssistantError(f"{error_prefix} {self.name}: {ex}") from ex

    async def _set_rgb_brightness(
        self,
        color: tuple[int, ...],
        master_brightness: int,
        *,
        restore: bool = False,
    ) -> None:
        """Send all colour channels to the device in one BLE transaction."""
        channels: dict[str, int] = {}
        if len(color) == 4:
            r, g, b, w = color
            channels = {
                "red": self._scale_channel("red", r, master_brightness),
                "green": self._scale_channel("green", g, master_brightness),
                "blue": self._scale_channel("blue", b, master_brightness),
                "white": self._scale_channel("white", w, master_brightness),
            }
        else:
            r, g, b = color
            channels = {
                "red": self._scale_channel("red", r, master_brightness),
                "green": self._scale_channel("green", g, master_brightness),
                "blue": self._scale_channel("blue", b, master_brightness),
            }
        await self._send_raw_channels(channels, restore=restore, native=(color, master_brightness))
