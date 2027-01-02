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
import math
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.text import TextEntity
from homeassistant.const import UnitOfTime, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .entity import ChihirosCoordinatorEntity

if TYPE_CHECKING:
    from .dosing import DosingDailyTotals
    from .models import DosingChihirosData

STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_dosing_containers"
CONTAINER_MAX_ML = 10000
# Days-left estimates need at least this much history since the last refill.
MIN_RATE_PERIOD = datetime.timedelta(days=1)
ATTR_PERCENT = "percent"
ATTR_REFILLED = "refilled"


@dataclass
class _Container:
    """One pump channel's container state."""

    size_ml: float | None = None
    filled_ml: float | None = None
    consumed_ul: float = 0.0
    last_counter_ul: int | None = None
    refilled: str | None = None
    liquid: str | None = None
    refilled_dt: datetime.datetime | None = None

    def __post_init__(self) -> None:
        """Parse persisted refill timestamp once so hot paths avoid reparsing ISO strings."""
        if self.refilled is not None and self.refilled_dt is None:
            self.refilled_dt = dt_util.parse_datetime(self.refilled)
            self.refilled = self.refilled_dt.isoformat() if self.refilled_dt is not None else None

    def observe(self, counter_ul: int) -> bool:
        """Add the dosed volume since the last reading; a lower reading means the counter restarted."""
        if self.size_ml is None or self.last_counter_ul == counter_ul:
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
            "last_counter_ul": self.last_counter_ul,
            "refilled": self.refilled,
            "liquid": self.liquid,
        }

    @classmethod
    def from_dict(cls, data: object, estimated_ul: float = 0.0) -> _Container:
        if not isinstance(data, dict):
            return cls()
        # Fold the former split-store estimate into consumption once on upgrade.
        baseline = _float_or_none(data.get("estimate_baseline_ul")) or 0.0
        consumed = _float_or_none(data.get("consumed_ul")) or 0.0
        extra = max(0.0, estimated_ul - baseline)
        return cls(
            size_ml=_float_or_none(data.get("size_ml")),
            filled_ml=_float_or_none(data.get("filled_ml")),
            consumed_ul=consumed + extra,
            last_counter_ul=_int_or_none(data.get("last_counter_ul")),
            refilled=data.get("refilled") if isinstance(data.get("refilled"), str) else None,
            liquid=data.get("liquid") if isinstance(data.get("liquid"), str) else None,
        )


def _float_or_none(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float) and math.isfinite(value):
        return float(value)
    return None


def _int_or_none(value: object) -> int | None:
    number = _float_or_none(value)
    return int(number) if number is not None else None


def legacy_dosing_containers_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the legacy per-address dosing containers store."""
    return Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}_{address.lower().replace(':', '_')}")


class DosingContainerTracker:
    """Persisted container levels of one pump's channels."""

    def __init__(self, totals: DosingDailyTotals) -> None:
        """Create a tracker for the pump's configured channels."""
        self._totals = totals
        self._pump_count = totals.pump_count
        self._containers = [_Container() for _ in range(self._pump_count)]

    @property
    def pump_count(self) -> int:
        """Return the number of tracked channels."""
        return self._pump_count

    async def async_load(self, totals: dict[str, Any]) -> None:
        """Load container levels, importing the old separate store on upgrade."""
        stored = totals.get("containers")
        if stored is None:
            stored = await legacy_dosing_containers_store(self._totals.hass, self._totals.address).async_load()
        if not isinstance(stored, dict):
            return
        channels = stored.get("channels")
        # A smaller configured count hides channels, but must not delete their records.
        if isinstance(channels, list):
            raw_estimates = totals.get("container_estimated_ul")
            estimates = raw_estimates if isinstance(raw_estimates, list) else []
            self._containers[: len(channels)] = [
                _Container.from_dict(channel, (_float_or_none(estimates[i]) or 0.0) if i < len(estimates) else 0.0)
                for i, channel in enumerate(channels)
            ]

    def as_dict(self) -> dict[str, Any]:
        """Serialize levels alongside the dose checkpoint."""
        return {"channels": [container.as_dict() for container in self._containers]}

    def channel_signal(self, pump_idx: int) -> str:
        """Return the dispatcher signal for one channel's container state."""
        return f"chihiros_container_{self._totals.address.lower()}_{pump_idx}"

    @callback
    def async_observe(self, counters_ul: Sequence[int] | None) -> None:
        """Count consumption from the pump's lifetime counters; idempotent for repeated readings."""
        changed_channels: list[int] = []
        for idx, (container, counter) in enumerate(
            zip(islice(self._containers, self._pump_count), counters_ul or (), strict=False)
        ):
            if container.observe(counter):
                changed_channels.append(idx)
        if changed_channels:
            self._totals.async_delay_save()
            for idx in changed_channels:
                async_dispatcher_send(self._totals.hass, self.channel_signal(idx))

    def size_ml(self, pump_idx: int) -> float | None:
        """Return the configured container size."""
        return self._containers[pump_idx].size_ml

    async def async_set_size(self, pump_idx: int, size_ml: float) -> None:
        """Set the container size; a first size also marks the container full."""
        if not math.isfinite(size_ml):
            raise ValueError("Container size must be finite")
        container = self._containers[pump_idx]
        container.size_ml = size_ml
        if container.filled_ml is None:
            self._reset(pump_idx, size_ml)
        await self._totals.async_save()

    async def async_refill(self, pump_idx: int) -> None:
        """Mark the container as refilled to its configured size."""
        size = self._containers[pump_idx].size_ml
        if size is None:
            raise ValueError("Set the container size first")
        self._reset(pump_idx, size)
        await self._totals.async_save()

    def count_dose(self, pump_idx: int, at: datetime.datetime, volume_ml: float) -> bool:
        """Count an HA dose only after refill and before a hardware baseline."""
        container = self._containers[pump_idx]
        refilled = self.refilled(pump_idx)
        if container.last_counter_ul is not None or refilled is None or at <= refilled:
            return False
        container.consumed_ul += volume_ml * 1000
        return True

    async def async_set_remaining(self, pump_idx: int, remaining_ml: float) -> None:
        """Set the current content directly, e.g. after a partial refill."""
        if not math.isfinite(remaining_ml):
            raise ValueError("Remaining volume must be finite")
        container = self._containers[pump_idx]
        self._reset(pump_idx, remaining_ml)
        if remaining_ml >= 1 and (container.size_ml is None or remaining_ml > container.size_ml):
            container.size_ml = remaining_ml
        await self._totals.async_save()

    def _reset(self, pump_idx: int, filled_ml: float) -> None:
        container = self._containers[pump_idx]
        container.filled_ml = filled_ml
        container.consumed_ul = 0
        container.last_counter_ul = None
        now = dt_util.utcnow()
        container.refilled_dt = now
        container.refilled = now.isoformat()

    def channel(self, pump_idx: int) -> _Container:
        """Return one channel's stored settings."""
        return self._containers[pump_idx]

    @callback
    def async_update_channel(self, pump_idx: int, **changes: Any) -> None:
        """Persist a channel's liquid name."""
        for key, value in changes.items():
            setattr(self._containers[pump_idx], key, value)
        self._totals.async_delay_save()

    def remaining_ml(self, pump_idx: int) -> float | None:
        """Return the remaining content, or ``None`` before a size is set."""
        container = self._containers[pump_idx]
        if container.filled_ml is None:
            return None
        return round(max(0.0, container.filled_ml - container.consumed_ul / 1000), 1)

    def percent(self, pump_idx: int) -> int | None:
        """Return the remaining content as a percentage of the container size."""
        remaining = self.remaining_ml(pump_idx)
        size = self._containers[pump_idx].size_ml
        if remaining is None or not size:
            return None
        return min(100, round(remaining * 100 / size))

    def refilled(self, pump_idx: int) -> datetime.datetime | None:
        """Return when the container was last refilled or set."""
        return self._containers[pump_idx].refilled_dt

    def days_left(self, pump_idx: int, planned_daily_ml: float | None = None) -> float | None:
        """Estimate the days left from the planned daily use, else the average use since the last refill."""
        remaining = self.remaining_ml(pump_idx)
        if remaining is None:
            return None
        if remaining <= 0:
            return 0.0
        if planned_daily_ml:
            return round(remaining / planned_daily_ml, 1)
        return self._observed_days_left(pump_idx, remaining)

    def _observed_days_left(self, pump_idx: int, remaining: float) -> float | None:
        refilled = self.refilled(pump_idx)
        consumed_ul = self._containers[pump_idx].consumed_ul
        if refilled is None or consumed_ul <= 0:
            return None
        elapsed = dt_util.utcnow() - refilled
        if elapsed < MIN_RATE_PERIOD:
            return None
        per_day_ml = consumed_ul / 1000 / (elapsed / datetime.timedelta(days=1))
        return round(remaining / per_day_ml, 1)


class ChihirosContainerEntity(ChihirosCoordinatorEntity):
    """Shared naming for one pump channel."""

    _key = ""
    _tracks_totals = False
    _tracks_container = True

    def __init__(self, data: DosingChihirosData, tracker: DosingContainerTracker, pump_idx: int) -> None:
        """Initialize the pump channel entity."""
        pump_number = pump_idx + 1
        super().__init__(data, f"dosing_pump_{pump_number}_{self._key}")
        self._data = data
        self._tracker = tracker
        self._pump_idx = pump_idx
        self._attr_translation_placeholders = {"pump": str(pump_number)}

    async def async_added_to_hass(self) -> None:
        """Subscribe only to the channel signals that can affect this entity."""
        await super().async_added_to_hass()
        if self._tracks_container:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass, self._tracker.channel_signal(self._pump_idx), self.async_write_ha_state
                )
            )
        if self._tracks_totals:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass, self._data.dosing_totals.channel_signal(self._pump_idx), self.async_write_ha_state
                )
            )

    @property
    def available(self) -> bool:
        """Stay available: the level is Home Assistant's own bookkeeping."""
        return True

    @callback
    def _async_changed(self) -> None:
        async_dispatcher_send(self.hass, self._tracker.channel_signal(self._pump_idx))


class ChihirosContainerSizeNumber(ChihirosContainerEntity, NumberEntity):
    """Container size; setting the first size also marks the container full."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = CONTAINER_MAX_ML
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_device_class = NumberDeviceClass.VOLUME_STORAGE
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
    _tracks_totals = True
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
        container = self._tracker.channel(self._pump_idx)
        return {
            ATTR_PERCENT: self._tracker.percent(self._pump_idx),
            ATTR_REFILLED: container.refilled,
        }


class ChihirosContainerDaysLeftSensor(ChihirosContainerEntity, SensorEntity):
    """How many days the container lasts at the planned or observed rate."""

    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:calendar-clock"

    _key = "container_days_left"
    _tracks_totals = True
    _attr_translation_key = "pump_container_lasts"

    @property
    def native_value(self) -> float | None:
        """Return the estimate once a planned or observed rate is known."""
        from .dose_estimate import cached_planned_daily_ml

        return self._tracker.days_left(
            self._pump_idx, cached_planned_daily_ml(self._data.dosing_programming.history, self._pump_idx)
        )


def container_entities(data: object, platform: str) -> list[Any]:
    """Build one platform's pump channel entities for a dosing pump entry."""
    tracker = getattr(data, "containers", None)
    if tracker is None:
        return []
    from .pump_schedule import pump_schedule_entities  # noqa: PLC0415 - schedule entities build on this module

    dosing_data = cast("DosingChihirosData", data)
    entities = [
        entity_class(dosing_data, tracker, pump_idx)
        for pump_idx in range(tracker.pump_count)
        for entity_class in PUMP_CHANNEL_ENTITIES.get(platform, ())
    ]
    if platform == "switch":
        entities.extend(pump_schedule_entities(dosing_data, tracker, platform))
    return entities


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
