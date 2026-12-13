"""Manual dosing helpers and persisted daily counters."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .storage import async_write_program
from .vendor.chihiros_led_control.models import DeviceKind, DosingPumpSpec
from .vendor.chihiros_led_control.protocol.dosing import DosingWorkPoint

STORAGE_KEY = f"{DOMAIN}_dosing_daily_totals"
STORAGE_VERSION = 1
PROGRAMMING_STORAGE_KEY = f"{DOMAIN}_dosing_programming"
CALIBRATION_STORAGE_KEY = f"{DOMAIN}_dosing_calibration"
SIGNAL_DOSING_TOTALS_UPDATED = f"{DOMAIN}_dosing_totals_updated"
SIGNAL_DOSING_CALIBRATION_UPDATED = f"{DOMAIN}_dosing_calibration_updated"
CONF_PUMP_COUNT = "pump_count"
PUMP_COUNT = 4
PUMP_COUNT_OPTIONS = (2, 4, 8)
MAX_DOSE_CATCH_UP = timedelta(days=2)
DOSE_INHIBITED_THROUGH = "dose_inhibited_through"
# The stirrer speaks the dosing-pump protocol with up to 8 channels
# (DOSING_CONTROL.md §2/§6.1); the config flow lets owners of smaller units
# hide the channels they do not use.
CONF_STIRRER_CHANNEL_COUNT = "stirrer_channel_count"
STIRRER_CHANNEL_MAX = 8
STIRRER_CHANNEL_COUNT_OPTIONS = (2, 4, 8)


class ScheduledDose(NamedTuple):
    """One estimated dose at its local scheduled time."""

    pump_idx: int
    at: datetime
    volume_ml: float


@dataclass
class DosingDailyTotals:
    """Persisted daily dosing totals for one device."""

    hass: HomeAssistant
    address: str
    pump_count: int = PUMP_COUNT
    _store: Store[dict[str, Any]] = field(init=False)
    _date: str = field(init=False)
    _totals: list[float] = field(init=False)
    _lifetime_ml: list[float] = field(init=False)
    _lifetime_cycles: list[int] = field(init=False)
    _scheduled: list[float] = field(init=False)
    _scheduled_lifetime: list[float] = field(init=False)
    _container_estimated_ul: list[float] = field(init=False)
    _estimated_until: str | None = None
    _unsub_midnight_reset: Any = None
    _closed: bool = False

    def __post_init__(self) -> None:
        """Initialize storage metadata."""
        self._store = Store(
            self.hass,
            STORAGE_VERSION,
            f"{STORAGE_KEY}_{self.address.lower().replace(':', '_')}",
            atomic_writes=True,
            serialize_in_event_loop=True,
        )
        self.pump_count = normalize_pump_count(self.pump_count)
        self._date = self._today()
        self._totals = [0.0] * self.pump_count
        self._lifetime_ml = [0.0] * self.pump_count
        self._lifetime_cycles = [0] * self.pump_count
        self._scheduled = [0.0] * self.pump_count
        self._scheduled_lifetime = [0.0] * self.pump_count
        self._container_estimated_ul = [0.0] * self.pump_count

    @property
    def address_signal(self) -> str:
        """Return the dispatcher signal for this device's dosing totals."""
        return f"{SIGNAL_DOSING_TOTALS_UPDATED}_{self.address.lower()}"

    async def async_load(self) -> None:
        """Load today's totals from Home Assistant storage."""
        self._closed = False
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self._lifetime_ml = _coerce_total_list(stored.get("lifetime_ml"), self.pump_count)
            self._lifetime_cycles = _coerce_int_list(stored.get("lifetime_cycles"), self.pump_count)
            self._scheduled_lifetime = _coerce_total_list(stored.get("scheduled_lifetime_ml"), self.pump_count)
            self._container_estimated_ul = _coerce_total_list(stored.get("container_estimated_ul"), self.pump_count)
            until = stored.get("estimated_until")
            self._estimated_until = until if isinstance(until, str) else None
            stored_date = stored.get("date")
            stored_totals = stored.get("totals_ml")
            if stored_date == self._today() and isinstance(stored_totals, list):
                self._date = stored_date
                self._totals = _coerce_total_list(stored_totals, self.pump_count)
                self._scheduled = _coerce_total_list(stored.get("scheduled_ml"), self.pump_count)
            else:
                await self.async_reset()
        self._schedule_midnight_reset()

    def total_ml(self, pump_idx: int) -> float:
        """Return today's total for a zero-based pump index."""
        self._ensure_today_sync()
        self._validate_pump_idx(pump_idx)
        return self._totals[pump_idx]

    def lifetime_ml(self, pump_idx: int) -> float:
        """Return the lifetime dosed volume for a zero-based pump index."""
        self._validate_pump_idx(pump_idx)
        return self._lifetime_ml[pump_idx]

    def lifetime_cycles(self, pump_idx: int) -> int:
        """Return the lifetime dose count for a zero-based pump index."""
        self._validate_pump_idx(pump_idx)
        return self._lifetime_cycles[pump_idx]

    def scheduled_ml(self, pump_idx: int) -> float:
        """Return today's volume dosed by the Home Assistant schedule, as calculated."""
        self._ensure_today_sync()
        self._validate_pump_idx(pump_idx)
        return self._scheduled[pump_idx]

    def scheduled_lifetime_ml(self, pump_idx: int) -> float:
        """Return the calculated volume dosed by the Home Assistant schedule since tracking began."""
        self._validate_pump_idx(pump_idx)
        return self._scheduled_lifetime[pump_idx]

    @property
    def estimated_until(self) -> datetime | None:
        """Return the time up to which scheduled doses have been counted."""
        return dt_util.parse_datetime(self._estimated_until) if self._estimated_until else None

    def container_estimated_ul(self, pump_idx: int) -> float:
        """Return cumulative HA-estimated consumption before subtracting the refill baseline."""
        return self._container_estimated_ul[pump_idx]

    async def async_add_scheduled(
        self,
        doses: Sequence[ScheduledDose],
        until: datetime,
        uses_container_estimate: Callable[[int, datetime], bool] | None,
    ) -> None:
        """Commit each dose to its own local date and save consumption with the checkpoint."""
        self._ensure_today_sync()
        for pump_idx, at, volume_ml in doses:
            self._validate_pump_idx(pump_idx)
            if at.date().isoformat() == self._date:
                self._scheduled[pump_idx] += volume_ml
            self._scheduled_lifetime[pump_idx] += volume_ml
            if uses_container_estimate is not None and uses_container_estimate(pump_idx, at):
                self._container_estimated_ul[pump_idx] += volume_ml * 1000
        self._estimated_until = until.isoformat()
        await self.async_save()
        if doses:
            async_dispatcher_send(self.hass, self.address_signal)

    async def async_add_dose(self, pump_idx: int, volume_ml: float, *, estimate_container: bool = False) -> None:
        """Add a successful manual dose to today's local total."""
        self._ensure_today_sync()
        self._validate_pump_idx(pump_idx)
        self._totals[pump_idx] = round(self._totals[pump_idx] + volume_ml, 1)
        self._lifetime_ml[pump_idx] = round(self._lifetime_ml[pump_idx] + volume_ml, 1)
        self._lifetime_cycles[pump_idx] += 1
        if estimate_container:
            self._container_estimated_ul[pump_idx] += volume_ml * 1000
        try:
            await self.async_save()
        finally:
            async_dispatcher_send(self.hass, self.address_signal)

    async def async_reset(self) -> None:
        """Reset totals for the current day."""
        self._date = self._today()
        self._totals = [0.0] * len(self._totals)
        self._scheduled = [0.0] * len(self._scheduled)
        await self.async_save()
        async_dispatcher_send(self.hass, self.address_signal)

    async def async_save(self) -> None:
        """Persist totals to Home Assistant storage."""
        await self._store.async_save(
            {
                "date": self._date,
                "totals_ml": self._totals,
                "lifetime_ml": self._lifetime_ml,
                "lifetime_cycles": self._lifetime_cycles,
                "scheduled_ml": self._scheduled,
                "scheduled_lifetime_ml": self._scheduled_lifetime,
                "estimated_until": self._estimated_until,
                "container_estimated_ul": self._container_estimated_ul,
            }
        )

    def async_close(self) -> None:
        """Cancel scheduled callbacks."""
        self._closed = True
        if self._unsub_midnight_reset:
            self._unsub_midnight_reset()
            self._unsub_midnight_reset = None

    def _ensure_today_sync(self) -> None:
        today = self._today()
        if self._date != today:
            self._date = today
            self._totals = [0.0] * len(self._totals)
            self._scheduled = [0.0] * len(self._scheduled)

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
            async_dispatcher_send(self.hass, self.address_signal)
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
        self._store = Store(
            self.hass,
            STORAGE_VERSION,
            f"{CALIBRATION_STORAGE_KEY}_{self.address.lower().replace(':', '_')}",
        )

    async def async_load(self) -> None:
        """Load recorded calibrations from Home Assistant storage."""
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self._channels = {int(channel): record for channel, record in stored.get("channels", {}).items()}

    @property
    def address_signal(self) -> str:
        """Return the dispatcher signal for this device's calibration records."""
        return f"{SIGNAL_DOSING_CALIBRATION_UPDATED}_{self.address.lower()}"

    def record(self, channel: int) -> dict[str, Any] | None:
        """Return one channel's calibration record, or None."""
        stored = self._channels.get(channel)
        return dict(stored) if stored else None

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


class DosingSchedulePeriod(NamedTuple):
    """An accepted channel program and its effective interval in Unix seconds."""

    channel: int
    start: float
    end: float
    record: dict[str, Any]


def _dose_program_key(record: dict[str, Any]) -> tuple[Any, ...]:
    """Only fields that change the schedule's estimated releases."""
    if not record.get("active") or not record.get("mode") or not record.get("frequency"):
        return ()
    return (
        record["mode"],
        record["frequency"],
        record.get("points"),
        record.get("dose_per_day_ml"),
        record.get(DOSE_INHIBITED_THROUGH),
    )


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
    _channels: dict[int, dict[str, Any]] = field(init=False, default_factory=dict)
    _device: dict[str, Any] = field(init=False, default_factory=dict)
    _schedule_started: dict[int, float] = field(init=False, default_factory=dict)
    _schedule_history: list[DosingSchedulePeriod] = field(init=False, default_factory=list)
    _channel_locks: dict[int, asyncio.Lock] = field(init=False, default_factory=dict)
    _save_lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        """Create the per-address store."""
        self._store = Store(
            self.hass,
            STORAGE_VERSION,
            f"{PROGRAMMING_STORAGE_KEY}_{self.address.lower().replace(':', '_')}",
            atomic_writes=True,
        )

    async def async_load(self, *, legacy_pump: bool = False) -> None:
        """Load recorded channel programming from Home Assistant storage."""
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            self._channels = {int(channel): record for channel, record in stored.get("channels", {}).items()}
            device = stored.get("device")
            if isinstance(device, dict):
                self._device = device
            await self._async_load_dose_periods(stored, migrate_legacy=legacy_pump and "schedule_started" not in stored)

    def _migrate_legacy_inhibition(self) -> None:
        # Old records lack the write date. The latch may still cover the next midnight slot.
        for record in self._channels.values():
            if record.get("first_setting") is False and DOSE_INHIBITED_THROUGH not in record:
                record[DOSE_INHIBITED_THROUGH] = next_dose_rollover()

    async def _async_load_dose_periods(self, stored: dict[str, Any], *, migrate_legacy: bool) -> None:
        if migrate_legacy:
            self._migrate_legacy_inhibition()
        now = dt_util.utcnow().timestamp()
        cutoff = now - MAX_DOSE_CATCH_UP.total_seconds()
        self._schedule_started = {int(channel): at for channel, at in stored.get("schedule_started", {}).items()}
        self._schedule_history = [
            DosingSchedulePeriod(*period) for period in stored.get("schedule_history", []) if period[2] > cutoff
        ]
        # Old records do not say when the program was accepted; do not infer past doses.
        starts = {
            channel: now
            for channel, record in self._channels.items()
            if channel not in self._schedule_started and _dose_program_key(record)
        }
        if starts or migrate_legacy:
            self._schedule_started.update(starts)
            await self._async_save()

    def schedule_periods(self, start: float, end: float) -> Iterator[DosingSchedulePeriod]:
        """Yield accepted program intervals that overlap the requested catch-up window."""
        for period in self._schedule_history:
            if period.end > start and period.start < end:
                yield period
        for channel, at in self._schedule_started.items():
            if at < end:
                yield DosingSchedulePeriod(channel, at, end, self._channels[channel])

    @property
    def channels(self) -> dict[int, dict[str, Any]]:
        """Return a copy of the recorded per-channel programming."""
        return {channel: dict(record) for channel, record in self._channels.items()}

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
        previous = self._channels.get(channel, {})
        record = {**previous, **setup}
        program = _dose_program_key(record)
        if _dose_program_key(previous) != program:
            now = dt_util.utcnow().timestamp()
            self._close_dose_period(channel, previous, now)
            if program:
                self._schedule_started[channel] = now
        self._channels[channel] = record
        await self._async_save()

    def _close_dose_period(self, channel: int, record: dict[str, Any], now: float) -> None:
        if (start := self._schedule_started.pop(channel, None)) is not None:
            self._schedule_history.append(DosingSchedulePeriod(channel, start, now, record))
        cutoff = now - MAX_DOSE_CATCH_UP.total_seconds()
        self._schedule_history[:] = [period for period in self._schedule_history if period.end > cutoff]

    async def async_record_device(self, settings: dict[str, Any]) -> None:
        """Merge device-level settings into the record and persist them."""
        self._device = {**self._device, **settings}
        await self._async_save()

    async def async_clear_channel(self, channel: int) -> None:
        """Drop one channel's record (app's ``resetChannel``) and persist."""
        if (record := self._channels.pop(channel, None)) is not None:
            self._close_dose_period(channel, record, dt_util.utcnow().timestamp())
        await self._async_save()

    async def _async_save(self) -> None:
        """Persist channels and device settings."""
        async with self._save_lock:
            await async_write_program(
                self._store,
                {
                    "channels": {str(channel): record for channel, record in self._channels.items()},
                    "device": self._device.copy(),
                    "schedule_started": {str(channel): at for channel, at in self._schedule_started.items()},
                    "schedule_history": self._schedule_history.copy(),
                },
            )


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


def next_dose_rollover() -> float:
    """Return the last slot inhibited by a legacy daily write today."""
    tomorrow = dt_util.now().date() + timedelta(days=1)
    return dt_util.start_of_local_day(tomorrow).timestamp()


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


def normalize_stirrer_channel_count(value: object) -> int:
    """Return a supported stirrer channel count, defaulting to all channels."""
    try:
        count = int(value)
    except (TypeError, ValueError):
        return STIRRER_CHANNEL_MAX
    if count in STIRRER_CHANNEL_COUNT_OPTIONS:
        return count
    return STIRRER_CHANNEL_MAX


def entry_pump_count(entry: ConfigEntry, device: object = None) -> int:
    """Return a supported pump count, preferring entry options over data."""
    value = entry.options.get(CONF_PUMP_COUNT, entry.data.get(CONF_PUMP_COUNT))
    return normalize_pump_count(value, pump_count_options(device))


@callback
def async_remove_excess_pump_entities(hass: HomeAssistant, entry: ConfigEntry, address: str, pump_count: int) -> None:
    """Remove entities of pumps beyond the configured count, e.g. after lowering it from 4 to 2.

    Also drops replaced channel entities: the read-only remaining-content sensors (now
    settable numbers) and the channel mode selects (now the schedule switches).
    """
    registry = er.async_get(hass)
    prefix = f"{address}_dosing_pump_"
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not registry_entry.unique_id.startswith(prefix):
            continue
        if (registry_entry.domain == "select" and registry_entry.unique_id.endswith("_mode")) or (
            registry_entry.domain == "sensor" and registry_entry.unique_id.endswith("_container_remaining")
        ):
            registry.async_remove(registry_entry.entity_id)
            continue
        pump_number, _, _ = registry_entry.unique_id.removeprefix(prefix).partition("_")
        if pump_number.isdigit() and int(pump_number) > pump_count:
            registry.async_remove(registry_entry.entity_id)


def entry_stirrer_channel_count(entry: ConfigEntry) -> int:
    """Return a config entry's stirrer channel count, preferring options over data."""
    value = entry.options.get(CONF_STIRRER_CHANNEL_COUNT, entry.data.get(CONF_STIRRER_CHANNEL_COUNT))
    return normalize_stirrer_channel_count(value)


def _coerce_total(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _coerce_total_list(values: object, pump_count: int) -> list[float]:
    """Restore volumes, padding missing channels without discarding hidden ones."""
    totals = [_coerce_total(value) for value in values] if isinstance(values, list) else []
    return totals + [0.0] * (pump_count - len(totals))


def _coerce_int_list(values: object, pump_count: int) -> list[int]:
    """Restore integer counters, padding missing channels without discarding hidden ones."""
    cycles: list[int] = []
    if isinstance(values, list):
        for value in values:
            try:
                cycles.append(int(round(float(value))))
            except (TypeError, ValueError, OverflowError):
                cycles.append(0)
    return cycles + [0] * (pump_count - len(cycles))
