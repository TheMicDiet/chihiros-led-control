"""Manual dosing helpers and persisted daily counters."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .dose_history import DoseHistory
from .lib.chihiros_led_control.models import DeviceKind, DosingPumpSpec
from .lib.chihiros_led_control.protocol.dosing import DosingWorkPoint
from .storage import DeferredProgramStore, async_write_program

if TYPE_CHECKING:
    from .container import DosingContainerTracker

STORAGE_KEY = f"{DOMAIN}_dosing_daily_totals"
STORAGE_VERSION = 1
PROGRAMMING_STORAGE_KEY = f"{DOMAIN}_dosing_programming"
CALIBRATION_STORAGE_KEY = f"{DOMAIN}_dosing_calibration"
SIGNAL_DOSING_TOTALS_UPDATED = f"{DOMAIN}_dosing_totals_updated"
SIGNAL_DOSING_CALIBRATION_UPDATED = f"{DOMAIN}_dosing_calibration_updated"
CONF_PUMP_COUNT = "pump_count"
PUMP_COUNT = 4
PUMP_COUNT_OPTIONS = (2, 4)


class ScheduledDose(NamedTuple):
    """One estimated dose at its local scheduled time."""

    pump_idx: int
    at: datetime
    volume_ml: float


@dataclass
class _ChannelTotals:
    totals_ml: float = 0.0
    lifetime_ml: float = 0.0
    lifetime_cycles: int = 0
    scheduled_ml: float = 0.0
    scheduled_lifetime_ml: float = 0.0

    @classmethod
    def load(cls, stored: dict[str, Any], count: int) -> list[_ChannelTotals]:
        """Read the existing column-oriented store without discarding hidden channels."""
        channels = [cls() for _ in range(count)]
        for column in fields(cls):
            values = stored.get(column.name)
            if not isinstance(values, list):
                continue
            channels.extend(cls() for _ in range(len(values) - len(channels)))
            for channel, value in zip(channels, values, strict=False):
                setattr(channel, column.name, _counter_value(value, column.name == "lifetime_cycles"))
        return channels


def _counter_value(value: object, cycles: bool) -> float | int:
    if isinstance(value, bool):
        return 0
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(parsed):
        return 0
    return round(parsed) if cycles else parsed


def _address_store_suffix(address: str) -> str:
    return address.lower().replace(":", "_")


def dosing_daily_totals_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the persisted daily dosing totals store for one device."""
    return Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}_{_address_store_suffix(address)}", atomic_writes=True)


def dosing_calibration_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the persisted dosing calibration store for one device."""
    key = f"{CALIBRATION_STORAGE_KEY}_{_address_store_suffix(address)}"
    return Store(hass, STORAGE_VERSION, key, atomic_writes=True)


def dosing_programming_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the persisted channel programming store for one device."""
    key = f"{PROGRAMMING_STORAGE_KEY}_{_address_store_suffix(address)}"
    return Store(hass, STORAGE_VERSION, key, atomic_writes=True)


@dataclass
class DosingDailyTotals:
    """Persisted daily dosing totals for one device."""

    hass: HomeAssistant
    address: str
    pump_count: int = PUMP_COUNT
    _state: DeferredProgramStore[dict[str, Any]] = field(init=False)
    _date: str = field(init=False)
    _channels: list[_ChannelTotals] = field(init=False)
    containers: DosingContainerTracker = field(init=False)
    _estimated_until: str | None = None
    _checked_until: datetime | None = None
    _unsub_midnight_reset: Any = None
    _closed: bool = False

    def __post_init__(self) -> None:
        """Initialize storage metadata."""
        from .container import DosingContainerTracker

        store = dosing_daily_totals_store(self.hass, self.address)
        self._state = DeferredProgramStore(self.hass, store, self._data, 10)
        self.pump_count = normalize_pump_count(self.pump_count)
        self._date = self._today()
        self.containers = DosingContainerTracker(self)

    @property
    def address_signal(self) -> str:
        """Return the dispatcher signal for this device's dosing totals."""
        return f"{SIGNAL_DOSING_TOTALS_UPDATED}_{self.address.lower()}"

    def channel_signal(self, pump_idx: int) -> str:
        """Return the dispatcher signal for one channel's dosing totals."""
        return f"{self.address_signal}_{pump_idx}"

    @callback
    def _notify_channels(self, channels: Iterable[int]) -> None:
        """Dispatch totals updates only to the affected pump channels."""
        for pump_idx in channels:
            async_dispatcher_send(self.hass, self.channel_signal(pump_idx))

    async def async_load(self) -> None:
        """Load today's totals from Home Assistant storage."""
        self._closed = False
        stored = await self._state.store.async_load()
        if not isinstance(stored, dict):
            stored = {}
        self._channels = _ChannelTotals.load(stored, self.pump_count)
        until = stored.get("estimated_until")
        self._estimated_until = until if isinstance(until, str) else None
        self._checked_until = dt_util.parse_datetime(self._estimated_until) if self._estimated_until else None
        await self.containers.async_load(stored)
        today = self._today()
        if stored.get("date") != today:
            self._reset_today()
        else:
            self._date = today
        self._schedule_midnight_reset()

    def total_ml(self, pump_idx: int) -> float:
        """Return today's total for a zero-based pump index."""
        self._ensure_today_sync()
        self._validate_pump_idx(pump_idx)
        return self._channels[pump_idx].totals_ml

    def lifetime_ml(self, pump_idx: int) -> float:
        """Return the lifetime dosed volume for a zero-based pump index."""
        self._validate_pump_idx(pump_idx)
        return self._channels[pump_idx].lifetime_ml

    def lifetime_cycles(self, pump_idx: int) -> int:
        """Return the lifetime dose count for a zero-based pump index."""
        self._validate_pump_idx(pump_idx)
        return self._channels[pump_idx].lifetime_cycles

    def scheduled_ml(self, pump_idx: int) -> float:
        """Return today's volume dosed by the Home Assistant schedule, as calculated."""
        self._ensure_today_sync()
        self._validate_pump_idx(pump_idx)
        return self._channels[pump_idx].scheduled_ml

    def scheduled_lifetime_ml(self, pump_idx: int) -> float:
        """Return the calculated volume dosed by the Home Assistant schedule since tracking began."""
        self._validate_pump_idx(pump_idx)
        return self._channels[pump_idx].scheduled_lifetime_ml

    @property
    def estimated_until(self) -> datetime | None:
        """Return the time up to which scheduled doses have been counted."""
        return self._checked_until

    async def async_add_scheduled(self, doses: Iterable[ScheduledDose], until: datetime) -> bool:
        """Commit releases and their checkpoint together; skip idle ticks."""
        self._ensure_today_sync()
        changed_channels: set[int] = set()
        for pump_idx, at, volume_ml in doses:
            channel = self._channels[pump_idx]
            if at.date().isoformat() == self._date:
                channel.scheduled_ml += volume_ml
            channel.scheduled_lifetime_ml += volume_ml
            self.containers.count_dose(pump_idx, at, volume_ml)
            changed_channels.add(pump_idx)
        counted = bool(changed_channels)
        self._checked_until = until
        try:
            if counted or self._estimated_until is None:
                self._estimated_until = until.isoformat()
                await self.async_save()
        finally:
            if changed_channels:
                self._notify_channels(changed_channels)
        return counted

    async def async_add_dose(self, pump_idx: int, volume_ml: float) -> bool:
        """Record a manual dose and return whether it changed the container."""
        self._ensure_today_sync()
        self._validate_pump_idx(pump_idx)
        channel = self._channels[pump_idx]
        channel.totals_ml = round(channel.totals_ml + volume_ml, 1)
        channel.lifetime_ml = round(channel.lifetime_ml + volume_ml, 1)
        channel.lifetime_cycles += 1
        changed = self.containers.count_dose(pump_idx, dt_util.utcnow(), volume_ml)
        try:
            await self.async_save()
        finally:
            async_dispatcher_send(self.hass, self.channel_signal(pump_idx))
        return changed

    def _reset_today(self) -> None:
        self._date = self._today()
        for channel in self._channels:
            channel.totals_ml = channel.scheduled_ml = 0.0

    def _data(self) -> dict[str, Any]:
        return {
            "date": self._date,
            "estimated_until": self._estimated_until,
            "containers": self.containers.as_dict(),
            **{f.name: [getattr(channel, f.name) for channel in self._channels] for f in fields(_ChannelTotals)},
        }

    @callback
    def async_delay_save(self) -> None:
        """Coalesce draft edits and pump counter notifications."""
        self._state.async_mark_dirty()

    async def async_save(self) -> None:
        """Persist the checkpoint, totals and container levels in one atomic write."""
        self._state.async_mark_dirty()
        await self._state.async_flush()

    async def async_close(self) -> None:
        """Cancel scheduled callbacks and finish all pending accounting writes."""
        self._closed = True
        if self._unsub_midnight_reset:
            self._unsub_midnight_reset()
            self._unsub_midnight_reset = None
        await self._state.async_close()

    def _ensure_today_sync(self) -> None:
        if self._date != self._today():
            self._reset_today()

    def _today(self) -> str:
        return dt_util.now().date().isoformat()

    def _schedule_midnight_reset(self) -> None:
        """Schedule the next local midnight reset while Home Assistant keeps running."""
        if self._closed:
            return
        if self._unsub_midnight_reset:
            self._unsub_midnight_reset()
        next_midnight = dt_util.start_of_local_day(dt_util.now() + timedelta(days=1))
        self._unsub_midnight_reset = async_track_point_in_time(self.hass, self._async_midnight_reset, next_midnight)

    async def _async_midnight_reset(self, _now: Any) -> None:
        """Roll over once per date, retaining doses recorded before callback delivery."""
        self._ensure_today_sync()
        try:
            await self.async_save()
        finally:
            self._notify_channels(range(self.pump_count))
            self._schedule_midnight_reset()

    def _validate_pump_idx(self, pump_idx: int) -> None:
        if pump_idx < 0 or pump_idx >= self.pump_count:
            raise ValueError(f"Pump index must be between 0 and {self.pump_count - 1}")


@dataclass
class DosingCalibrationTracker:
    """Persisted record of one pump channel's last calibration.

    The wizard writes a record when a channel's measured volume is submitted.
    That is the point at which the device itself stores the calibration, so the
    record mirrors the hardware even if the user then rejects the follow-up
    accuracy check and runs the wizard again (the new record overwrites it).
    The ``last_calibration`` sensors read from here; records keep the test run
    duration and the measured volume for reference.
    """

    hass: HomeAssistant
    address: str
    _store: Store[dict[str, Any]] = field(init=False)
    _channels: dict[int, dict[str, Any]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        """Create the per-address store."""
        self._store = dosing_calibration_store(self.hass, self.address)

    async def async_load(self) -> None:
        """Load recorded calibrations from Home Assistant storage."""
        stored = await self._store.async_load()
        channels = stored.get("channels") if isinstance(stored, dict) else None
        if isinstance(channels, dict):
            self._channels = {
                int(channel): record
                for channel, record in channels.items()
                if isinstance(channel, str) and channel.isdecimal() and isinstance(record, dict)
            }

    @property
    def address_signal(self) -> str:
        """Return the dispatcher signal for this device's calibration records."""
        return f"{SIGNAL_DOSING_CALIBRATION_UPDATED}_{self.address.lower()}"

    def calibrated_at(self, channel: int) -> datetime | None:
        """Return one channel's last calibration timestamp, if any."""
        stored = self._channels.get(channel)
        if not stored or not stored.get("calibrated"):
            return None
        try:
            return datetime.fromisoformat(str(stored["calibrated"]))
        except ValueError:
            return None

    async def async_record(self, channel: int, *, seconds: int | None, volume_ml: float | None) -> None:
        """Store one channel's calibration result and persist it."""
        self._channels[channel] = {
            "calibrated": dt_util.now().isoformat(),
            "seconds": seconds,
            "volume_ml": volume_ml,
        }
        await self._async_save()
        async_dispatcher_send(self.hass, self.address_signal)

    async def _async_save(self) -> None:
        """Persist the per-channel calibration records."""
        await self._store.async_save({"channels": {str(channel): record for channel, record in self._channels.items()}})


def is_dosing_capable(device: object) -> bool:
    """Return whether a runtime client or model supports manual dosing."""
    candidate = getattr(device, "device_kind", None)
    return candidate is DeviceKind.DOSING_PUMP or candidate == DeviceKind.DOSING_PUMP.value


def _load_channel_colors(raw: object) -> dict[int, int]:
    """Keep only digit-keyed, integer-valued channel colors from storage."""
    if not isinstance(raw, dict):
        return {}
    return {int(channel): color for channel, color in raw.items() if str(channel).isdecimal() and type(color) is int}


@dataclass
class DosingProgrammingTracker:
    """Persisted record of one pump's channel programming.

    Home Assistant cannot read schedules back from the device, so every
    programming write made through Home Assistant is recorded here. The
    master/slave mirror uses these records to replay a pump's channels onto a
    linked stirrer (the app's ``startAsSlave``, DOSING_CONTROL.md §6.4).
    Records are partial per channel and merged on update, so an
    active-flag-only write keeps the stored schedule.

    ``device_settings`` holds device-level flags (currently ``dose_delay``)
    that the app mirrors onto the stirrer after the channel loop (§6.4).
    """

    hass: HomeAssistant
    address: str
    _store: Store[dict[str, Any]] = field(init=False)
    history: DoseHistory = field(default_factory=DoseHistory)
    interrupted_channels: dict[int, dict[str, Any]] = field(init=False, default_factory=dict)
    _device: dict[str, Any] = field(init=False, default_factory=dict)
    _volume_alerts: dict[int, bool] = field(init=False, default_factory=dict)
    _channel_colors: dict[int, int] = field(init=False, default_factory=dict)
    _unacknowledged_channel_colors: dict[int, int] = field(init=False, default_factory=dict)
    _channel_locks: dict[int, asyncio.Lock] = field(init=False, default_factory=dict)
    _save_lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        """Create the per-address store."""
        self._store = dosing_programming_store(self.hass, self.address)

    async def async_load(self) -> None:
        """Load recorded channel programming from Home Assistant storage."""
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return
        device = stored.get("device")
        if isinstance(device, dict):
            self._device = device
        alerts = stored.get("volume_alerts")
        if isinstance(alerts, dict):
            self._volume_alerts = {
                int(channel): bool(enabled) for channel, enabled in alerts.items() if str(channel).isdecimal()
            }
        self._channel_colors = _load_channel_colors(stored.get("channel_colors"))
        self._unacknowledged_channel_colors.clear()
        dirty = self.history.load(stored)
        dirty = self._migrate_legacy_volume_alerts() or dirty
        if dirty:
            await self.async_flush()

    def _migrate_legacy_volume_alerts(self) -> bool:
        """Move any UI-only volume_alert keys out of programmed channel records."""
        migrated = False
        for channel, record in list(self.history.channels.items()):
            if "volume_alert" not in record:
                continue
            self._volume_alerts.setdefault(channel, bool(record["volume_alert"]))
            del record["volume_alert"]
            if not record:
                self.history.update(channel, None)
            migrated = True
        return migrated

    def volume_alert(self, channel: int) -> bool:
        """Return whether the low-container alert is enabled for one pump channel."""
        return self._volume_alerts.get(channel, True)

    async def async_set_volume_alert(self, channel: int, enabled: bool) -> None:
        """Persist one pump channel's low-container alert preference separately from programming."""
        self._volume_alerts[channel] = enabled
        await self.async_flush()

    def channel_color(self, channel: int) -> int | None:
        """Return the last color Home Assistant sent, not device readback."""
        return self._channel_colors.get(channel)

    def channel_color_needs_save(self, channel: int, color: int) -> bool:
        """Return whether this color still needs the original save to be acknowledged."""
        return self._unacknowledged_channel_colors.get(channel) == color

    async def async_record_channel_color(self, channel: int, color: int) -> None:
        """Remember a successful color write separately from mirrored programming."""
        self._channel_colors[channel] = color
        self._unacknowledged_channel_colors[channel] = color
        await self.async_flush()
        self._unacknowledged_channel_colors.pop(channel, None)

    @property
    def channels(self) -> dict[int, dict[str, Any]]:
        """Return a copy of the recorded per-channel programming."""
        return {channel: dict(record) for channel, record in self.history.channels.items()}

    def channel_record(self, channel: int) -> dict[str, Any]:
        """Return a copy of one channel's recorded programming."""
        return dict(self.history.channels.get(channel, {}))

    @property
    def device_settings(self) -> dict[str, Any]:
        """Return a copy of the recorded device-level settings."""
        return dict(self._device)

    def channel_lock(self, channel: int) -> asyncio.Lock:
        """Serialize deriving, sending and recording one channel's programming."""
        if channel not in self._channel_locks:
            self._channel_locks[channel] = asyncio.Lock()
        return self._channel_locks[channel]

    async def async_record(self, channel: int, setup: dict[str, Any]) -> None:
        """Merge and retain the accepted programming even if persistence fails."""
        self.history.update(channel, setup)
        await self.async_flush()

    async def async_record_device(self, settings: dict[str, Any]) -> None:
        """Merge device-level settings into the record and persist them."""
        self._device = {**self._device, **settings}
        await self.async_flush()

    async def async_clear_channel(self, channel: int) -> None:
        """Drop one channel's record (app's ``resetChannel``) and persist."""
        self.history.update(channel, None)
        self._channel_colors.pop(channel, None)
        self._unacknowledged_channel_colors.pop(channel, None)
        await self.async_flush()

    async def async_flush(self) -> None:
        """Keep in-flight channels uncertain on disk, including during unrelated saves."""
        async with self._save_lock:
            snapshot = self.history.as_dict()
            for channel, unknown in self.interrupted_channels.items():
                snapshot["channels"][str(channel)] = {**self.channel_record(channel), **unknown}
            snapshot["device"] = self._device
            if self._volume_alerts:
                snapshot["volume_alerts"] = {str(ch): enabled for ch, enabled in self._volume_alerts.items()}
            if self._channel_colors:
                snapshot["channel_colors"] = {str(ch): color for ch, color in self._channel_colors.items()}
            await async_write_program(self._store, snapshot)


def serialize_points(points: list[DosingWorkPoint]) -> list[dict[str, Any]]:
    """Convert work points into JSON-safe dicts for the programming record."""
    return [
        {
            "start_hour": point.start_hour,
            "start_minute": point.start_minute,
            "volume_ml": point.volume_ml,
            "duration_minutes": point.duration_minutes,
            "number": point.number,
        }
        for point in points
    ]


def deserialize_points(raw: list[dict[str, Any]]) -> list[DosingWorkPoint]:
    """Rebuild work points from a programming record."""
    return [
        DosingWorkPoint(
            item["start_hour"],
            item["start_minute"],
            volume_ml=item.get("volume_ml", 0.0),
            duration_minutes=item.get("duration_minutes", 0),
            number=item.get("number", 2),
        )
        for item in raw
    ]


def _dosing_pump_spec(device: object) -> DosingPumpSpec | None:
    spec = getattr(getattr(device, "model", None), "spec", None)
    return spec if isinstance(spec, DosingPumpSpec) else None


def is_legacy_dosing_pump(device: object) -> bool:
    """Return whether the pump uses the legacy DYDOSE protocol."""
    spec = _dosing_pump_spec(device)
    return spec is not None and spec.dydose_8


def pump_count_options(device: object) -> tuple[int, ...]:
    """Return the selectable pump counts supported by this device profile."""
    spec = _dosing_pump_spec(device)
    if spec is None:
        return PUMP_COUNT_OPTIONS
    return tuple(count for count in PUMP_COUNT_OPTIONS if count <= spec.channel_limit)


def normalize_pump_count(value: object, options: tuple[int, ...] = PUMP_COUNT_OPTIONS) -> int:
    """Return a supported dosing pump count, defaulting to four pumps."""
    try:
        pump_count = int(value)
    except (TypeError, ValueError):
        return PUMP_COUNT
    if pump_count in options:
        return pump_count
    return PUMP_COUNT


def entry_pump_count(entry: ConfigEntry, device: object = None) -> int:
    """Return a supported pump count, preferring entry options over data."""
    value = entry.options.get(CONF_PUMP_COUNT, entry.data.get(CONF_PUMP_COUNT))
    return normalize_pump_count(value, pump_count_options(device))


_OBSOLETE_PUMP_PARTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("select", "mode"),
        ("sensor", "container_remaining"),
        ("button", "schedule_save"),
        ("select", "schedule_type"),
        ("select", "schedule_days"),
        ("time", "dose_time"),
        ("number", "daily_dose"),
        ("number", "hourly_minute"),
        *(
            (domain, f"timer_{slot}_{suffix}")
            for slot in range(1, 5)
            for domain, suffix in (("time", "time"), ("number", "ml"))
        ),
        *(
            (domain, f"window_{window}_{suffix}")
            for window in (1, 2)
            for domain, suffix in (("time", "start"), ("time", "end"), ("number", "count"))
        ),
    }
)


@callback
def async_remove_excess_pump_entities(hass: HomeAssistant, entry: ConfigEntry, address: str, pump_count: int) -> None:
    """Remove entities of pumps beyond the configured count, e.g. after lowering it from 4 to 2.

    Also drops replaced channel entities and obsolete schedule draft-editor entities.
    """
    registry = er.async_get(hass)
    prefix = f"{address}_dosing_pump_"
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not registry_entry.unique_id.startswith(prefix):
            continue
        pump_number, _, part = registry_entry.unique_id.removeprefix(prefix).partition("_")
        if (registry_entry.domain, part) in _OBSOLETE_PUMP_PARTS or (
            pump_number.isdigit() and int(pump_number) > pump_count
        ):
            registry.async_remove(registry_entry.entity_id)
