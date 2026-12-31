"""Dosing pump and fan number controls."""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from dataclasses import dataclass
from typing import Any, cast

import voluptuous as vol
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfTemperature, UnitOfVolume
from homeassistant.core import HomeAssistant, ServiceCall, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.restore_state import async_get as async_get_restore_data
from homeassistant.util.unit_conversion import TemperatureConverter

from .co2_linked_entities import co2_linked_entities
from .const import DOMAIN
from .container import container_entities
from .entity import ChihirosCoordinatorEntity, chihiros_device_info, chihiros_unique_id
from .heater import (
    ChihirosHeaterCalibrationNumber,
    ChihirosHeaterPowerNumber,
    ChihirosHeaterProtectorNumber,
    ChihirosHeaterTemperatureNumber,
)
from .led_controls import light_control_entities
from .lib.chihiros_led_control.models import LedFeature
from .lib.chihiros_led_control.protocol.dosing import MANUAL_DOSE_VOLUME_MAX_ML, MANUAL_DOSE_VOLUME_MIN_ML
from .models import ChihirosData, DosingChihirosData, HeaterChihirosData, LedChihirosData, StirrerChihirosData
from .runtime import DosingChihirosClient, LedChihirosClient, has_led_feature
from .service_utils import DEVICE_SELECTOR_SCHEMA, async_require_device_control, finite_float, resolve_service_device
from .standalone_fan import standalone_fan_entities
from .stirrer import ChihirosStirPreRunNumber, ChihirosStirSpeedNumber

_LOGGER = logging.getLogger(__name__)

# Minimum gap between the fan start and stop temperatures (vendor app hysteresis).
FAN_TEMP_HYSTERESIS = 2
SIGNAL_FAN_TEMP_UPDATED = f"{DOMAIN}_fan_temp_updated"


def _fan_temp_signal(address: str) -> str:
    """Return the dispatcher signal for one device's fan temperature controls."""
    return f"{SIGNAL_FAN_TEMP_UPDATED}_{address.lower()}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up number controls for the configured Chihiros device."""
    chihiros_data: ChihirosData = hass.data[DOMAIN][entry.entry_id]
    _remove_obsolete_heater_numbers(hass, entry, chihiros_data)
    entities: list[NumberEntity] = []
    if isinstance(chihiros_data, DosingChihirosData):
        entities.extend(
            ChihirosDosingVolumeNumber(chihiros_data.device, chihiros_data, pump_idx)
            for pump_idx in range(chihiros_data.dosing_totals.pump_count)
        )
        entities.extend(container_entities(chihiros_data, "number"))
    if has_led_feature(chihiros_data.device, LedFeature.FAN) and isinstance(chihiros_data, LedChihirosData):
        device = cast(LedChihirosClient, chihiros_data.device)
        pair = chihiros_data.fan_temperature_pair
        if pair is None:
            pair = chihiros_data.fan_temperature_pair = FanTemperaturePair()
        entities.extend(
            (
                ChihirosFanStartTempNumber(chihiros_data, device, pair),
                ChihirosFanStopTempNumber(chihiros_data, device, pair),
            )
        )
    entities.extend(_stirrer_numbers(chihiros_data))
    entities.extend(_heater_numbers(chihiros_data))
    entities.extend(light_control_entities(chihiros_data, "number"))
    entities.extend(standalone_fan_entities(chihiros_data, "number"))
    entities.extend(co2_linked_entities(chihiros_data, entry, "number"))
    if entities:
        async_add_entities(entities)


def _remove_obsolete_heater_numbers(hass: HomeAssistant, entry: ConfigEntry, data: ChihirosData) -> None:
    """Remove the current heater's obsolete separate auto-setpoint entities."""
    if not isinstance(data, HeaterChihirosData):
        return
    registry = er.async_get(hass)
    for suffix in ("heater_auto_temperature", "heater_auto_power"):
        entity_id = registry.async_get_entity_id("number", DOMAIN, chihiros_unique_id(data.coordinator.address, suffix))
        if entity_id is not None and registry.async_get(entity_id).config_entry_id == entry.entry_id:
            registry.async_remove(entity_id)


def _heater_numbers(chihiros_data: ChihirosData) -> list[NumberEntity]:
    """Build the shared setpoints and configuration numbers for a heater."""
    if not isinstance(chihiros_data, HeaterChihirosData):
        return []
    return [
        ChihirosHeaterTemperatureNumber(chihiros_data),
        ChihirosHeaterPowerNumber(chihiros_data),
        ChihirosHeaterProtectorNumber(chihiros_data),
        ChihirosHeaterCalibrationNumber(chihiros_data),
    ]


def _stirrer_numbers(chihiros_data: ChihirosData) -> list[NumberEntity]:
    """Build the speed and pre-run numbers for a magnetic stirrer."""
    if not isinstance(chihiros_data, StirrerChihirosData):
        return []
    return [
        entity
        for channel in range(len(chihiros_data.stirrer_states))
        for entity in (
            ChihirosStirSpeedNumber(chihiros_data, channel),
            ChihirosStirPreRunNumber(chihiros_data, channel),
        )
    ]


class ChihirosDosingVolumeNumber(NumberEntity, RestoreEntity):
    """Number entity for a pump's manual dose volume."""

    _attr_has_entity_name = True
    _attr_translation_key = "pump_dose_volume"
    _attr_native_min_value = MANUAL_DOSE_VOLUME_MIN_ML
    _attr_native_max_value = MANUAL_DOSE_VOLUME_MAX_ML
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_mode = NumberMode.BOX

    def __init__(self, device: DosingChihirosClient, chihiros_data: DosingChihirosData, pump_idx: int) -> None:
        """Initialize the dose volume number."""
        self._device = device
        self._chihiros_data = chihiros_data
        self._pump_idx = pump_idx
        pump_number = pump_idx + 1
        self._attr_translation_placeholders = {"pump": str(pump_number)}
        self._attr_unique_id = chihiros_unique_id(device.address, f"dosing_pump_{pump_number}_dose_volume")
        self._attr_device_info = chihiros_device_info(device, device.address)
        self._attr_native_value = chihiros_data.dosing_volumes[pump_idx]

    async def async_added_to_hass(self) -> None:
        """Restore the last configured manual dose volume."""
        if last_state := await self.async_get_last_state():
            try:
                value = round(float(last_state.state), 1)
            except ValueError:
                return
            if self.native_min_value <= value <= self.native_max_value:
                self._set_value(value)

    async def async_set_native_value(self, value: float) -> None:
        """Set the dose volume for this pump."""
        self._set_value(round(value, 1))
        self.async_write_ha_state()

    def _set_value(self, value: float) -> None:
        """Update local runtime state for this pump volume."""
        self._chihiros_data.dosing_volumes[self._pump_idx] = value
        self._attr_native_value = value


class FanTemperaturePair:
    """Share display state and serialize paired writes."""

    def __init__(self) -> None:
        """Start with no trusted settings or display values."""
        self.lock = asyncio.Lock()
        self.initialized = False
        self.values: list[int | None] = [None, None]
        self.trusted = False

    async def async_write(self, hass: HomeAssistant, data: LedChihirosData, start: int, stop: int) -> None:
        """Write and publish an explicitly selected pair; caller holds the lock."""
        try:
            async with data.coordinator.async_device_command():
                await data.device.set_fan_start_stop_temp(start, stop)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set fan temperatures for {data.title}") from ex
        self.values = [start, stop]
        self.trusted = True
        self.updated_at = time.time()
        self.initialized = True
        async_dispatcher_send(hass, _fan_temp_signal(data.device.address))


def _validate_confirmed_pair(saved: Any) -> list[int] | None:
    if (
        isinstance(saved, (list, tuple))
        and len(saved) == 2
        and all(type(value) is int for value in saved)
        and 15 <= saved[1] <= saved[0] - FAN_TEMP_HYSTERESIS <= 58
    ):
        return list(saved)
    return None


def _confirmed_thresholds(state: State | None) -> list[int] | None:
    """Return a validated confirmed [start, stop] pair from saved state, if present."""
    if state is None:
        return None
    return _validate_confirmed_pair(state.attributes.get("confirmed_thresholds"))


def _latest_confirmed_thresholds(own: State | None, partner: State | None) -> list[int] | None:
    """Pick the most recently updated valid confirmed pair across both entities."""
    candidates = [
        (state.last_updated, saved)
        for state in (own, partner)
        if state is not None and (saved := _confirmed_thresholds(state)) is not None
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def _latest_stored_confirmed_thresholds(own_stored: Any, partner_stored: Any) -> tuple[list[int], float] | None:
    """Pick the most recently saved valid confirmed pair and timestamp from extra data or state."""
    candidates: list[tuple[float, list[int]]] = []
    for stored in (own_stored, partner_stored):
        if stored is None:
            continue
        extra = stored.extra_data.as_dict() if stored.extra_data is not None else {}
        saved = _validate_confirmed_pair(extra.get("confirmed_thresholds")) or _confirmed_thresholds(stored.state)
        if saved is not None:
            timestamp = extra.get("updated")
            if isinstance(timestamp, int | float) and not isinstance(timestamp, bool):
                candidates.append((float(timestamp), saved))
            else:
                candidates.append((stored.last_seen.timestamp(), saved))
    if not candidates:
        return None
    timestamp, saved = max(candidates, key=lambda item: item[0])
    return saved, timestamp


@dataclass
class _FanThresholdStoredData(ExtraStoredData):
    """Persist confirmed VIVID III fan thresholds across offline restarts."""

    value: int | None
    confirmed_thresholds: list[int] | None
    updated: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize threshold state."""
        return {"value": self.value, "confirmed_thresholds": self.confirmed_thresholds, "updated": self.updated}


class ChihirosFanTempNumberBase(ChihirosCoordinatorEntity, NumberEntity, RestoreEntity):
    """Base for the VIVID3 fan start/stop temperature numbers."""

    _attr_should_poll = False
    _attr_native_min_value = 15
    _attr_native_max_value = 60
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.BOX

    _partner_unique_id_suffix = ""
    _is_start = False

    def __init__(self, data: ChihirosData, device: LedChihirosClient, pair: FanTemperaturePair, suffix: str) -> None:
        """Initialize the fan temperature number with its shared pair state."""
        super().__init__(data, suffix)
        self._data = data
        self._device = device
        self._pair = pair

    async def async_added_to_hass(self) -> None:
        """Restore display values without writing or trusting legacy defaults."""
        await super().async_added_to_hass()
        async with self._pair.lock:
            if not self._pair.initialized:
                self._pair.initialized = True
                own_stored = self._stored_state_for_entity(self.entity_id)
                partner_entity_id = er.async_get(self.hass).async_get_entity_id(
                    "number", DOMAIN, chihiros_unique_id(self._device.address, self._partner_unique_id_suffix)
                )
                partner_stored = self._stored_state_for_entity(partner_entity_id) if partner_entity_id else None
                own = await self.async_get_last_state()
                partner = partner_stored.state if partner_stored is not None else self._partner_restored_state()
                states = (own, partner) if self._is_start else (partner, own)
                values = [self._stored_value(state) if state is not None else None for state in states]
                self._pair.values = [round(value) if value is not None else None for value in values]
                if (restored := _latest_stored_confirmed_thresholds(own_stored, partner_stored)) is not None:
                    self._pair.values, self._pair.updated_at = restored
                    self._pair.trusted = True
                elif (saved := _latest_confirmed_thresholds(own, partner)) is not None:
                    self._pair.values = saved
                    self._pair.trusted = True
        self.async_on_remove(
            async_dispatcher_connect(self.hass, _fan_temp_signal(self._device.address), self._async_temp_updated)
        )

    @property
    def extra_restore_state_data(self) -> _FanThresholdStoredData:
        """Keep confirmed thresholds across restarts while the lamp is unavailable."""
        return _FanThresholdStoredData(
            self._pair.values[0 if self._is_start else 1],
            list(self._pair.values) if self._pair.trusted and all(v is not None for v in self._pair.values) else None,
            getattr(self._pair, "updated_at", None) if self._pair.trusted else None,
        )

    def _stored_state_for_entity(self, entity_id: str) -> Any:
        restore_data = async_get_restore_data(self.hass)
        getter = getattr(restore_data, "async_get_stored_state", None)
        return getter(entity_id) if callable(getter) else restore_data.last_states.get(entity_id)  # type: ignore[attr-defined]

    @callback
    def _async_temp_updated(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """Show the last temperature, including display-only legacy values."""
        value = self._pair.values[0 if self._is_start else 1]
        return float(value) if value is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Keep the confirmed pair together even if one entity is disabled."""
        if self._pair.trusted:
            return {"confirmed_thresholds": list(self._pair.values)}
        return {}

    def _stored_value(self, state: State) -> float | None:
        """Parse a saved temperature in its displayed unit, accepting legacy Celsius states."""
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            return None
        if state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == UnitOfTemperature.FAHRENHEIT:
            value = round(
                TemperatureConverter.convert(value, UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS), 6
            )
        if self._attr_native_min_value <= value <= self._attr_native_max_value:
            return value
        return None

    def _partner_restored_state(self) -> State | None:
        """Return the paired number's restored state, even when disabled."""
        partner_unique_id = chihiros_unique_id(self._device.address, self._partner_unique_id_suffix)
        registry = er.async_get(self.hass)
        partner_entity_id = registry.async_get_entity_id("number", DOMAIN, partner_unique_id)
        if partner_entity_id is None:
            return None
        restore_data = async_get_restore_data(self.hass)
        getter = getattr(restore_data, "async_get_stored_state", None)
        stored_state = (
            getter(partner_entity_id) if callable(getter) else restore_data.last_states.get(partner_entity_id)  # type: ignore[attr-defined]
        )
        if stored_state is None:
            return None
        return stored_state.state

    async def async_set_native_value(self, value: float) -> None:
        """Change one threshold only when its partner was explicitly confirmed."""
        async with self._pair.lock:
            if not self._pair.trusted:
                raise ServiceValidationError("Set both fan temperatures using chihiros.set_vivid_fan_thresholds first")
            start, stop = self._pair.values
            if self._is_start:
                start = round(value)
            else:
                stop = round(value)
            assert start is not None and stop is not None
            if start < stop + FAN_TEMP_HYSTERESIS:
                raise ServiceValidationError("Fan start temperature must be at least 2 °C above stop temperature")
            await self._pair.async_write(self.hass, cast(LedChihirosData, self._data), start, stop)


class ChihirosFanStartTempNumber(ChihirosFanTempNumberBase):
    """Number entity for the VIVID3 fan auto-mode start temperature."""

    _is_start = True
    _attr_has_entity_name = True
    _attr_translation_key = "fan_start_temperature"

    def __init__(self, data: ChihirosData, device: LedChihirosClient, pair: FanTemperaturePair) -> None:
        """Initialize the fan start temperature number."""
        super().__init__(data, device, pair, "fan_start_temp")
        self._partner_unique_id_suffix = "fan_stop_temp"


class ChihirosFanStopTempNumber(ChihirosFanTempNumberBase):
    """Number entity for the VIVID3 fan auto-mode stop temperature."""

    _attr_has_entity_name = True
    _attr_translation_key = "fan_stop_temperature"

    def __init__(self, data: ChihirosData, device: LedChihirosClient, pair: FanTemperaturePair) -> None:
        """Initialize the fan stop temperature number."""
        super().__init__(data, device, pair, "fan_stop_temp")
        self._partner_unique_id_suffix = "fan_start_temp"


def _validate_vivid_thresholds(data: dict[str, Any]) -> dict[str, Any]:
    start, stop = data["start_c"], data["stop_c"]
    if not (start.is_integer() and stop.is_integer() and 15 <= stop <= start - FAN_TEMP_HYSTERESIS <= 58):
        raise vol.Invalid("Fan temperatures must be whole degrees from 15 to 60, with start at least 2 above stop")
    return data


_VIVID_THRESHOLDS_SCHEMA = vol.All(
    vol.Schema(
        {
            **DEVICE_SELECTOR_SCHEMA,
            vol.Required("start_c"): finite_float,
            vol.Required("stop_c"): finite_float,
        }
    ),
    _validate_vivid_thresholds,
)


async def _async_set_vivid_fan_thresholds(hass: HomeAssistant, call: ServiceCall) -> None:
    data = resolve_service_device(hass, call.data)
    if not isinstance(data, LedChihirosData) or not has_led_feature(data.device, LedFeature.FAN):
        raise ServiceValidationError("Select a VIVID III light with a fan")
    await async_require_device_control(call, data, [("fan", "fan")])
    pair = data.fan_temperature_pair
    if pair is None:
        pair = data.fan_temperature_pair = FanTemperaturePair()
    async with pair.lock:
        await pair.async_write(hass, data, int(call.data["start_c"]), int(call.data["stop_c"]))


def async_register_vivid_fan_service(hass: HomeAssistant) -> None:
    """Register the paired lamp temperature action."""
    if not hass.services.has_service(DOMAIN, "set_vivid_fan_thresholds"):
        hass.services.async_register(
            DOMAIN,
            "set_vivid_fan_thresholds",
            functools.partial(_async_set_vivid_fan_thresholds, hass),
            schema=_VIVID_THRESHOLDS_SCHEMA,
        )


def async_remove_vivid_fan_service(hass: HomeAssistant) -> None:
    """Remove the paired lamp temperature action."""
    if hass.services.has_service(DOMAIN, "set_vivid_fan_thresholds"):
        hass.services.async_remove(DOMAIN, "set_vivid_fan_thresholds")
