"""Home Assistant entities for standalone Chihiros cooling fans (DYFAN / DYNFAN)."""

# Standard Home Assistant entity overrides keep self-explanatory signatures.
# ruff: noqa: D102, D107

from __future__ import annotations

from typing import Any

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.entity import EntityCategory

from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .models import ChihirosData, FanChihirosData


class _StandaloneFanBase(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, data: FanChihirosData, suffix: str, name: str) -> None:
        super().__init__(data.coordinator)
        self._fan_data = data
        self._attr_name = name
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, suffix)
        self._attr_device_info = chihiros_device_info(data.device, data.title)


class ChihirosStandaloneFanEntity(_StandaloneFanBase, FanEntity):
    """Manual speed control for a standalone cooling fan."""

    _attr_supported_features = FanEntityFeature.SET_SPEED | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan", "Fan")
        self._percentage = 0
        self._is_on = False

    @property
    def is_on(self) -> bool:
        return self._is_on

    @property
    def percentage(self) -> int:
        return self._percentage

    async def async_set_percentage(self, percentage: int) -> None:
        await self._fan_data.device.set_speed(percentage)  # type: ignore[attr-defined]
        self._percentage = percentage
        self._is_on = percentage > 0
        self.async_write_ha_state()

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs: Any) -> None:
        target = self._percentage or 50 if percentage is None else percentage
        await self.async_set_percentage(target)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_percentage(0)


class _StandaloneFanTempNumber(_StandaloneFanBase, NumberEntity):
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, data: FanChihirosData, suffix: str, name: str, initial: int) -> None:
        super().__init__(data, suffix, name)
        self._value = float(initial)

    @property
    def native_value(self) -> float:
        return self._value


class ChihirosStandaloneFanLowTempNumber(_StandaloneFanTempNumber):
    """Auto-mode low threshold (°C)."""

    def __init__(self, data: FanChihirosData, pair: dict[str, int]) -> None:
        super().__init__(data, "fan_low_temp", "Fan stop temperature", pair["low"])
        self._pair = pair

    async def async_set_native_value(self, value: float) -> None:
        low = int(value)
        high = max(self._pair["high"], low + 1)
        await self._fan_data.device.set_temperature_range(low, high)  # type: ignore[attr-defined]
        self._pair["low"], self._pair["high"] = low, high
        self._value = float(low)
        self.async_write_ha_state()


class ChihirosStandaloneFanHighTempNumber(_StandaloneFanTempNumber):
    """Auto-mode high threshold (°C)."""

    def __init__(self, data: FanChihirosData, pair: dict[str, int]) -> None:
        super().__init__(data, "fan_high_temp", "Fan start temperature", pair["high"])
        self._pair = pair

    async def async_set_native_value(self, value: float) -> None:
        high = int(value)
        low = min(self._pair["low"], high - 1)
        await self._fan_data.device.set_temperature_range(low, high)  # type: ignore[attr-defined]
        self._pair["low"], self._pair["high"] = low, high
        self._value = float(high)
        self.async_write_ha_state()


class ChihirosStandaloneFanAlertTempNumber(_StandaloneFanTempNumber):
    """Over-temperature alert threshold (°C)."""

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_alert_temp", "Alert temperature", 35)

    async def async_set_native_value(self, value: float) -> None:
        temp = int(value)
        await self._fan_data.device.set_alert_temperature(temp)  # type: ignore[attr-defined]
        self._value = float(temp)
        self.async_write_ha_state()


class ChihirosStandaloneFanEcoSwitch(_StandaloneFanBase, SwitchEntity):
    """Echo mode switch for standalone cooling fans."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: FanChihirosData) -> None:
        super().__init__(data, "fan_eco_mode", "Echo mode")
        self._is_on = False

    @property
    def is_on(self) -> bool:
        return self._is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._fan_data.device.set_eco_mode(True)  # type: ignore[attr-defined]
        self._is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._fan_data.device.set_eco_mode(False)  # type: ignore[attr-defined]
        self._is_on = False
        self.async_write_ha_state()


def standalone_fan_entities(data: ChihirosData, platform: str) -> list[Any]:
    """Return standalone fan entities for the requested HA platform."""
    if not isinstance(data, FanChihirosData):
        return []
    if platform == "fan":
        return [ChihirosStandaloneFanEntity(data)]
    if platform == "number":
        pair = {"low": 25, "high": 28}
        return [
            ChihirosStandaloneFanLowTempNumber(data, pair),
            ChihirosStandaloneFanHighTempNumber(data, pair),
            ChihirosStandaloneFanAlertTempNumber(data),
        ]
    if platform == "switch":
        return [ChihirosStandaloneFanEcoSwitch(data)]
    return []
