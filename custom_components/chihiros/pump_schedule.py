"""Pump channel schedules: an on/off switch and the app's four schedule types per channel.

Edits are local drafts until saved. Turning a channel on only resumes its
accepted schedule. Writes use the shared programming path, so they are
recorded and mirrored to linked stirrers.

Schedule types, as in the app (``dosing_mode_*``):

* single: one dose of the daily volume at the dose time
* auto (24 hours): the daily volume split into 24 hourly doses at a fixed minute
* timer: up to four times, each with its own volume
* free ("custom"): windows with a dose count; the pump spreads the daily volume
"""

from __future__ import annotations

import datetime
from operator import itemgetter
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.const import UnitOfVolume
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from .const import DOMAIN
from .container import (
    PUMP_FREE_WINDOWS,
    PUMP_SCHEDULE_TYPES,
    PUMP_TIMER_SLOTS,
    ChihirosContainerEntity,
    PumpScheduleConfig,
    PumpScheduleDraft,
)
from .dose_history import effective_monday_first_frequency
from .dosing import serialize_points
from .master_slave_services import SERVICE_SET_CHANNEL_ACTIVE, async_apply_dosing_draft, build_work_points
from .pump_weekdays import PUMP_DAY_OPTIONS
from .service_utils import frequency_from_service_data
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
    if round(daily_ml * 10) < 2 * 24:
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
    if round(daily_ml * 10) < 2 * total:
        raise HomeAssistantError(f"A dose must be at least {MIN_DOSE_ML} mL; raise the daily volume or lower the count")
    return points, daily_ml


_BUILDERS = {"single": _single, "auto": _hourly, "timer": _timer, "free": _free}


def schedule_service_data(config: PumpScheduleConfig, dose_time: str, daily_ml: float) -> dict[str, Any]:
    """Return ``set_dosing_schedule`` data for a channel's settings, or raise when they are invalid."""
    points, total = _BUILDERS[config.type](config, dose_time, daily_ml)
    return {"mode": config.type, "points": points, "daily_ml": total, "weekdays": PUMP_DAY_OPTIONS[config.days].days}


_DAYS_BY_FREQUENCY = {
    frequency_from_service_data({"weekdays": option.days}): name for name, option in PUMP_DAY_OPTIONS.items()
}


def _needs_monday_first_migration(record: dict[str, Any], legacy_pump: bool) -> bool:
    return (
        legacy_pump
        and record.get("frequency_sunday_first") is True
        and record.get("monday_first_settings_written") is not True
    )


def _seed_draft(draft: PumpScheduleDraft, record: dict[str, Any], *, legacy_pump: bool = False) -> None:
    """Import representable accepted programs without dropping service-only data."""
    draft.initialized = True
    mode = record.get("mode")
    points = record.get("points", [])
    days = _DAYS_BY_FREQUENCY.get(effective_monday_first_frequency(record, legacy_pump))
    if mode not in PUMP_SCHEDULE_TYPES or not points or days is None or record.get("dose_per_day_ml") is None:
        draft.unsupported = True
        return
    draft.schedule.type = mode
    draft.schedule.days = days
    draft.daily_ml = record["dose_per_day_ml"]
    try:
        _seed_work_points(draft, points)
        built = schedule_service_data(draft.schedule, draft.dose_time, draft.daily_ml)
        rebuilt = serialize_points(build_work_points(mode, built["points"]))
    except (HomeAssistantError, ValueError):
        draft.unsupported = True
        return
    order = itemgetter("start_hour", "start_minute")
    draft.unsupported = sorted(points, key=order) != sorted(rebuilt, key=order) or built["daily_ml"] != draft.daily_ml


def _seed_work_points(draft: PumpScheduleDraft, points: list[dict[str, Any]]) -> None:
    config = draft.schedule
    starts = [f"{point['start_hour']:02d}:{point['start_minute']:02d}" for point in points]
    if config.type == "single" and len(points) == 1:
        draft.dose_time = starts[0]
    elif config.type == "auto" and len(points) == 1:
        config.minute = points[0]["start_minute"]
    elif config.type == "timer" and len(points) <= PUMP_TIMER_SLOTS:
        config.timer[: len(points)] = [[start, point["volume_ml"]] for start, point in zip(starts, points, strict=True)]
    elif config.type == "free" and len(points) <= PUMP_FREE_WINDOWS:
        config.windows[: len(points)] = [
            _decode_window(start, point) for start, point in zip(starts, points, strict=True)
        ]
    else:
        raise ValueError("Too many work points for the editor")


def _decode_window(start: str, point: dict[str, Any]) -> list[Any]:
    end = _minutes(start) + point["duration_minutes"]
    if end >= 24 * 60:
        raise ValueError("The schedule extends past midnight")
    return [start, f"{end // 60:02d}:{end % 60:02d}", point["number"]]


class _PumpScheduleEntity(ChihirosContainerEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def _config(self) -> PumpScheduleConfig:
        return self._draft.schedule

    @property
    def _legacy_pump(self) -> bool:
        return self._data.dosing_programming.history.legacy_pump

    @property
    def _draft(self) -> PumpScheduleDraft:
        draft = self._tracker.draft(self._pump_idx)
        record = self._record()
        if not draft.initialized and record.get("mode"):
            _seed_draft(draft, record, legacy_pump=self._legacy_pump)
            self._tracker.async_update_channel(self._pump_idx)
        return draft

    def _record(self) -> dict[str, Any]:
        return self._data.dosing_programming.channel_record(self._pump_idx)

    async def _async_write(self) -> None:
        channel = self._draft
        if channel.unsupported:
            raise HomeAssistantError("The recorded schedule cannot be edited here; use set_dosing_schedule")
        data = schedule_service_data(channel.schedule, channel.dose_time, channel.daily_ml)
        await async_apply_dosing_draft(self.hass, self._data, self._pump_idx, data)

    async def _async_changed_setting(self) -> None:
        """Persist the draft without changing the pump."""
        self._draft.initialized = True
        self._tracker.async_update_channel(self._pump_idx)
        self._async_changed()


def _draft_dirty(draft: PumpScheduleDraft, record: dict[str, Any], *, legacy_pump: bool = False) -> bool:
    if _needs_monday_first_migration(record, legacy_pump):
        return True
    if draft.unsupported:
        return False
    if not record.get("mode"):
        return draft.initialized
    try:
        built = schedule_service_data(draft.schedule, draft.dose_time, draft.daily_ml)
        points = serialize_points(build_work_points(built["mode"], built["points"]))
    except (HomeAssistantError, ValueError):
        return True
    order = itemgetter("start_hour", "start_minute")
    return (
        built["mode"] != record.get("mode")
        or built["daily_ml"] != record.get("dose_per_day_ml")
        or frequency_from_service_data(built) != effective_monday_first_frequency(record, legacy_pump)
        or sorted(points, key=order) != sorted(record.get("points", []), key=order)
    )


def _schedule_cache_key(draft: PumpScheduleDraft, record: dict[str, Any]) -> tuple[Any, ...]:
    config = draft.schedule
    return (
        draft.initialized,
        draft.unsupported,
        draft.dose_time,
        draft.daily_ml,
        config.type,
        config.days,
        config.minute,
        tuple(map(tuple, config.timer)),
        tuple(map(tuple, config.windows)),
        record.get("mode"),
        record.get("frequency"),
        record.get("frequency_sunday_first"),
        record.get("monday_first_settings_written"),
        record.get("dose_per_day_ml"),
        tuple(tuple(point.items()) for point in record.get("points", ())),
    )


class ChihirosPumpScheduleSwitch(_PumpScheduleEntity, SwitchEntity):
    """Run this channel's schedule, or stop scheduled dosing."""

    _attr_entity_category = None
    _attr_icon = "mdi:calendar-clock"
    _key = "schedule"
    _attr_translation_key = "pump_schedule"

    @property
    def is_on(self) -> bool | None:
        """Show off until a schedule has been enabled through HA."""
        return self._record().get("active", False)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Describe the accepted schedule and local draft without modifying either."""
        record = self._record()
        draft = self._tracker.draft(self._pump_idx)
        key = _schedule_cache_key(draft, record)
        if getattr(self, "_schedule_key", None) != key:
            legacy_pump = self._legacy_pump
            accepted = PumpScheduleDraft()
            if record.get("mode"):
                _seed_draft(accepted, record, legacy_pump=legacy_pump)
            current = draft if draft.initialized else accepted
            saved = None
            if record.get("mode"):
                saved = {
                    "type": record["mode"],
                    "days": _DAYS_BY_FREQUENCY.get(effective_monday_first_frequency(record, legacy_pump)),
                    "daily_ml": record.get("dose_per_day_ml"),
                    "points": [point.copy() for point in record.get("points", [])],
                }
            self._schedule_attributes = {
                "schedule_type": record.get("mode"),
                "schedule_dirty": _draft_dirty(current, record, legacy_pump=legacy_pump),
                "schedule_editable": not accepted.unsupported,
                "saved_schedule": saved,
            }
            self._schedule_key = key
        programming = self._data.dosing_programming
        return {
            **self._schedule_attributes,
            "compensate": bool(record.get("compensate", False)),
            "dose_delay": bool(programming.device_settings.get("dose_delay", False)) if programming else False,
            "volume_alert": programming.volume_alert(self._pump_idx) if programming else True,
            "last_sent_color": programming.channel_color(self._pump_idx) if programming else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Resume an accepted schedule without programming a draft."""
        if not self._record().get("mode"):
            raise HomeAssistantError("Save the pump schedule before turning it on")
        await self._async_set_active(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Deactivate without validating or writing the draft."""
        await self._async_set_active(False)

    async def _async_set_active(self, active: bool) -> None:
        await self.hass.services.async_call(
            DOMAIN,
            SERVICE_SET_CHANNEL_ACTIVE,
            {
                "address": self._data.coordinator.address,
                "channel": self._pump_idx + 1,
                "enable": active,
                "compensate": self._record().get("compensate", False),
            },
            blocking=True,
        )
        self._async_changed()


class ChihirosPumpScheduleSave(_PumpScheduleEntity, ButtonEntity):
    """Apply the draft to the pump."""

    _attr_icon = "mdi:content-save"
    _key = "schedule_save"
    _attr_translation_key = "pump_schedule_save"

    async def async_press(self) -> None:
        """Apply changes while leaving the channel active or paused."""
        await self._async_write()


class _PumpSelect(_PumpScheduleEntity, SelectEntity):
    _field = ""

    @property
    def current_option(self) -> str:
        """Return the setting."""
        return getattr(self._config, self._field)

    async def async_select_option(self, option: str) -> None:
        """Change the setting."""
        setattr(self._config, self._field, option)
        if self._field == "type":
            self._draft.unsupported = False
        await self._async_changed_setting()


class ChihirosPumpScheduleType(_PumpSelect):
    """Schedule type of the channel; every type's settings stay enabled and keep their values."""

    _attr_icon = "mdi:format-list-bulleted-type"
    _attr_options = list(PUMP_SCHEDULE_TYPES)
    _key = "schedule_type"
    _attr_translation_key = "pump_schedule_type"
    _field = "type"


class ChihirosPumpScheduleDays(_PumpSelect):
    """Days the schedule runs."""

    _attr_icon = "mdi:calendar-week"
    _attr_options = list(PUMP_DAY_OPTIONS)
    _key = "schedule_days"
    _attr_translation_key = "pump_schedule_days"
    _field = "days"


class ChihirosPumpDoseTime(_PumpScheduleEntity, TimeEntity):
    """Time of the single daily dose."""

    _attr_icon = "mdi:clock-outline"
    _key = "dose_time"
    _attr_translation_key = "pump_dose_time"

    @property
    def native_value(self) -> datetime.time:
        """Return the dose time."""
        return datetime.time.fromisoformat(self._draft.dose_time)

    async def async_set_value(self, value: datetime.time) -> None:
        """Change the dose time."""
        self._draft.dose_time = value.strftime("%H:%M")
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
    _attr_translation_key = "pump_daily_dose"

    @property
    def native_value(self) -> float:
        """Return the daily volume."""
        return self._draft.daily_ml

    async def async_set_native_value(self, value: float) -> None:
        """Change the daily volume."""
        self._draft.daily_ml = round(float(value), 1)
        await self._async_changed_setting()


class ChihirosPumpHourlyMinute(_PumpScheduleEntity, NumberEntity):
    """Minute of each hour the 24-hour type doses at."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 59
    _attr_native_step = 1
    _attr_icon = "mdi:timer-sand"
    _key = "hourly_minute"
    _attr_translation_key = "pump_hourly_minute"

    @property
    def native_value(self) -> int:
        """Return the minute."""
        return self._config.minute

    async def async_set_native_value(self, value: float) -> None:
        """Change the minute."""
        self._config.minute = int(value)
        await self._async_changed_setting()


class ChihirosPumpTimerTime(_PumpScheduleEntity, TimeEntity):
    """Time of one timer slot."""

    _attr_icon = "mdi:clock-outline"
    _attr_translation_key = "pump_timer_time"

    def __init__(self, data: Any, tracker: Any, pump_idx: int, index: int) -> None:
        """Initialize the indexed schedule control."""
        self._index = index
        self._key = f"timer_{index + 1}_time"
        self._row_placeholders = {"slot": str(index + 1)}
        super().__init__(data, tracker, pump_idx)

    @property
    def native_value(self) -> datetime.time:
        """Return the timer slot time."""
        return datetime.time.fromisoformat(self._config.timer[self._index][0])

    async def async_set_value(self, value: datetime.time) -> None:
        """Update the timer slot time."""
        self._config.timer[self._index][0] = value.strftime("%H:%M")
        await self._async_changed_setting()


class ChihirosPumpTimerVolume(_PumpScheduleEntity, NumberEntity):
    """Volume of one timer slot."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = MANUAL_DOSE_VOLUME_MAX_ML
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_icon = "mdi:water-plus-outline"
    _attr_translation_key = "pump_timer_volume"

    def __init__(self, data: Any, tracker: Any, pump_idx: int, index: int) -> None:
        """Initialize the indexed schedule control."""
        self._index = index
        self._key = f"timer_{index + 1}_ml"
        self._row_placeholders = {"slot": str(index + 1)}
        super().__init__(data, tracker, pump_idx)

    @property
    def native_value(self) -> float:
        """Return the timer slot volume."""
        return float(self._config.timer[self._index][1])

    async def async_set_native_value(self, value: float) -> None:
        """Update the timer slot volume."""
        self._config.timer[self._index][1] = round(float(value), 1)
        await self._async_changed_setting()


class ChihirosPumpWindowTime(_PumpScheduleEntity, TimeEntity):
    """Start or end of one free-mode window."""

    def __init__(self, data: Any, tracker: Any, pump_idx: int, index: int, position: int) -> None:
        """Initialize the indexed window boundary."""
        self._index = index
        self._position = position
        which = ("start", "end")[position]
        self._key = f"window_{index + 1}_{which}"
        self._attr_icon = "mdi:clock-start" if position == 0 else "mdi:clock-end"
        self._attr_translation_key = f"pump_window_{which}"
        self._row_placeholders = {"window": str(index + 1)}
        super().__init__(data, tracker, pump_idx)

    @property
    def native_value(self) -> datetime.time:
        """Return the window boundary."""
        return datetime.time.fromisoformat(self._config.windows[self._index][self._position])

    async def async_set_value(self, value: datetime.time) -> None:
        """Update the window boundary."""
        self._config.windows[self._index][self._position] = value.strftime("%H:%M")
        await self._async_changed_setting()


class ChihirosPumpWindowCount(_PumpScheduleEntity, NumberEntity):
    """Dose count of one free-mode window."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_DOSES_PER_DAY
    _attr_native_step = 1
    _attr_icon = "mdi:counter"
    _attr_translation_key = "pump_window_count"

    def __init__(self, data: Any, tracker: Any, pump_idx: int, index: int) -> None:
        """Initialize the indexed schedule control."""
        self._index = index
        self._key = f"window_{index + 1}_count"
        self._row_placeholders = {"window": str(index + 1)}
        super().__init__(data, tracker, pump_idx)

    @property
    def native_value(self) -> int:
        """Return the window dose count."""
        return int(self._config.windows[self._index][2])

    async def async_set_native_value(self, value: float) -> None:
        """Update the window dose count."""
        self._config.windows[self._index][2] = int(value)
        await self._async_changed_setting()


_ENTITIES: dict[str, tuple[type[_PumpScheduleEntity], ...]] = {
    "switch": (ChihirosPumpScheduleSwitch,),
    "button": (ChihirosPumpScheduleSave,),
    "select": (ChihirosPumpScheduleType, ChihirosPumpScheduleDays),
    "time": (ChihirosPumpDoseTime,),
    "number": (ChihirosPumpDailyDose, ChihirosPumpHourlyMinute),
}


def pump_schedule_entities(data: Any, tracker: Any, platform: str) -> list[_PumpScheduleEntity]:
    """Build the schedule entities for each configured pump channel."""
    entities: list[_PumpScheduleEntity] = []
    for pump_idx in range(tracker.pump_count):
        entities.extend(cls(data, tracker, pump_idx) for cls in _ENTITIES.get(platform, ()))
        if platform == "time":
            entities.extend(ChihirosPumpTimerTime(data, tracker, pump_idx, i) for i in range(PUMP_TIMER_SLOTS))
            entities.extend(
                ChihirosPumpWindowTime(data, tracker, pump_idx, i, position)
                for i in range(PUMP_FREE_WINDOWS)
                for position in (0, 1)
            )
        elif platform == "number":
            entities.extend(ChihirosPumpTimerVolume(data, tracker, pump_idx, i) for i in range(PUMP_TIMER_SLOTS))
            entities.extend(ChihirosPumpWindowCount(data, tracker, pump_idx, i) for i in range(PUMP_FREE_WINDOWS))
    return entities
