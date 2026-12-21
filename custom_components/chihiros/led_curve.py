"""Native controls for an offline, per-channel lamp curve draft."""

from __future__ import annotations

from copy import deepcopy

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from .led_controls import LightSceneEntity
from .models import LedChihirosData
from .schedule_services import AUTO_CURVE_MAX_POINTS_PER_CHANNEL, async_apply_auto_curve
from .vendor.chihiros_led_control.models import LedProtocol
from .vendor.chihiros_led_control.protocol.led import AUTO_POINT_MAX_MINUTES


class _CurveEntity(LightSceneEntity):
    def __init__(self, data: LedChihirosData, key: str) -> None:
        super().__init__(data, data.light_schedule, key, key)

    @property
    def _channels(self) -> list[str]:
        colors = self._data.device.colors
        return sorted(colors, key=colors.__getitem__)

    @property
    def _channel(self) -> str:
        return self._store.curve_channel or self._channels[0]

    @property
    def _points(self) -> list[list[int]]:
        return self._store.curve.get(str(self._data.device.colors[self._channel]), [])

    @property
    def _index(self) -> int:
        return min(self._store.curve_point, len(self._points) - 1)

    @callback
    def _set_points(self, points: list[list[int]]) -> None:
        channel = str(self._data.device.colors[self._channel])
        curve = self._store.curve.copy()
        if points:
            curve[channel] = points
        else:
            curve.pop(channel, None)
        self._store.draft_curve = curve
        self._draft_changed()

    @callback
    def _draft_changed(self) -> None:
        self._store.curve_point = max(0, self._index)
        self._store.async_changed()
        self.coordinator.async_update_listeners()


class _CurveSelect(_CurveEntity, SelectEntity):
    @property
    def available(self) -> bool:
        """Select draft points even when the lamp is offline."""
        return True


class _CurveChannel(_CurveSelect):
    def __init__(self, data: LedChihirosData) -> None:
        super().__init__(data, "curve_channel")
        self._attr_options = self._channels

    @property
    def current_option(self) -> str:
        return self._channel

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        return {
            "curve_channels": self._data.device.colors,
            "draft_curve": self._store.curve,
            "curve_time_step": 1 if self._data.device.model.spec.protocol is LedProtocol.SEA_LED else 30,
        }

    async def async_select_option(self, option: str) -> None:
        self._store.curve_channel = option
        self._store.curve_point = 0
        self.coordinator.async_update_listeners()


class _CurvePoint(_CurveSelect):
    @staticmethod
    def _label(index: int, point: list[int]) -> str:
        minutes, level = point
        hour, minute = divmod(minutes, 60)
        return f"{index + 1} · {hour:02}:{minute:02} · {level}%"

    @property
    def options(self) -> list[str]:
        return [self._label(index, point) for index, point in enumerate(self._points)]

    @property
    def current_option(self) -> str | None:
        points = self._points
        return self._label(self._index, points[self._index]) if points else None

    async def async_select_option(self, option: str) -> None:
        self._store.curve_point = self.options.index(option)
        self.coordinator.async_update_listeners()


class _CurveNumber(_CurveEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1
    _attr_native_min_value = 0

    def __init__(self, data: LedChihirosData, *, minutes: bool) -> None:
        super().__init__(data, "curve_minutes" if minutes else "curve_level")
        self._component = 0 if minutes else 1
        self._attr_native_max_value = AUTO_POINT_MAX_MINUTES if minutes else 100
        self._attr_native_unit_of_measurement = UnitOfTime.MINUTES if minutes else PERCENTAGE

    @property
    def available(self) -> bool:
        return bool(self._points)

    @property
    def native_value(self) -> int | None:
        points = self._points
        return points[self._index][self._component] if points else None

    async def async_set_native_value(self, value: float) -> None:
        if not self._points:
            raise HomeAssistantError("Add a point before editing the curve")
        if value % 1 or not 0 <= value <= self.native_max_value:
            raise HomeAssistantError("Enter a whole number within the curve field's range")
        points = self._points.copy()
        index = self._index
        point = points[index].copy()
        point[self._component] = int(value)
        points[index] = point
        self._set_points(points)


class _AddCurvePoint(_CurveEntity, ButtonEntity):
    _attr_icon = "mdi:plus"

    @property
    def available(self) -> bool:
        return len(self._points) < AUTO_CURVE_MAX_POINTS_PER_CHANNEL

    async def async_press(self) -> None:
        points = self._points
        if len(points) >= AUTO_CURVE_MAX_POINTS_PER_CHANNEL:
            raise HomeAssistantError(
                f"At most {AUTO_CURVE_MAX_POINTS_PER_CHANNEL} curve points are supported per channel"
            )
        used = {minute for minute, _ in points}
        span = AUTO_POINT_MAX_MINUTES + 1
        start = (points[-1][0] + 60) % span if points else 480
        minute = next((start + n) % span for n in range(span) if (start + n) % span not in used)
        self._store.curve_point = len(points)
        self._set_points([*points, [minute, 0]])


class _RemoveCurvePoint(_CurveEntity, ButtonEntity):
    _attr_icon = "mdi:minus"

    @property
    def available(self) -> bool:
        return bool(self._points)

    async def async_press(self) -> None:
        if not self._points:
            raise HomeAssistantError("Add a point before removing from the curve")
        points = self._points.copy()
        points.pop(self._index)
        self._set_points(points)


class _RestoreCurve(_CurveEntity, ButtonEntity):
    _attr_icon = "mdi:restore"

    @property
    def available(self) -> bool:
        baseline = self._store.curve_baseline
        return bool(baseline) and baseline != self._store.curve

    async def async_press(self) -> None:
        baseline = self._store.curve_baseline
        if not baseline:
            raise HomeAssistantError("No saved curve is available to restore")
        self._store.draft_curve = deepcopy(baseline)
        self._draft_changed()


class _ApplyCurve(_CurveEntity, ButtonEntity):
    _attr_icon = "mdi:content-save"

    @property
    def available(self) -> bool:
        return self.coordinator.always_available or super().available

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        saved = self._store.saved_curve
        draft = self._store.curve
        return {
            "saved_kind": self._store.saved_kind,
            "saved_curve": saved,
            "draft_point_count": sum(map(len, draft.values())),
            "saved_point_count": sum(map(len, saved.values())) if saved is not None else None,
            "curve_dirty": draft != self._store.curve_baseline,
        }

    async def async_press(self) -> None:
        curve = {int(channel): points for channel, points in self._store.curve.items()}
        await async_apply_auto_curve(self._data, curve)


def light_curve_entities(data: object, platform: str) -> list[_CurveEntity]:
    """Expose the curve controls wherever the LED driver supports point writes."""
    if not isinstance(data, LedChihirosData) or not data.device.colors:
        return []
    if platform == "select":
        return [_CurveChannel(data), _CurvePoint(data, "curve_point")]
    if platform == "number":
        return [_CurveNumber(data, minutes=True), _CurveNumber(data, minutes=False)]
    return [
        _AddCurvePoint(data, "curve_add"),
        _RemoveCurvePoint(data, "curve_remove"),
        _RestoreCurve(data, "curve_restore"),
        _ApplyCurve(data, "curve_apply"),
    ]
