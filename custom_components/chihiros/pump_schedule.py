"""Pump channel schedule switch exposing the accepted schedule metadata.

Schedules are edited locally in the Chihiros card (or via
``chihiros.set_dosing_schedule``) and mirrored to linked stirrers through the
shared programming path. Turning a channel on only resumes its accepted
schedule.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .container import ChihirosContainerEntity
from .dose_history import effective_monday_first_frequency
from .master_slave_services import SERVICE_SET_CHANNEL_ACTIVE, saved_dosing_schedule

# The app's limits (``dosing_warning_*``): at least 0.2 mL per dose, at most 24 doses a day,
# windows of at least 30 minutes.
MIN_DOSE_ML = 0.2
MAX_DOSES_PER_DAY = 24
MIN_WINDOW_MINUTES = 30
PUMP_TIMER_SLOTS = 4
PUMP_FREE_WINDOWS = 2
PUMP_SCHEDULE_TYPES = ("single", "auto", "timer", "free")


def _editable_single(points: list[dict[str, Any]], daily_ml: float) -> bool:
    return len(points) == 1 and daily_ml >= MIN_DOSE_ML and points[0].get("volume_ml") == daily_ml


def _editable_auto(points: list[dict[str, Any]], daily_ml: float) -> bool:
    return (
        len(points) == 1
        and round(daily_ml * 10) >= 2 * 24
        and points[0].get("start_hour") == 0
        and points[0].get("volume_ml") == (round(daily_ml * 1000) // 100 // 24) / 10
    )


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _editable_timer(points: list[dict[str, Any]], daily_ml: float) -> bool:
    if len(points) > PUMP_TIMER_SLOTS:
        return False
    volumes = [point.get("volume_ml") for point in points]
    if any(not _is_number(volume) or volume < MIN_DOSE_ML for volume in volumes):
        return False
    times = {(point.get("start_hour"), point.get("start_minute")) for point in points}
    return len(times) == len(points) and round(sum(volumes), 1) == round(daily_ml, 1)


def _editable_free(points: list[dict[str, Any]], daily_ml: float) -> bool:
    if len(points) > PUMP_FREE_WINDOWS:
        return False
    total = 0
    for point in points:
        count = point.get("number")
        duration = point.get("duration_minutes")
        start_hour = point.get("start_hour")
        start_minute = point.get("start_minute")
        if (
            not _is_int(count)
            or count < 1
            or not _is_int(duration)
            or duration < MIN_WINDOW_MINUTES
            or not _is_int(start_hour)
            or not _is_int(start_minute)
            or start_hour * 60 + start_minute + duration >= 24 * 60
        ):
            return False
        total += count
    return total <= MAX_DOSES_PER_DAY and round(daily_ml * 10) >= 2 * total


_EDITABLE_CHECKERS = {
    "single": _editable_single,
    "auto": _editable_auto,
    "timer": _editable_timer,
    "free": _editable_free,
}


def _is_schedule_editable(record: dict[str, Any], frequency: int | None) -> bool:
    """Return whether a recorded program fits the card's 4-mode, 7-day editor."""
    mode = record.get("mode")
    points = record.get("points", [])
    daily_ml = record.get("dose_per_day_ml")
    if (
        mode not in PUMP_SCHEDULE_TYPES
        or not points
        or frequency is None
        or not (1 <= frequency <= 127)
        or not _is_number(daily_ml)
    ):
        return False
    return _EDITABLE_CHECKERS[mode](points, float(daily_ml))


class ChihirosPumpScheduleSwitch(ChihirosContainerEntity, SwitchEntity):
    """Run this channel's schedule, or stop scheduled dosing."""

    _attr_entity_category = None
    _attr_icon = "mdi:calendar-clock"
    _key = "schedule"
    _attr_translation_key = "pump_schedule"

    def _record(self) -> dict[str, Any]:
        return self._data.dosing_programming.channel_record(self._pump_idx)

    @property
    def is_on(self) -> bool | None:
        """Show the last known activation, or unknown after a failed programming write."""
        return self._record().get("active", False)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the accepted schedule and channel preferences for the card."""
        record = self._record()
        legacy_pump = self._data.dosing_programming.history.legacy_pump
        frequency = effective_monday_first_frequency(record, legacy_pump)
        mode = record.get("mode")
        saved = saved_dosing_schedule(record, legacy_pump)
        programming = self._data.dosing_programming
        return {
            "schedule_type": mode,
            "schedule_editable": _is_schedule_editable(record, frequency) if mode else True,
            "saved_schedule": saved,
            "active": record.get("active"),
            "programming_uncertain": record.get("programming_uncertain", False),
            "interruption_count": record.get("interruption_count", 0),
            "compensate": record.get("compensate"),
            "dose_delay": programming.device_settings.get("dose_delay") if programming else None,
            "volume_alert": programming.volume_alert(self._pump_idx) if programming else True,
            "last_sent_color": programming.channel_color(self._pump_idx) if programming else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Resume an accepted schedule."""
        if not self._record().get("mode"):
            raise HomeAssistantError("Save the pump schedule before turning it on")
        await self._async_set_active(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Deactivate the channel schedule."""
        await self._async_set_active(False)

    async def _async_set_active(self, active: bool) -> None:
        await self.hass.services.async_call(
            DOMAIN,
            SERVICE_SET_CHANNEL_ACTIVE,
            {
                "address": self._data.coordinator.address,
                "channel": self._pump_idx + 1,
                "enable": active,
            },
            blocking=True,
        )
        self._async_changed()


def pump_schedule_entities(data: Any, tracker: Any, platform: str) -> list[ChihirosPumpScheduleSwitch]:
    """Build the schedule switches for each configured pump channel."""
    if platform != "switch":
        return []
    return [ChihirosPumpScheduleSwitch(data, tracker, pump_idx) for pump_idx in range(tracker.pump_count)]
