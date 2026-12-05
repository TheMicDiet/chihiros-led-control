"""Pump channel schedules: an on/off switch and the app's four schedule types per channel.

Home Assistant is the source of truth: turning a channel's schedule on writes
the schedule set here (replacing one set in the vendor app), off deactivates the
channel. While on, any change is written at once. Writes go through
``chihiros.set_dosing_schedule``, so they are recorded and mirrored to linked
stirrers like the action.

Schedule types, as in the app (``dosing_mode_*``):

* single: one dose of the daily volume at the dose time
* auto (24 hours): the daily volume split into 24 hourly doses at a fixed minute
* timer: up to four times, each with its own volume
* free ("custom"): windows with a dose count; the pump spreads the daily volume
"""

from __future__ import annotations

import datetime
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.const import UnitOfVolume
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from .const import DOMAIN
from .container import (
    PUMP_DAY_PRESETS,
    PUMP_FREE_WINDOWS,
    PUMP_SCHEDULE_TYPES,
    PUMP_TIMER_SLOTS,
    SERVICE_SET_DOSING_SCHEDULE,
    ChihirosContainerEntity,
    PumpScheduleConfig,
)
from .vendor.chihiros_led_control.protocol.dosing import MANUAL_DOSE_VOLUME_MAX_ML

# The app's limits (``dosing_warning_*``): at least 0.2 mL per dose, at most 24 doses a day,
# windows of at least 30 minutes.
MIN_DOSE_ML = 0.2
MAX_DOSES_PER_DAY = 24
MIN_WINDOW_MINUTES = 30


def _minutes(value: str) -> int:
    at = datetime.time.fromisoformat(value)
    return at.hour * 60 + at.minute


def _single(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> tuple[list[dict[str, Any]], float]:
    if daily_ml < MIN_DOSE_ML:
        raise HomeAssistantError(f"A dose must be at least {MIN_DOSE_ML} mL")
    return [{"start": dose_time, "ml": daily_ml}], daily_ml


def _hourly(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> tuple[list[dict[str, Any]], float]:
    hourly = round(daily_ml / 24, 2)
    if hourly < MIN_DOSE_ML:
        raise HomeAssistantError(
            f"24-hour mode doses a 24th of the daily volume each hour; set at least {MIN_DOSE_ML * 24:.1f} mL a day"
        )
    return [{"start": f"00:{config.minute:02d}", "ml": hourly}], daily_ml


def _timer(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> tuple[list[dict[str, Any]], float]:
    points = [{"start": at, "ml": float(ml)} for at, ml in config.timer if float(ml) > 0]
    if not points:
        raise HomeAssistantError("Set a volume for at least one dose time")
    if any(point["ml"] < MIN_DOSE_ML for point in points):
        raise HomeAssistantError(f"A dose must be at least {MIN_DOSE_ML} mL")
    if len({point["start"] for point in points}) != len(points):
        raise HomeAssistantError("Two doses are set for the same time")
    points.sort(key=lambda point: _minutes(point["start"]))
    return points, round(sum(point["ml"] for point in points), 1)


def _free(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> tuple[list[dict[str, Any]], float]:
    points = [{"start": start, "end": end, "count": int(count)} for start, end, count in config.windows if count]
    if not points:
        raise HomeAssistantError("Set a dose count for at least one window")
    if any(_minutes(point["end"]) - _minutes(point["start"]) < MIN_WINDOW_MINUTES for point in points):
        raise HomeAssistantError(f"A window must end at least {MIN_WINDOW_MINUTES} minutes after it starts, same day")
    total = sum(point["count"] for point in points)
    if total > MAX_DOSES_PER_DAY:
        raise HomeAssistantError(f"At most {MAX_DOSES_PER_DAY} doses a day")
    if daily_ml / total < MIN_DOSE_ML:
        raise HomeAssistantError(f"A dose must be at least {MIN_DOSE_ML} mL; raise the daily volume or lower the count")
    return points, daily_ml


_BUILDERS = {"single": _single, "auto": _hourly, "timer": _timer, "free": _free}


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def runs_on(config: PumpScheduleConfig, day: datetime.date) -> bool:
    """Return whether the schedule doses on ``day``."""
    days = PUMP_DAY_PRESETS[config.days]
    return "everyday" in days or _WEEKDAYS[day.weekday()] in days


def dose_events(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> list[tuple[int, float]]:
    """Return a day's doses as (minute of day, mL), or none when the settings are invalid.

    Custom windows are taken as evenly spaced doses from the window start, as the pump spreads them.
    """
    try:
        points, total = _BUILDERS[config.type](config, dose_time, daily_ml)
    except HomeAssistantError:
        return []
    if config.type == "auto":
        hourly = total / 24
        return [(hour * 60 + config.minute, hourly) for hour in range(24)]
    if config.type == "free":
        count = sum(point["count"] for point in points)
        events = []
        for point in points:
            start, end = _minutes(point["start"]), _minutes(point["end"])
            step = (end - start) / point["count"]
            events.extend((int(start + step * index), total / count) for index in range(point["count"]))
        return events
    return [(_minutes(point["start"]), point["ml"]) for point in points]


def planned_daily_ml(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> float:
    """Return the average volume a day over a week of this schedule."""
    per_dosing_day = sum(volume for _minute, volume in dose_events(config, dose_time, daily_ml))
    monday = datetime.date(2024, 1, 1)
    days = sum(runs_on(config, monday + datetime.timedelta(days=offset)) for offset in range(7))
    return per_dosing_day * days / 7


def schedule_service_data(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> dict[str, Any]:
    """Return ``set_dosing_schedule`` data for a channel's settings, or raise when they are invalid."""
    points, total = _BUILDERS[config.type](config, dose_time, daily_ml)
    return {"mode": config.type, "points": points, "daily_ml": total, "weekdays": PUMP_DAY_PRESETS[config.days]}


class _PumpScheduleEntity(ChihirosContainerEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def _config(self) -> PumpScheduleConfig:
        return self._tracker.channel(self._pump_idx).schedule

    def _record(self) -> dict[str, Any]:
        return self._data.dosing_programming.channels.get(self._pump_idx, {})

    @property
    def _schedule_on(self) -> bool:
        return bool(self._record().get("active"))

    async def _async_write(self, *, active: bool) -> None:
        channel = self._tracker.channel(self._pump_idx)
        data = schedule_service_data(channel.schedule, channel.dose_time, channel.daily_ml)
        await self.hass.services.async_call(
            DOMAIN,
            SERVICE_SET_DOSING_SCHEDULE,
            {"address": self._data.coordinator.address, "channel": self._pump_idx + 1, "active": active, **data},
            blocking=True,
        )
        self._async_changed()

    async def _async_changed_setting(self) -> None:
        """Save the setting and rewrite the schedule while it runs."""
        self._tracker.async_update_channel(self._pump_idx)
        if self._schedule_on:
            await self._async_write(active=True)
        else:
            self._async_changed()


class ChihirosPumpScheduleSwitch(_PumpScheduleEntity, SwitchEntity):
    """Run this channel's schedule, or stop scheduled dosing."""

    _attr_entity_category = None
    _attr_icon = "mdi:calendar-clock"
    _key = "schedule"
    _label = "schedule"

    @property
    def is_on(self) -> bool | None:
        """Return whether Home Assistant runs this channel's schedule (off until first written)."""
        return bool(self._record().get("active", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show the written schedule type."""
        return {"schedule_type": self._record().get("mode")}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write and run the schedule."""
        await self._async_write(active=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Deactivate the channel."""
        await self._async_write(active=False)


class _PumpSelect(_PumpScheduleEntity, SelectEntity):
    _field = ""

    @property
    def current_option(self) -> str:
        """Return the setting."""
        return getattr(self._config, self._field)

    async def async_select_option(self, option: str) -> None:
        """Change the setting."""
        setattr(self._config, self._field, option)
        await self._async_changed_setting()


class ChihirosPumpScheduleType(_PumpSelect):
    """Schedule type of the channel; every type's settings stay enabled and keep their values."""

    _attr_icon = "mdi:format-list-bulleted-type"
    _attr_options = list(PUMP_SCHEDULE_TYPES)
    _key = "schedule_type"
    _label = "schedule type"
    _field = "type"


class ChihirosPumpScheduleDays(_PumpSelect):
    """Days the schedule runs."""

    _attr_icon = "mdi:calendar-week"
    _attr_options = list(PUMP_DAY_PRESETS)
    _key = "schedule_days"
    _label = "days"
    _field = "days"


class ChihirosPumpDoseTime(_PumpScheduleEntity, TimeEntity):
    """Time of the single daily dose."""

    _attr_icon = "mdi:clock-outline"
    _key = "dose_time"
    _label = "dose time"

    @property
    def native_value(self) -> datetime.time:
        """Return the dose time."""
        return datetime.time.fromisoformat(self._tracker.channel(self._pump_idx).dose_time)

    async def async_set_value(self, value: datetime.time) -> None:
        """Change the dose time."""
        self._tracker.channel(self._pump_idx).dose_time = value.strftime("%H:%M")
        await self._async_changed_setting()


class ChihirosPumpDailyDose(_PumpScheduleEntity, NumberEntity):
    """Daily volume of the single, 24-hour and custom types."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0.1
    _attr_native_max_value = MANUAL_DOSE_VOLUME_MAX_ML
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_icon = "mdi:water-plus-outline"
    _key = "daily_dose"
    _label = "daily dose"

    @property
    def native_value(self) -> float:
        """Return the daily volume."""
        return self._tracker.channel(self._pump_idx).daily_ml

    async def async_set_native_value(self, value: float) -> None:
        """Change the daily volume."""
        self._tracker.channel(self._pump_idx).daily_ml = round(float(value), 1)
        await self._async_changed_setting()


class ChihirosPumpHourlyMinute(_PumpScheduleEntity, NumberEntity):
    """Minute of each hour the 24-hour type doses at."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 59
    _attr_native_step = 1
    _attr_icon = "mdi:timer-sand"
    _key = "hourly_minute"
    _label = "hourly minute"

    @property
    def native_value(self) -> int:
        """Return the minute."""
        return self._config.minute

    async def async_set_native_value(self, value: float) -> None:
        """Change the minute."""
        self._config.minute = int(value)
        await self._async_changed_setting()


def _slot_time(index: int) -> type[_PumpScheduleEntity]:
    class _SlotTime(_PumpScheduleEntity, TimeEntity):
        _attr_icon = "mdi:clock-outline"
        _key = f"timer_{index + 1}_time"
        _label = f"time {index + 1}"

        @property
        def native_value(self) -> datetime.time:
            return datetime.time.fromisoformat(self._config.timer[index][0])

        async def async_set_value(self, value: datetime.time) -> None:
            self._config.timer[index][0] = value.strftime("%H:%M")
            await self._async_changed_setting()

    _SlotTime.__name__ = f"ChihirosPumpTimer{index + 1}Time"
    return _SlotTime


def _slot_volume(index: int) -> type[_PumpScheduleEntity]:
    class _SlotVolume(_PumpScheduleEntity, NumberEntity):
        _attr_mode = NumberMode.BOX
        _attr_native_min_value = 0
        _attr_native_max_value = MANUAL_DOSE_VOLUME_MAX_ML
        _attr_native_step = 0.1
        _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
        _attr_icon = "mdi:water-plus-outline"
        _key = f"timer_{index + 1}_ml"
        _label = f"time {index + 1} dose"

        @property
        def native_value(self) -> float:
            return float(self._config.timer[index][1])

        async def async_set_native_value(self, value: float) -> None:
            self._config.timer[index][1] = round(float(value), 1)
            await self._async_changed_setting()

    _SlotVolume.__name__ = f"ChihirosPumpTimer{index + 1}Volume"
    return _SlotVolume


def _window_time(index: int, position: int) -> type[_PumpScheduleEntity]:
    which = ("start", "end")[position]

    class _WindowTime(_PumpScheduleEntity, TimeEntity):
        _attr_icon = "mdi:clock-start" if position == 0 else "mdi:clock-end"
        _key = f"window_{index + 1}_{which}"
        _label = f"window {index + 1} {which}"

        @property
        def native_value(self) -> datetime.time:
            return datetime.time.fromisoformat(self._config.windows[index][position])

        async def async_set_value(self, value: datetime.time) -> None:
            self._config.windows[index][position] = value.strftime("%H:%M")
            await self._async_changed_setting()

    _WindowTime.__name__ = f"ChihirosPumpWindow{index + 1}{which.title()}"
    return _WindowTime


def _window_count(index: int) -> type[_PumpScheduleEntity]:
    class _WindowCount(_PumpScheduleEntity, NumberEntity):
        _attr_mode = NumberMode.BOX
        _attr_native_min_value = 0
        _attr_native_max_value = MAX_DOSES_PER_DAY
        _attr_native_step = 1
        _attr_icon = "mdi:counter"
        _key = f"window_{index + 1}_count"
        _label = f"window {index + 1} doses"

        @property
        def native_value(self) -> int:
            return int(self._config.windows[index][2])

        async def async_set_native_value(self, value: float) -> None:
            self._config.windows[index][2] = int(value)
            await self._async_changed_setting()

    _WindowCount.__name__ = f"ChihirosPumpWindow{index + 1}Count"
    return _WindowCount


_ENTITIES: dict[str, tuple[type[_PumpScheduleEntity], ...]] = {
    "switch": (ChihirosPumpScheduleSwitch,),
    "select": (ChihirosPumpScheduleType, ChihirosPumpScheduleDays),
    "time": (
        ChihirosPumpDoseTime,
        *(_slot_time(index) for index in range(PUMP_TIMER_SLOTS)),
        *(_window_time(index, position) for index in range(PUMP_FREE_WINDOWS) for position in (0, 1)),
    ),
    "number": (
        ChihirosPumpDailyDose,
        ChihirosPumpHourlyMinute,
        *(_slot_volume(index) for index in range(PUMP_TIMER_SLOTS)),
        *(_window_count(index) for index in range(PUMP_FREE_WINDOWS)),
    ),
}


def PUMP_SCHEDULE_ENTITIES(platform: str) -> tuple[type[_PumpScheduleEntity], ...]:  # noqa: N802
    """Return a platform's schedule entity classes per channel."""
    return _ENTITIES.get(platform, ())
