"""Dosing pump container levels, tracked by Home Assistant.

The pump only counts how much each channel has dosed in its lifetime. The
vendor app turns that into a container level by remembering the filled volume
and zeroing the pump's lifetime counter on every refill. Home Assistant instead
remembers where the counter stood at the refill and never resets the pump, so
the pump's own totals and the app keep working unchanged.

A counter that drops (reset from the app, or a pump replaced) is treated as
having restarted from zero, so the container keeps counting down.
"""

from __future__ import annotations

import datetime
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import islice
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.text import TextEntity
from homeassistant.const import UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .coordinator import ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .pump_weekdays import PUMP_DAY_OPTIONS

if TYPE_CHECKING:
    from .dosing import DosingDailyTotals
    from .models import DosingChihirosData

STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_dosing_containers"
SAVE_DELAY = 10
CONTAINER_MAX_ML = 10000
# Days-left estimates need at least this much history since the last refill.
MIN_RATE_PERIOD = datetime.timedelta(days=1)
ATTR_PERCENT = "percent"
ATTR_REFILLED = "refilled"


PUMP_TIMER_SLOTS = 4
PUMP_FREE_WINDOWS = 2
PUMP_SCHEDULE_TYPES = ("single", "auto", "timer", "free")


@dataclass
class PumpScheduleConfig:
    """Schedule settings of one channel beyond the dose time and daily volume."""

    type: str = "single"
    minute: int = 0
    # Timer mode: (time, mL); a slot with 0 mL is unused.
    timer: list[list[Any]] = field(default_factory=lambda: [["08:00", 0.0] for _ in range(PUMP_TIMER_SLOTS)])
    # Free ("custom") mode: (start, end, doses); a window with 0 doses is unused.
    windows: list[list[Any]] = field(default_factory=lambda: [["08:00", "20:00", 0] for _ in range(PUMP_FREE_WINDOWS)])
    days: str = "everyday"

    def as_dict(self) -> dict[str, Any]:
        """Return the stored form."""
        return {
            "type": self.type,
            "minute": self.minute,
            "timer": self.timer,
            "windows": self.windows,
            "days": self.days,
        }

    @classmethod
    def from_dict(cls, data: object) -> PumpScheduleConfig:
        """Load known settings, ignoring anything else."""
        config = cls()
        if not isinstance(data, dict):
            return config
        if data.get("type") in PUMP_SCHEDULE_TYPES:
            config.type = data["type"]
        if data.get("days") in PUMP_DAY_OPTIONS:
            config.days = data["days"]
        minute = data.get("minute")
        config.minute = minute if isinstance(minute, int) and 0 <= minute <= 59 else 0
        config.timer = _load_rows(data.get("timer"), config.timer, (str, float))
        config.windows = _load_rows(data.get("windows"), config.windows, (str, str, int))
        return config


def _load_rows(rows: object, defaults: list[list[Any]], types: tuple[type, ...]) -> list[list[Any]]:
    """Return stored rows of the expected shape, falling back to the defaults row by row."""
    loaded = [list(row) for row in defaults]
    if not isinstance(rows, list):
        return loaded
    for index, row in enumerate(rows[: len(loaded)]):
        if isinstance(row, list) and len(row) == len(types):
            try:
                loaded[index] = [kind(value) for kind, value in zip(types, row, strict=True)]
            except (TypeError, ValueError):
                continue
    return loaded


@dataclass
class _Container:
    """One pump channel's container state."""

    size_ml: float | None = None
    filled_ml: float | None = None
    consumed_ul: int = 0
    estimate_baseline_ul: float = 0.0
    last_counter_ul: int | None = None
    refilled: str | None = None
    liquid: str | None = None

    def observe(self, counter_ul: int) -> bool:
        """Add the dosed volume since the last reading; a lower reading means the counter restarted."""
        if self.last_counter_ul == counter_ul:
            return False
        if self.last_counter_ul is not None:
            restarted = counter_ul < self.last_counter_ul
            self.consumed_ul += counter_ul if restarted else counter_ul - self.last_counter_ul
        self.last_counter_ul = counter_ul
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "size_ml": self.size_ml,
            "filled_ml": self.filled_ml,
            "consumed_ul": self.consumed_ul,
            "estimate_baseline_ul": self.estimate_baseline_ul,
            "last_counter_ul": self.last_counter_ul,
            "refilled": self.refilled,
            "liquid": self.liquid,
        }

    @classmethod
    def from_dict(cls, data: object) -> _Container:
        if not isinstance(data, dict):
            return cls()
        return cls(
            size_ml=_float_or_none(data.get("size_ml")),
            filled_ml=_float_or_none(data.get("filled_ml")),
            consumed_ul=int(data.get("consumed_ul") or 0),
            estimate_baseline_ul=float(data.get("estimate_baseline_ul") or 0),
            last_counter_ul=_int_or_none(data.get("last_counter_ul")),
            refilled=data.get("refilled") if isinstance(data.get("refilled"), str) else None,
            liquid=data.get("liquid") if isinstance(data.get("liquid"), str) else None,
        )


def _float_or_none(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _int_or_none(value: object) -> int | None:
    return int(value) if isinstance(value, int | float) else None


@dataclass
class PumpScheduleDraft:
    """Independently persisted schedule draft."""

    dose_time: str = "09:00"
    daily_ml: float = 1.0
    schedule: PumpScheduleConfig = field(default_factory=PumpScheduleConfig)
    initialized: bool = False
    unsupported: bool = False

    @classmethod
    def from_dict(cls, data: object) -> PumpScheduleDraft:
        """Load a persisted draft, including the former per-container format."""
        if not isinstance(data, dict):
            return cls()
        return cls(
            dose_time=data.get("dose_time", "09:00"),
            daily_ml=_float_or_none(data.get("daily_ml")) or 1.0,
            schedule=PumpScheduleConfig.from_dict(data.get("schedule")),
            initialized=bool(data.get("initialized", False)),
            unsupported=bool(data.get("unsupported", False)),
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialize the draft independently of the container."""
        return {
            "dose_time": self.dose_time,
            "daily_ml": self.daily_ml,
            "schedule": self.schedule.as_dict(),
            "initialized": self.initialized,
            "unsupported": self.unsupported,
        }


class DosingContainerTracker:
    """Persisted container levels of one pump's channels."""

    def __init__(self, hass: HomeAssistant, address: str, totals: DosingDailyTotals) -> None:
        """Create a tracker for the pump's configured channels."""
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{address.lower().replace(':', '_')}", atomic_writes=True
        )
        self._totals = totals
        self._pump_count = totals.pump_count
        self._containers = [_Container() for _ in range(self._pump_count)]
        self._drafts = [PumpScheduleDraft() for _ in range(self._pump_count)]

    @property
    def pump_count(self) -> int:
        """Return the number of tracked channels."""
        return self._pump_count

    async def async_load(self) -> None:
        """Load the stored container levels."""
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return
        channels = stored.get("channels")
        drafts = stored.get("drafts")
        # A smaller configured count hides channels, but must not delete their records.
        if isinstance(channels, list):
            self._containers[: len(channels)] = map(_Container.from_dict, channels)
        if not isinstance(drafts, list):
            drafts = channels  # Older versions stored the draft alongside the container.
        if isinstance(drafts, list):
            self._drafts[: len(drafts)] = map(PumpScheduleDraft.from_dict, drafts)
        await self._async_reconcile_baselines()

    async def _async_reconcile_baselines(self) -> None:
        # A crash can persist a refill before the pre-refill totals write. Repair
        # the baseline before catch-up, which excludes doses preceding the refill.
        changed = False
        for pump_idx in range(self._pump_count):
            container = self._containers[pump_idx]
            saved = self._totals.container_estimated_ul(pump_idx)
            if container.estimate_baseline_ul > saved:
                container.estimate_baseline_ul = saved
                changed = True
        if changed:
            await self.async_flush()

    def _data(self) -> dict[str, Any]:
        return {
            "channels": [container.as_dict() for container in self._containers],
            "drafts": [draft.as_dict() for draft in self._drafts],
        }

    def draft(self, pump_idx: int) -> PumpScheduleDraft:
        """Return the editable draft for one channel."""
        return self._drafts[pump_idx]

    @callback
    def async_reset_draft(self, pump_idx: int) -> None:
        """Forget the local draft after an explicit service replacement or reset."""
        self._drafts[pump_idx] = PumpScheduleDraft()
        self._async_save()

    @callback
    def _async_save(self) -> None:
        self._store.async_delay_save(self._data, SAVE_DELAY)

    async def async_flush(self) -> None:
        """Write pending changes now, e.g. before the entry reloads."""
        await self._store.async_save(self._data())

    @callback
    def async_observe(self, counters_ul: Sequence[int] | None) -> None:
        """Count consumption from the pump's lifetime counters; idempotent for repeated readings."""
        changed = [
            container.observe(counter)
            for container, counter in zip(islice(self._containers, self._pump_count), counters_ul or (), strict=False)
        ]
        if any(changed):
            self._async_save()

    def size_ml(self, pump_idx: int) -> float | None:
        """Return the configured container size."""
        return self._containers[pump_idx].size_ml

    async def async_set_size(self, pump_idx: int, size_ml: float) -> None:
        """Set the container size; a first size also marks the container full."""
        container = self._containers[pump_idx]
        container.size_ml = size_ml
        if container.filled_ml is None:
            self._reset(pump_idx, size_ml)
        await self.async_flush()

    async def async_refill(self, pump_idx: int) -> None:
        """Mark the container as refilled to its configured size."""
        size = self._containers[pump_idx].size_ml
        if size is None:
            raise ValueError("Set the container size first")
        self._reset(pump_idx, size)
        await self.async_flush()

    def uses_estimate(self, pump_idx: int, at: datetime.datetime) -> bool:
        """Use an HA dose only after the refill and before a hardware counter baseline."""
        container = self._containers[pump_idx]
        refilled = self.refilled(pump_idx)
        return container.last_counter_ul is None and refilled is not None and at > refilled

    async def async_set_remaining(self, pump_idx: int, remaining_ml: float) -> None:
        """Set the current content directly, e.g. after a partial refill."""
        container = self._containers[pump_idx]
        self._reset(pump_idx, remaining_ml)
        if remaining_ml >= 1 and (container.size_ml is None or remaining_ml > container.size_ml):
            container.size_ml = remaining_ml
        await self.async_flush()

    def _reset(self, pump_idx: int, filled_ml: float) -> None:
        container = self._containers[pump_idx]
        container.filled_ml = filled_ml
        container.consumed_ul = 0
        container.estimate_baseline_ul = self._totals.container_estimated_ul(pump_idx)
        container.last_counter_ul = None
        container.refilled = dt_util.utcnow().isoformat()

    def _consumed_ul(self, pump_idx: int) -> float:
        container = self._containers[pump_idx]
        estimated_ul = self._totals.container_estimated_ul(pump_idx) - container.estimate_baseline_ul
        return container.consumed_ul + estimated_ul

    def channel(self, pump_idx: int) -> _Container:
        """Return one channel's stored settings."""
        return self._containers[pump_idx]

    @callback
    def async_update_channel(self, pump_idx: int, **changes: Any) -> None:
        """Persist a channel's liquid name or schedule draft."""
        for key, value in changes.items():
            setattr(self._containers[pump_idx], key, value)
        self._async_save()

    def remaining_ml(self, pump_idx: int) -> float | None:
        """Return the remaining content, or ``None`` before a size is set."""
        container = self._containers[pump_idx]
        if container.filled_ml is None:
            return None
        return round(max(0.0, container.filled_ml - self._consumed_ul(pump_idx) / 1000), 1)

    def percent(self, pump_idx: int) -> int | None:
        """Return the remaining content as a percentage of the container size."""
        remaining = self.remaining_ml(pump_idx)
        size = self._containers[pump_idx].size_ml
        if remaining is None or not size:
            return None
        return min(100, round(remaining * 100 / size))

    def refilled(self, pump_idx: int) -> datetime.datetime | None:
        """Return when the container was last refilled or set."""
        refilled = self._containers[pump_idx].refilled
        return dt_util.parse_datetime(refilled) if refilled else None

    def days_left(self, pump_idx: int, planned_daily_ml: float | None = None) -> float | None:
        """Estimate the days left from the planned daily use, else the average use since the last refill."""
        remaining = self.remaining_ml(pump_idx)
        if remaining is not None and planned_daily_ml:
            return round(remaining / planned_daily_ml, 1)
        refilled = self.refilled(pump_idx)
        consumed_ul = self._consumed_ul(pump_idx)
        if remaining is None or refilled is None or consumed_ul <= 0:
            return None
        elapsed = dt_util.utcnow() - refilled
        if elapsed < MIN_RATE_PERIOD:
            return None
        per_day_ml = consumed_ul / 1000 / (elapsed / datetime.timedelta(days=1))
        return round(remaining / per_day_ml, 1)


class ChihirosContainerEntity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Shared naming for one pump channel."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _key = ""
    _row_placeholders: dict[str, str] = {}

    def __init__(self, data: DosingChihirosData, tracker: DosingContainerTracker, pump_idx: int) -> None:
        """Initialize the pump channel entity."""
        super().__init__(data.coordinator)
        self._data = data
        self._tracker = tracker
        self._pump_idx = pump_idx
        pump_number = pump_idx + 1
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, f"dosing_pump_{pump_number}_{self._key}")
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)
        self._attr_translation_placeholders = {"pump": str(pump_number), **self._row_placeholders}

    @property
    def available(self) -> bool:
        """Stay available: the level is Home Assistant's own bookkeeping."""
        return True

    @callback
    def _async_changed(self) -> None:
        self.coordinator.async_update_listeners()


class ChihirosContainerSizeNumber(ChihirosContainerEntity, NumberEntity):
    """Container size; setting the first size also marks the container full."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = CONTAINER_MAX_ML
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_device_class = NumberDeviceClass.VOLUME
    _attr_icon = "mdi:bottle-tonic-outline"
    _attr_entity_category = EntityCategory.CONFIG

    _key = "container_size"
    _attr_translation_key = "pump_container_size"

    @property
    def native_value(self) -> float | None:
        """Return the configured size."""
        return self._tracker.size_ml(self._pump_idx)

    async def async_set_native_value(self, value: float) -> None:
        """Store the size without touching the pump."""
        await self._tracker.async_set_size(self._pump_idx, float(value))
        self._async_changed()


class ChihirosContainerRefilledButton(ChihirosContainerEntity, ButtonEntity):
    """Mark the container as refilled to its configured size."""

    _attr_icon = "mdi:cup-water"

    _key = "container_refilled"
    _attr_translation_key = "pump_container_refilled"

    async def async_press(self) -> None:
        """Start counting down from the full container."""
        try:
            await self._tracker.async_refill(self._pump_idx)
        except ValueError as ex:
            raise HomeAssistantError(f"{self.name}: {ex}") from ex
        self._async_changed()


class ChihirosContainerRemainingNumber(ChihirosContainerEntity, NumberEntity):
    """Remaining container content; counts down with doses and can be set by hand."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = CONTAINER_MAX_ML
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_device_class = NumberDeviceClass.VOLUME_STORAGE
    _attr_icon = "mdi:bottle-tonic"

    _key = "container_remaining"
    _attr_translation_key = "pump_container_remaining"

    @property
    def native_value(self) -> float | None:
        """Return the remaining content after counting the latest doses."""
        return self._tracker.remaining_ml(self._pump_idx)

    async def async_set_native_value(self, value: float) -> None:
        """Set the current content by hand, e.g. after a partial refill."""
        await self._tracker.async_set_remaining(self._pump_idx, float(value))
        self._async_changed()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the level in percent and when it was last refilled."""
        refilled = self._tracker.refilled(self._pump_idx)
        return {
            ATTR_PERCENT: self._tracker.percent(self._pump_idx),
            ATTR_REFILLED: refilled.isoformat() if refilled else None,
        }


class ChihirosContainerDaysLeftSensor(ChihirosContainerEntity, SensorEntity):
    """How many days the container lasts at the planned or observed rate."""

    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:calendar-clock"

    _key = "container_days_left"
    _attr_translation_key = "pump_container_lasts"

    @property
    def native_value(self) -> float | None:
        """Return the estimate once a planned or observed rate is known."""
        from .dose_estimate import planned_daily_ml

        record = self._data.dosing_programming.channels.get(self._pump_idx, {})
        return self._tracker.days_left(self._pump_idx, planned_daily_ml(record))


def container_entities(data: object, platform: str) -> list[Any]:
    """Build one platform's pump channel entities for a dosing pump entry."""
    tracker = getattr(data, "containers", None)
    if tracker is None:
        return []
    from .pump_schedule import PUMP_SCHEDULE_ENTITIES  # noqa: PLC0415 - the schedule entities build on this module

    classes = (*PUMP_CHANNEL_ENTITIES.get(platform, ()), *PUMP_SCHEDULE_ENTITIES(platform))
    return [
        entity_class(cast("DosingChihirosData", data), tracker, pump_idx)
        for pump_idx in range(tracker.pump_count)
        for entity_class in classes
    ]


class ChihirosPumpLiquidText(ChihirosContainerEntity, TextEntity):
    """Name of the liquid in this pump channel's container.

    Named plain ``Pump N`` so it sorts first among the channel's entities and
    the row reads ``Pump 1  P. Carbo``.
    """

    _attr_icon = "mdi:flask-outline"
    _attr_native_max = 40
    _key = "liquid"
    _attr_translation_key = "pump_liquid"

    @property
    def native_value(self) -> str:
        """Return the liquid name."""
        return self._tracker.channel(self._pump_idx).liquid or ""

    async def async_set_value(self, value: str) -> None:
        """Store the liquid name; the channel's entity names follow it."""
        self._tracker.async_update_channel(self._pump_idx, liquid=value.strip() or None)
        self._async_changed()


PUMP_CHANNEL_ENTITIES: dict[str, tuple[type[ChihirosContainerEntity], ...]] = {
    "number": (ChihirosContainerSizeNumber, ChihirosContainerRemainingNumber),
    "button": (ChihirosContainerRefilledButton,),
    "sensor": (ChihirosContainerDaysLeftSensor,),
    "text": (ChihirosPumpLiquidText,),
}
