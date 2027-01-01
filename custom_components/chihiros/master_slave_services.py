"""Master/slave support: pump programming services and stirrer mirroring.

Home Assistant has no BLE broadcast: the vendor app mirrors a linked stirrer
by broadcasting the pump's ``startWork`` frames to every connected device
(DOSING_CONTROL.md §5/§6.4). This module reproduces that behaviour explicitly:

- ``chihiros.set_dosing_schedule`` / ``chihiros.set_channel_active`` program a
  dosing pump channel and record the write. If a stirrer entry is linked to
  the pump (master), the same write is replayed to the stirrer immediately —
  the equivalent of the app's broadcast.
- ``chihiros.set_stirrer_master`` persists the link on the stirrer's config
  entry (``master_address``; the app's persisted-only bookkeeping) and can
  replay the pump's full recorded programming (``startAsSlave``).
- ``chihiros.mirror_stirrer`` replays the pump's recorded programming onto the
  linked stirrer on demand.
"""

from __future__ import annotations

import asyncio
import datetime
import functools
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util.file import WriteError

from .const import CONF_MASTER_ADDRESS, DOMAIN
from .dose_history import effective_monday_first_frequency
from .dosing import deserialize_points, is_legacy_dosing_pump, serialize_points
from .dosing_services import async_require_pump_channel_control
from .lib.chihiros_led_control.protocol.dosing import (
    DAILY_DOSE_MAX_ML,
    DOSE_VOLUME_MAX_ML,
    DOSING_CHANNEL_MAX,
    DOSING_SCHEDULE_MAX_POINTS,
    DosingMode,
    DosingWorkPoint,
    create_dosing_schedule_command,
    create_reset_dosing_channel_command,
    encode_dose_volume_ml,
)
from .lib.chihiros_led_control.protocol.stirrer import validate_stirrer_work_points
from .models import DosingChihirosData, PendingDosingWrite, StirrerChihirosData
from .runtime import StirrerChihirosClient
from .service_utils import (
    ATTR_ADDRESS,
    ATTR_DEVICE_ID,
    ATTR_ENTRY_ID,
    ATTR_WEEKDAYS,
    DEVICE_SELECTOR_SCHEMA,
    WEEKDAY_VALUES,
    config_entry_for_address,
    finite_float,
    frequency_from_service_data,
    parse_start_minutes,
    pump_channel,
    resolve_service_device,
)
from .stirrer import (
    STIRRER_CHANNEL_MAX,
    async_stop_retiring_channel,
    require_pre_run,
    set_stirrer_pre_run_entities_enabled,
    stirrer_client,
    stored_stirrer_settings,
)
from .stirrer_services import (
    ATTR_ACTIVE,
    ATTR_CHANNEL,
    ATTR_FIRST_SETTING,
    ATTR_FREQUENCY,
)

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_DOSING_SCHEDULE = "set_dosing_schedule"
SERVICE_SET_CHANNEL_ACTIVE = "set_channel_active"
SERVICE_SET_DOSE_DELAY = "set_dose_delay"
SERVICE_SET_VOLUME_ALERT = "set_volume_alert"
SERVICE_RESET_DOSING_CHANNEL = "reset_dosing_channel"
SERVICE_RESET_TOTAL_DOSED = "reset_total_dosed"
SERVICE_SET_DOSING_CHANNEL_COLOR = "set_dosing_channel_color"
SERVICE_SET_STIRRER_MASTER = "set_stirrer_master"
SERVICE_MIRROR_STIRRER = "mirror_stirrer"

ATTR_ENABLED = "enabled"
ATTR_MASTER_DEVICE_ID = "master_device_id"

ATTR_MODE = "mode"
ATTR_POINTS = "points"
ATTR_ENABLE = "enable"
ATTR_COMPENSATE = "compensate"
ATTR_CONFIRM_LEGACY_REPROGRAM = "confirm_legacy_reprogram"
# Kept as an ``ATTR_`` name for the service schema/API; the value is shared with
# the options flow, which stores the same link on the stirrer config entry.
ATTR_MASTER_ADDRESS = CONF_MASTER_ADDRESS
ATTR_MASTER_ENTRY_ID = "master_entry_id"
ATTR_MIRROR = "mirror"
ATTR_DELAY = "delay"
ATTR_DAILY_ML = "daily_ml"

MINUTES_PER_DAY = 24 * 60
DOSE_MODES = ("single", "auto", "free", "timer")
MONDAY_FIRST_SETTINGS_WRITTEN = "monday_first_settings_written"


DOSE_POINT_SCHEMA = vol.Schema(
    {
        vol.Required("start"): vol.Any(str, datetime.time),
        vol.Optional("ml"): vol.All(finite_float, vol.Range(min=0, max=DOSE_VOLUME_MAX_ML)),
        vol.Optional("end"): vol.Any(str, datetime.time),
        vol.Optional("count"): vol.All(vol.Coerce(int), vol.Range(min=1, max=255)),
    }
)

SET_DOSING_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_CHANNEL): vol.All(pump_channel, vol.Range(min=1, max=DOSING_CHANNEL_MAX)),
        vol.Required(ATTR_MODE): vol.All(vol.Lower, vol.In(DOSE_MODES)),
        vol.Required(ATTR_POINTS): vol.All(
            [dict], vol.Length(min=1, max=DOSING_SCHEDULE_MAX_POINTS), [DOSE_POINT_SCHEMA]
        ),
        vol.Exclusive(ATTR_WEEKDAYS, "repeat"): vol.All(list, vol.Length(min=1), [vol.In(WEEKDAY_VALUES)]),
        vol.Exclusive(ATTR_FREQUENCY, "repeat"): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
        vol.Optional(ATTR_ACTIVE): vol.Boolean(),
        vol.Optional(ATTR_COMPENSATE): vol.Boolean(),
        # When omitted, the pump client queries and then uses the channel's cached counter.
        vol.Optional(ATTR_FIRST_SETTING): vol.Boolean(),
        vol.Optional(ATTR_DAILY_ML): vol.All(finite_float, vol.Range(min=0, max=DAILY_DOSE_MAX_ML)),
        vol.Optional("expected"): {
            vol.Required("schedule"): vol.Any(
                None,
                {
                    vol.Required("type"): str,
                    vol.Required("frequency"): vol.Any(None, int),
                    vol.Required("daily_ml"): vol.Any(None, finite_float),
                    vol.Required("points"): [dict],
                },
            ),
            vol.Required("active"): vol.Any(None, vol.Boolean()),
            vol.Required(ATTR_COMPENSATE): vol.Any(None, vol.Boolean()),
            vol.Optional("interruption_count"): vol.All(int, vol.Range(min=0)),
        },
    }
)

SET_CHANNEL_ACTIVE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_CHANNEL): vol.All(pump_channel, vol.Range(min=1, max=DOSING_CHANNEL_MAX)),
        vol.Optional(ATTR_ENABLE): vol.Boolean(),
        vol.Optional(ATTR_COMPENSATE): vol.Boolean(),
        vol.Optional(ATTR_FIRST_SETTING): vol.Boolean(),
        vol.Optional(ATTR_CONFIRM_LEGACY_REPROGRAM): vol.Boolean(),
    }
)

SET_DOSE_DELAY_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Optional(ATTR_ENABLED, default=True): vol.Boolean(),
    }
)

RESET_DOSING_CHANNEL_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_CHANNEL): vol.All(pump_channel, vol.Range(min=1, max=DOSING_CHANNEL_MAX)),
    }
)

MASTER_SELECTOR_SCHEMA = {
    vol.Exclusive(ATTR_MASTER_DEVICE_ID, "master"): vol.All(str, vol.Length(min=1)),
    vol.Exclusive(ATTR_MASTER_ENTRY_ID, "master"): vol.All(str, vol.Length(min=1)),
    vol.Exclusive(ATTR_MASTER_ADDRESS, "master"): vol.All(str, vol.Length(min=1)),
}

SET_STIRRER_MASTER_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        **MASTER_SELECTOR_SCHEMA,
        vol.Optional(ATTR_MIRROR, default=True): vol.Boolean(),
        # None = replay the pump's recorded dose-delay flag (like mirror_stirrer);
        # an explicit value overrides it.
        vol.Optional(ATTR_DELAY): vol.Boolean(),
    }
)

MIRROR_STIRRER_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        # None = replay the recorded dose_delay; an explicit value overrides.
        vol.Optional(ATTR_DELAY): vol.Boolean(),
    }
)


def build_work_points(mode: str, points: list[dict[str, Any]]) -> list[DosingWorkPoint]:
    """Convert service point dicts into timer-mode work points for ``mode``."""
    if mode in ("single", "auto", "timer"):
        return [_volume_point(point) for point in points]
    if mode == "free":
        return [_free_point(point) for point in points]
    raise HomeAssistantError(f"Unknown dosing mode {mode!r}")


def _parse_point_time(point: dict[str, Any], key: str) -> int:
    """Parse one point time, converting validation errors to service errors."""
    try:
        return parse_start_minutes(point[key])
    except vol.Invalid as ex:
        raise HomeAssistantError(f"Invalid {key} time {point.get(key)!r}: {ex}") from ex


def _volume_point(point: dict[str, Any]) -> DosingWorkPoint:
    """Build one single/auto/timer point (``HH:MM`` + volume in mL)."""
    start = _parse_point_time(point, "start")
    if "ml" not in point:
        raise HomeAssistantError(f"Point {point.get('start')!r} needs an 'ml' volume in single/auto/timer mode")
    return DosingWorkPoint(start // 60, start % 60, volume_ml=float(point["ml"]))


def _free_point(point: dict[str, Any]) -> DosingWorkPoint:
    """Build one free-mode point (window + dose count, no volume)."""
    start = _parse_point_time(point, "start")
    if "end" not in point:
        raise HomeAssistantError(f"Point {point.get('start')!r} needs an 'end' time in free mode")
    end = _parse_point_time(point, "end")
    duration = end - start
    if duration <= 0:
        duration += MINUTES_PER_DAY  # windows may wrap past midnight
    count = int(point.get("count", 2))  # 2 = the app's DosingWorkPoint default
    return DosingWorkPoint(start // 60, start % 60, duration_minutes=duration, number=count)


def _linked_stirrers(hass: HomeAssistant, master_address: str) -> list[StirrerChihirosData]:
    """Return loaded stirrer entries whose persisted master is ``master_address``."""
    slaves: list[StirrerChihirosData] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if str(entry.data.get(ATTR_MASTER_ADDRESS, "")).upper() != master_address.upper():
            continue
        data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
        if isinstance(data, StirrerChihirosData):
            slaves.append(data)
    return slaves


def _stirrer_linked_to(hass: HomeAssistant, data: StirrerChihirosData, master_address: str) -> bool:
    """Recheck ownership after waiting for a stirrer's programming lock."""
    entry = _resolve_config_entry(hass, data.device)
    return entry is not None and str(entry.data.get(ATTR_MASTER_ADDRESS, "")).upper() == master_address.upper()


def _resolve_master(hass: HomeAssistant, call_data: dict[str, Any]) -> DosingChihirosData | None:
    """Resolve the master pump from the service data, or None for unlink."""
    if call_data.get(ATTR_MASTER_DEVICE_ID):
        selector = {ATTR_DEVICE_ID: call_data[ATTR_MASTER_DEVICE_ID]}
    elif call_data.get(ATTR_MASTER_ENTRY_ID):
        selector = {ATTR_ENTRY_ID: call_data[ATTR_MASTER_ENTRY_ID]}
    elif call_data.get(ATTR_MASTER_ADDRESS):
        selector = {ATTR_ADDRESS: call_data[ATTR_MASTER_ADDRESS]}
    else:
        return None
    master = resolve_service_device(hass, selector)
    if not isinstance(master, DosingChihirosData):
        raise HomeAssistantError(f"{master.device.name} is not a dosing pump")
    return master


def _ensure_programmable(data: object) -> None:
    """Raise unless the target is a configured dosing-pump data record."""
    if isinstance(data, DosingChihirosData):
        return
    name = getattr(getattr(data, "device", None), "name", data)
    raise HomeAssistantError(f"{name} is not a dosing pump")


def _validate_pump_channel(data: DosingChihirosData, channel: int) -> None:
    """Reject channels the configured pump does not expose."""
    if channel >= data.dosing_totals.pump_count:
        raise HomeAssistantError(f"{data.device.name} has {data.dosing_totals.pump_count} pump channels configured")


def _has_monday_first_settings(setup: dict[str, Any]) -> bool:
    """Tell whether HA has successfully written daily settings in app order."""
    return (
        setup.get(MONDAY_FIRST_SETTINGS_WRITTEN) is True
        and setup.get("dose_per_day_ml") is not None
        and setup.get("frequency") is not None
    )


def _weekday_mask_required(channel: int) -> HomeAssistantError:
    """Explain how to replace an unknown legacy weekday mask."""
    return HomeAssistantError(
        f"Pump channel {channel + 1} needs a Monday-first weekday mask; "
        "use set_dosing_schedule with daily_ml and the intended weekdays before activating it"
    )


def _recorded_schedule(setup: dict[str, Any]) -> tuple[DosingMode | None, list[DosingWorkPoint]]:
    if not setup.get("mode"):
        return None, []
    return DosingMode[setup["mode"].upper()], deserialize_points(setup.get("points", []))


async def _apply_channel_setup(
    stirrer_device: object,
    channel: int,
    setup: dict[str, Any],
    *,
    legacy_pump: bool,
    start_as_slave: bool = False,
) -> None:
    """Mirror channel programming, without installing slots for an inactive legacy pump.

    Omit the daily frame if the pump has no recorded daily settings.
    """
    client = stirrer_client(stirrer_device)
    active = setup["active"]
    compensate = setup["compensate"]
    if legacy_pump and start_as_slave and not _has_monday_first_settings(setup):
        # A dormant, incomplete record can still disable the stirrer, but must not replay old daily settings.
        setup = {}
        start_as_slave = False
    try:
        mode, points = _recorded_schedule(setup) if active or not legacy_pump else (None, [])
        await client.program_channel(
            channel,
            active=active,
            compensate=compensate,
            dose_per_day_ml=setup.get("dose_per_day_ml"),
            frequency=setup.get("frequency", 127),
            is_first_setting=start_as_slave or setup.get("first_setting", True),
            mode=mode,
            points=points,
        )
    except (KeyError, ValueError) as ex:
        raise HomeAssistantError(f"Corrupt programming record for channel {channel + 1}: {ex}") from ex


def _require_mirror_settings(channel: int, setup: dict[str, Any]) -> None:
    """Do not invent either half of the activation frame."""
    if type(setup.get("active")) is not bool or type(setup.get("compensate")) is not bool:
        raise ServiceValidationError(
            f"Pump channel {channel + 1} has unknown enable or compensate state; "
            "use chihiros.set_channel_active to set both before mirroring"
        )


def _validate_replay(channels: dict[int, dict[str, Any]], channel_count: int, *, legacy_pump: bool) -> None:
    """Validate all records that will be replayed before any device writes."""
    for channel, setup in channels.items():
        if not 0 <= channel < channel_count:
            continue
        if setup.get("programming_uncertain"):
            raise ServiceValidationError(
                f"Pump channel {channel + 1} has uncertain programming; "
                "use chihiros.set_dosing_schedule to save a complete schedule before mirroring"
            )
        if legacy_pump and setup.get("active") and not _has_monday_first_settings(setup):
            raise _weekday_mask_required(channel)
        _require_mirror_settings(channel, setup)


async def _replay_master_channel(
    client: StirrerChihirosClient, channel: int, setup: dict[str, Any] | None, *, legacy_pump: bool
) -> None:
    """Replay a master slot or clear timers that its program will not overwrite."""
    if setup is None:
        await _restore_stirrer_channel(client, channel, None)
    elif legacy_pump and not setup.get("active"):
        await client.send_frame(create_reset_dosing_channel_command(client.get_next_msg_id(), channel))
    if setup is not None:
        await _apply_channel_setup(client, channel, setup, legacy_pump=legacy_pump, start_as_slave=True)


async def _replay_recorded_channels(
    master_data: DosingChihirosData,
    stirrer_data: StirrerChihirosData,
    channel_count: int | None,
    clear_count: int | None,
) -> list[int]:
    """Replay recorded pump channels and clear all uncovered physical slots."""
    configured_channels = channel_count or len(stirrer_data.stirrer_states)
    legacy_pump = is_legacy_dosing_pump(master_data.device)
    # Snapshot before awaiting: callers hold the stirrer ownership lock, while
    # pump writes hold their own channel locks before acquiring that lock.
    channels = master_data.dosing_programming.channels
    replay_count = min(configured_channels, master_data.dosing_totals.pump_count)
    _validate_replay(channels, replay_count, legacy_pump=legacy_pump)
    for channel in range(configured_channels, clear_count or 0):
        await async_stop_retiring_channel(stirrer_data, channel)
    client = stirrer_data.device
    standalone_count = min(STIRRER_CHANNEL_MAX, max(stirrer_data.dosing_programming.channels, default=-1) + 1)
    for channel in range(max(configured_channels, clear_count or 0, standalone_count)):
        setup = channels.get(channel) if channel < replay_count else None
        await _replay_master_channel(client, channel, setup, legacy_pump=legacy_pump)
    return [channel + 1 for channel in sorted(channels) if channel >= replay_count]


async def async_mirror_pump_to_stirrer(
    master_data: DosingChihirosData,
    stirrer_data: StirrerChihirosData,
    channel_count: int | None = None,
    *,
    delay: bool | None = None,
    allow_empty: bool = False,
    clear_count: int | None = None,
) -> None:
    """Replay the pump's full recorded programming onto a stirrer (startAsSlave).

    ``delay=None`` (the default) replays the pump's *recorded* dose-delay
    flag (§6.4 mirrors ``master.dose_delay``); an explicit value overrides
    the record.
    """
    tracker = master_data.dosing_programming
    if not tracker.channels and not allow_empty:
        raise HomeAssistantError(
            f"No channel programming recorded for {master_data.device.name}; "
            "program the pump with set_dosing_schedule first"
        )
    if delay is None:
        delay = tracker.device_settings.get("dose_delay")
    stirrer = stirrer_client(stirrer_data.device)
    skipped = await _replay_recorded_channels(
        master_data, stirrer_data, channel_count=channel_count, clear_count=clear_count
    )
    if delay is not None:
        await stirrer.set_dose_delay(delay)
    if skipped:
        _LOGGER.warning(
            "Skipped pump channels %s when mirroring to %s: outside the configured pump or stirrer channels",
            ", ".join(str(channel) for channel in skipped),
            stirrer_data.device.name,
        )


def _channel_stirrers(hass: HomeAssistant, address: str) -> dict[str, StirrerChihirosData]:
    """Find linked stirrers; check their channel count under their ownership lock."""
    return {slave.device.address: slave for slave in _linked_stirrers(hass, address)}


async def _mirror_channel_if_linked(
    hass: HomeAssistant,
    slave: StirrerChihirosData,
    master_data: DosingChihirosData,
    channel: int,
    setup: dict[str, Any],
    *,
    legacy_pump: bool,
) -> None:
    """Write the pump program only if it still owns the stirrer."""
    async with slave.dosing_programming.channel_lock(-1):
        count = slave.mirror_channel_count
        if count is None:
            count = len(slave.stirrer_states)
        if 0 <= channel < min(count, master_data.dosing_totals.pump_count) and _stirrer_linked_to(
            hass, slave, master_data.device.address
        ):
            # The live update has already been accepted by the pump. Slot-only
            # edits do not send a daily frame and must not require its metadata.
            _require_mirror_settings(channel, setup)
            await _apply_channel_setup(slave.device, channel, setup, legacy_pump=legacy_pump)


async def _mirror_to_linked_stirrers(
    hass: HomeAssistant, data: DosingChihirosData, channel: int, setup: dict[str, Any], pending: set[str]
) -> None:
    """Replay one channel write onto every stirrer linked to this pump.

    All slaves are attempted even if one fails; the combined errors are
    raised afterwards so a single unavailable stirrer does not leave the
    others silently un-mirrored.
    """
    failures: list[str] = []
    legacy_pump = is_legacy_dosing_pump(data.device)
    if not pending:
        return
    slaves = _channel_stirrers(hass, data.device.address)
    pending.intersection_update(slaves)
    for address in tuple(pending):
        slave = slaves[address]
        try:
            await _mirror_channel_if_linked(hass, slave, data, channel, setup, legacy_pump=legacy_pump)
        except Exception as ex:  # noqa: BLE001 — collect every failure for the combined error
            failures.append(f"{slave.device.name}: {ex}")
            continue
        pending.remove(address)
    if failures:
        raise HomeAssistantError(f"mirroring channel {channel + 1} failed: " + "; ".join(failures))


async def async_broadcast_frame_to_linked_stirrers(
    hass: HomeAssistant, master_data: DosingChihirosData, frame: bytes | bytearray, action: str, *, channel: int
) -> None:
    """Deliver a pump frame verbatim to every linked stirrer (app broadcast).

    The vendor app sends one ``DataSendEvent``'s frames byte-for-byte to all
    connected devices when a slave is linked (DOSING_CONTROL.md §5) — used
    for manual doses, channel resets, and totals resets, not just
    programming. All slaves are attempted; combined failures raise.
    """
    failures: list[str] = []
    for slave in _linked_stirrers(hass, master_data.device.address):
        try:
            async with slave.dosing_programming.channel_lock(-1):
                count = slave.mirror_channel_count
                if count is None:
                    count = len(slave.stirrer_states)
                if 0 <= channel < min(count, master_data.dosing_totals.pump_count) and _stirrer_linked_to(
                    hass, slave, master_data.device.address
                ):
                    await stirrer_client(slave.device).send_frame(frame)
        except Exception as ex:  # noqa: BLE001 — collect every failure for the combined error
            failures.append(f"{slave.device.name}: {ex}")
    if failures:
        raise HomeAssistantError(
            f"Pump {action} succeeded, but broadcasting to linked stirrers failed: " + "; ".join(failures)
        )


async def _record_and_propagate(
    record: Callable[[], Awaitable[None]], propagate: Callable[[], Awaitable[None]], action: str
) -> None:
    """Finish both post-write steps and report failures without obscuring pump success."""
    failures: list[str] = []
    for label, operation in (("local storage", record), ("linked stirrers", propagate)):
        try:
            await operation()
        except Exception as ex:  # noqa: BLE001 — neither failure should skip the other post-write step
            failures.append(f"{label}: {ex}")
    if failures:
        raise HomeAssistantError(f"Pump {action} succeeded, but " + "; ".join(failures))


async def _record_and_mirror(
    hass: HomeAssistant,
    data: DosingChihirosData,
    channel: int,
    setup: dict[str, Any],
    *,
    schedule_request: Mapping[str, Any] | None = None,
) -> None:
    """Persist and mirror an accepted write, retaining unsuccessful steps."""
    previous = data.pending_writes.get(channel)
    if previous is not None:
        setup = {**previous.setup, **setup}
    pending = PendingDosingWrite(
        setup=data.dosing_programming.history.accepted(setup),
        storage=True,
        stirrers=set(_channel_stirrers(hass, data.device.address)),
        schedule_request=schedule_request,
    )
    data.pending_writes[channel] = pending
    await _retry_dosing_write(hass, data, channel)


async def _retry_dosing_write(hass: HomeAssistant, data: DosingChihirosData, channel: int) -> None:
    pending = data.pending_writes.get(channel)
    if pending is None:
        return

    async def record() -> None:
        if pending.storage:
            await data.dosing_programming.async_record(channel, pending.setup)
            pending.storage = False

    try:
        await _record_and_propagate(
            record,
            functools.partial(_mirror_to_linked_stirrers, hass, data, channel, pending.setup, pending.stirrers),
            "programming",
        )
        del data.pending_writes[channel]
    finally:
        data.coordinator.async_update_listeners()


async def _mirror_dose_delay(hass: HomeAssistant, address: str, enabled: bool) -> None:
    """Attempt the accepted delay setting on every linked stirrer."""
    failures: list[str] = []
    for slave in _linked_stirrers(hass, address):
        try:
            async with slave.dosing_programming.channel_lock(-1):
                if _stirrer_linked_to(hass, slave, address):
                    await stirrer_client(slave.device).set_dose_delay(enabled)
        except Exception as ex:  # noqa: BLE001 — attempt every slave before reporting errors
            failures.append(f"{slave.device.name}: {ex}")
    if failures:
        raise HomeAssistantError("; ".join(failures))


async def _async_pump_schedule_target(hass: HomeAssistant, call: ServiceCall) -> tuple[DosingChihirosData, int]:
    """Resolve and authorize a channel programming action before any writes."""
    data = resolve_service_device(hass, call.data)
    _ensure_programmable(data)
    channel = int(call.data[ATTR_CHANNEL]) - 1
    _validate_pump_channel(data, channel)
    await async_require_pump_channel_control(call, data, channel, platform="switch", part="schedule")
    return data, channel


async def _async_set_dose_delay(hass: HomeAssistant, call: ServiceCall) -> None:
    """Set the pump's dose-delay flag, record it, and mirror it to linked stirrers."""
    data = resolve_service_device(hass, call.data)
    _ensure_programmable(data)
    enabled = bool(call.data[ATTR_ENABLED])
    async with data.dosing_programming.channel_lock(-1):
        await data.device.set_dose_delay(enabled)
        try:
            await _record_and_propagate(
                functools.partial(data.dosing_programming.async_record_device, {"dose_delay": enabled}),
                functools.partial(_mirror_dose_delay, hass, data.device.address, enabled),
                "dose delay",
            )
        finally:
            data.coordinator.async_update_listeners()


async def _async_set_volume_alert(hass: HomeAssistant, call: ServiceCall) -> None:
    """Persist one pump channel's low-container alert preference in Home Assistant."""
    data, channel = await _async_pump_schedule_target(hass, call)
    enabled = bool(call.data[ATTR_ENABLED])
    async with data.dosing_programming.channel_lock(channel):
        try:
            await data.dosing_programming.async_set_volume_alert(channel, enabled)
        finally:
            data.coordinator.async_update_listeners()


async def _async_reset_dosing_channel(hass: HomeAssistant, call: ServiceCall) -> None:
    """Reset one pump channel, drop its record, and broadcast the reset frame."""
    data, channel = await _async_pump_schedule_target(hass, call)
    async with data.dosing_programming.channel_lock(channel):
        async with _observe_pump_programming(data, channel, replaces_schedule=True) as on_submit:
            frame = await data.device.reset_channel(channel, on_submit=on_submit)
        data.pending_writes.pop(channel, None)
        try:
            await _record_and_propagate(
                functools.partial(data.dosing_programming.async_clear_channel, channel),
                functools.partial(
                    async_broadcast_frame_to_linked_stirrers, hass, data, frame, "channel reset", channel=channel
                ),
                "channel reset",
            )
        finally:
            data.coordinator.async_update_listeners()


async def _async_reset_total_dosed(hass: HomeAssistant, call: ServiceCall) -> None:
    """Zero one pump channel's lifetime dosed counter."""
    data, channel = await _async_pump_schedule_target(hass, call)
    async with data.dosing_programming.channel_lock(channel):
        await data.device.reset_total_dosed(channel)
        try:
            await data.coordinator.async_request_status()
        except Exception:  # noqa: BLE001 — reset already succeeded on hardware
            _LOGGER.debug("Failed to refresh dosing status after reset_total_dosed", exc_info=True)
        data.coordinator.async_update_listeners()


async def _async_set_dosing_channel_color(hass: HomeAssistant, call: ServiceCall) -> None:
    """Set one DYTDOSE pump channel's color index (0–255)."""
    data, channel = await _async_pump_schedule_target(hass, call)
    if is_legacy_dosing_pump(data.device):
        raise HomeAssistantError("Channel color is not supported on legacy DYDOSE pumps")
    color = int(call.data["color"])
    await _async_apply_channel_color(data, channel, color)


async def _async_apply_channel_color(data: DosingChihirosData, channel: int, color: int) -> None:
    programming = data.dosing_programming
    async with programming.channel_lock(channel):
        if not programming.channel_color_needs_save(channel, color):
            try:
                await data.device.set_channel_color(channel, color)
            except ValueError as ex:
                raise HomeAssistantError(str(ex)) from ex
        try:
            await programming.async_record_channel_color(channel, color)
        except WriteError as ex:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="pump_color_not_saved") from ex
        finally:
            data.coordinator.async_update_listeners()


def _pump_schedule_frequency(data: dict[str, Any], daily_ml: float | None) -> int | None:
    """Only the daily-volume frame can set weekdays on the pump."""
    if daily_ml is not None:
        return frequency_from_service_data(data)
    if ATTR_WEEKDAYS in data or ATTR_FREQUENCY in data:
        raise HomeAssistantError("Setting weekdays or frequency requires daily_ml")
    return None


@asynccontextmanager
async def _observe_pump_programming(
    data: DosingChihirosData, channel: int, *, replaces_schedule: bool
) -> AsyncIterator[Callable[[], None]]:
    """Persist the recovery state before BLE, without changing the live accepted program."""
    tracker = data.dosing_programming
    unknown: dict[str, Any] = {"active": None, "compensate": None}
    if replaces_schedule:
        unknown.update(
            interruption_count=tracker.channel_record(channel).get("interruption_count", 0) + 1,
            programming_uncertain=True,
            mode=None,
            points=[],
            dose_per_day_ml=None,
            frequency=None,
            monday_first_settings_written=False,
        )
    submitted = False

    def on_submit() -> None:
        nonlocal submitted
        submitted = True

    tracker.interrupted_channels[channel] = unknown
    try:
        try:
            await tracker.async_flush()
        except WriteError as ex:
            raise HomeAssistantError(f"Cannot prepare pump programming in local storage: {ex}") from ex
        try:
            yield on_submit
        except (Exception, asyncio.CancelledError):
            if submitted:
                data.pending_writes.pop(channel, None)
                tracker.history.update(channel, unknown)
                del tracker.interrupted_channels[channel]
                try:
                    await tracker.async_flush()
                except WriteError:
                    _LOGGER.warning("Could not persist interrupted pump history for channel %d", channel + 1)
                data.coordinator.async_update_listeners()
            else:
                # Validation or the counter query failed before any mutation.
                del tracker.interrupted_channels[channel]
                await tracker.async_flush()
            raise
    finally:
        tracker.interrupted_channels.pop(channel, None)


async def _resume_legacy_channel(
    hass: HomeAssistant,
    data: DosingChihirosData,
    channel: int,
    *,
    compensate: bool,
    requested_first_setting: bool | None,
    confirm_reprogram: bool,
) -> None:
    """Reinstall the saved schedule; a state-only write cannot enable a legacy pump."""
    tracker = data.dosing_programming
    setup = tracker.channels.get(channel, {})
    try:
        mode, points = _recorded_schedule(setup)
    except (KeyError, ValueError) as ex:
        raise HomeAssistantError(f"Corrupt programming record for channel {channel + 1}: {ex}") from ex
    if mode is None or not points:
        raise HomeAssistantError(f"No stored schedule for pump channel {channel + 1}; use set_dosing_schedule first")
    if not _has_monday_first_settings(setup):
        raise _weekday_mask_required(channel)
    if setup.get("active") is True and compensate != setup.get("compensate") and not confirm_reprogram:
        raise ServiceValidationError(
            "Changing interrupt compensation may pause remaining doses until midnight; set confirm_legacy_reprogram"
        )
    try:
        async with _observe_pump_programming(data, channel, replaces_schedule=True) as on_submit:
            first_setting = await data.device.program_channel(
                channel,
                active=True,
                compensate=compensate,
                dose_per_day_ml=setup["dose_per_day_ml"],
                frequency=setup["frequency"],
                is_first_setting=requested_first_setting,
                mode=mode,
                points=points,
                on_submit=on_submit,
            )
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    setup.update(active=True, compensate=compensate, first_setting=first_setting)
    await _record_and_mirror(hass, data, channel, setup)


def saved_dosing_schedule(record: dict[str, Any], legacy_pump: bool) -> dict[str, Any] | None:
    """Project the accepted record into the schedule exposed by the switch."""
    mode = record.get("mode")
    if not mode:
        return None
    return {
        "type": mode,
        "frequency": effective_monday_first_frequency(record, legacy_pump),
        "daily_ml": record.get("dose_per_day_ml"),
        "points": [point.copy() for point in record.get("points", [])],
    }


async def _async_set_dosing_schedule(hass: HomeAssistant, call: ServiceCall) -> None:
    """Program one pump channel and mirror it to linked stirrers."""
    data, channel = await _async_pump_schedule_target(hass, call)
    async with data.dosing_programming.channel_lock(channel):
        expected = call.data.get("expected")
        if expected is not None:
            pending = data.pending_writes.get(channel)
            if pending is not None and pending.schedule_request == call.data:
                # The pump already accepted this exact draft, so only retry unfinished follow-up work.
                await _retry_dosing_write(hass, data, channel)
                return
            record = data.dosing_programming.channel_record(channel)
            if (
                expected["schedule"] != saved_dosing_schedule(record, is_legacy_dosing_pump(data.device))
                or expected["active"] != record.get("active")
                or expected[ATTR_COMPENSATE] != record.get(ATTR_COMPENSATE)
                or (
                    "interruption_count" in expected
                    and expected["interruption_count"] != record.get("interruption_count", 0)
                )
            ):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="pump_schedule_stale")
        await _async_program_dosing_schedule(hass, data, channel, call.data)


def _same_dosing_program(record: dict[str, Any], setup: dict[str, Any]) -> bool:
    def point_time(point: dict[str, Any]) -> tuple[int, int]:
        return point["start_hour"], point["start_minute"]

    keys = ("active", "compensate", "mode", "dose_per_day_ml", "frequency")
    return all(record.get(key) == setup[key] for key in keys) and sorted(
        record.get("points", ()), key=point_time
    ) == sorted(setup["points"], key=point_time)


async def _async_program_dosing_schedule(
    hass: HomeAssistant,
    data: DosingChihirosData,
    channel: int,
    request: dict[str, Any],
) -> None:
    """Program, record and mirror one replacement with the channel lock held."""
    mode = request[ATTR_MODE]
    points = build_work_points(mode, request[ATTR_POINTS])
    daily_ml = request.get(ATTR_DAILY_ML)
    frequency = _pump_schedule_frequency(request, daily_ml)
    record = data.dosing_programming.channel_record(channel)
    active, compensate = _schedule_activation(data, channel, request, record)

    def wire_volume(volume: float) -> float:
        high, low = encode_dose_volume_ml(volume)
        return (high * 256 + low) / 10

    recorded_points = serialize_points(points)
    if mode != "free":
        for point in recorded_points:
            point["volume_ml"] = wire_volume(point["volume_ml"])
    setup: dict[str, Any] = {
        "active": active,
        "compensate": compensate,
        "programming_uncertain": False,
        "mode": mode,
        "points": recorded_points,
        "dose_per_day_ml": wire_volume(daily_ml) if daily_ml is not None else None,
        "frequency": frequency,
    }
    if (
        channel in data.pending_writes
        and request.get(ATTR_FIRST_SETTING) is None
        and _has_current_dosing_draft(data, record, setup)
    ):
        await _retry_dosing_write(hass, data, channel)
        return
    try:
        async with _observe_pump_programming(data, channel, replaces_schedule=True) as on_submit:
            first_setting = await data.device.program_channel(
                channel,
                active=active,
                compensate=compensate,
                dose_per_day_ml=daily_ml,
                frequency=frequency,
                is_first_setting=request.get(ATTR_FIRST_SETTING),
                mode=DosingMode[mode.upper()],
                points=points,
                on_submit=on_submit,
            )
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    _update_dosing_daily_record(setup, first_setting)
    await _record_and_mirror(hass, data, channel, setup, schedule_request=request if "expected" in request else None)


def _schedule_activation(
    data: DosingChihirosData, channel: int, request: dict[str, Any], record: dict[str, Any]
) -> tuple[bool, bool]:
    """Preserve both companion fields, including explicitly disabled settings."""
    active = request.get(ATTR_ACTIVE, record.get("active"))
    if record.get("programming_uncertain") and request.get(ATTR_DAILY_ML) is None:
        raise ServiceValidationError(
            f"Pump channel {channel + 1} has uncertain programming; "
            "use chihiros.set_dosing_schedule with daily_ml to save a complete schedule"
        )
    if (
        is_legacy_dosing_pump(data.device)
        and request.get(ATTR_DAILY_ML) is None
        and active
        and not _has_monday_first_settings(record)
    ):
        raise _weekday_mask_required(channel)
    compensate = request.get(ATTR_COMPENSATE, record.get("compensate"))
    if compensate is None:
        raise ServiceValidationError("Set compensate using chihiros.set_dosing_schedule")
    if active is None:
        raise ServiceValidationError("Set active using chihiros.set_dosing_schedule")
    return active, compensate


def _update_dosing_daily_record(setup: dict[str, Any], first_setting: bool | None) -> None:
    if first_setting is None:
        del setup["dose_per_day_ml"], setup["frequency"]
    else:
        setup.update({MONDAY_FIRST_SETTINGS_WRITTEN: True, "first_setting": first_setting})


def _has_current_dosing_draft(data: DosingChihirosData, record: dict[str, Any], setup: dict[str, Any]) -> bool:
    """Only skip a legacy rewrite when its recorded weekdays use the current encoding."""
    return _same_dosing_program(record, setup) and (
        not is_legacy_dosing_pump(data.device) or _has_monday_first_settings(record)
    )


async def _async_set_channel_active(hass: HomeAssistant, call: ServiceCall) -> None:
    """Enable or disable a pump channel and mirror it to linked stirrers."""
    data, channel = await _async_pump_schedule_target(hass, call)
    flag = call.data.get(ATTR_FIRST_SETTING)
    async with data.dosing_programming.channel_lock(channel):
        record = data.dosing_programming.channels.get(channel, {})
        active = call.data.get(ATTR_ENABLE, record.get("active"))
        compensate = call.data.get(ATTR_COMPENSATE, record.get("compensate"))
        if active is None or compensate is None or (ATTR_ENABLE not in call.data and ATTR_COMPENSATE not in call.data):
            raise ServiceValidationError("Set both enable and compensate using chihiros.set_channel_active")
        if ATTR_ENABLE not in call.data and flag is None and compensate == record.get("compensate"):
            await _retry_dosing_write(hass, data, channel)
            return
        if active and record.get("programming_uncertain"):
            raise ServiceValidationError("Save the complete program using chihiros.set_dosing_schedule before enabling")
        legacy = is_legacy_dosing_pump(data.device)
        if active and legacy:
            await _resume_legacy_channel(
                hass,
                data,
                channel,
                compensate=compensate,
                requested_first_setting=flag,
                confirm_reprogram=call.data.get(ATTR_CONFIRM_LEGACY_REPROGRAM, False),
            )
            return
        if flag is not None:
            raise HomeAssistantError("first_setting only applies when enabling a legacy pump with daily settings")
        async with _observe_pump_programming(data, channel, replaces_schedule=legacy) as on_submit:
            await data.device.set_channel_active(channel, active=active, compensate=compensate, on_submit=on_submit)
        setup = {"active": active, "compensate": compensate}
        await _record_and_mirror(hass, data, channel, setup)


def async_register_pump_services(hass: HomeAssistant) -> None:
    """Register the dosing pump programming services."""

    def register(service: str, handler: Callable[..., Any], schema: vol.Schema) -> None:
        if not hass.services.has_service(DOMAIN, service):
            hass.services.async_register(DOMAIN, service, handler, schema=schema)

    register(
        SERVICE_SET_DOSING_SCHEDULE,
        functools.partial(_async_set_dosing_schedule, hass),
        schema=SET_DOSING_SCHEDULE_SCHEMA,
    )
    register(
        SERVICE_SET_CHANNEL_ACTIVE, functools.partial(_async_set_channel_active, hass), schema=SET_CHANNEL_ACTIVE_SCHEMA
    )
    if not hass.services.has_service(DOMAIN, SERVICE_SET_DOSE_DELAY):
        async_register_admin_service(
            hass,
            DOMAIN,
            SERVICE_SET_DOSE_DELAY,
            functools.partial(_async_set_dose_delay, hass),
            schema=SET_DOSE_DELAY_SCHEMA,
        )
    register(
        SERVICE_RESET_DOSING_CHANNEL,
        functools.partial(_async_reset_dosing_channel, hass),
        schema=RESET_DOSING_CHANNEL_SCHEMA,
    )
    register(
        SERVICE_RESET_TOTAL_DOSED,
        functools.partial(_async_reset_total_dosed, hass),
        schema=RESET_DOSING_CHANNEL_SCHEMA,
    )
    register(
        SERVICE_SET_VOLUME_ALERT,
        functools.partial(_async_set_volume_alert, hass),
        schema=vol.Schema(
            {
                **DEVICE_SELECTOR_SCHEMA,
                vol.Required(ATTR_CHANNEL): vol.All(pump_channel, vol.Range(min=1, max=DOSING_CHANNEL_MAX)),
                vol.Required(ATTR_ENABLED): vol.Boolean(),
            }
        ),
    )
    register(
        SERVICE_SET_DOSING_CHANNEL_COLOR,
        functools.partial(_async_set_dosing_channel_color, hass),
        schema=vol.Schema(
            {
                **DEVICE_SELECTOR_SCHEMA,
                vol.Required(ATTR_CHANNEL): vol.All(pump_channel, vol.Range(min=1, max=DOSING_CHANNEL_MAX)),
                vol.Required("color"): vol.All(vol.Coerce(int), vol.Range(min=0, max=255)),
            }
        ),
    )


def async_remove_pump_services(hass: HomeAssistant) -> None:
    """Remove the dosing pump programming services."""
    for service in (
        SERVICE_SET_DOSING_SCHEDULE,
        SERVICE_SET_CHANNEL_ACTIVE,
        SERVICE_SET_DOSE_DELAY,
        SERVICE_SET_VOLUME_ALERT,
        SERVICE_RESET_DOSING_CHANNEL,
        SERVICE_RESET_TOTAL_DOSED,
        SERVICE_SET_DOSING_CHANNEL_COLOR,
    ):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)


def _resolve_config_entry(hass: HomeAssistant, device: object) -> ConfigEntry | None:
    """Find the config entry whose device is ``device`` (matched by address)."""
    address = getattr(device, "address", None)
    if address is None:
        return None
    return config_entry_for_address(hass, str(address))


def _require_config_entry(hass: HomeAssistant, data: DosingChihirosData | StirrerChihirosData) -> ConfigEntry:
    """Return the config entry for a resolved device, raising when absent."""
    entry = _resolve_config_entry(hass, data.device)
    if entry is None:
        raise HomeAssistantError(f"Config entry for {data.device.name} not found")
    return entry


def _resolve_stirrer_target(hass: HomeAssistant, call: ServiceCall) -> tuple[StirrerChihirosData, ConfigEntry]:
    """Resolve a stirrer service target and its config entry."""
    data = resolve_service_device(hass, call.data)
    if not isinstance(data, StirrerChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a magnetic stirrer")
    return data, _require_config_entry(hass, data)


def _validate_standalone_setup(setup: dict[str, Any], *, pre_seconds: int) -> tuple[list[DosingWorkPoint], int]:
    """Validate a saved schedule before making any destructive writes."""
    mode, points = _recorded_schedule(setup)
    if mode != DosingMode.TIMER or not points:
        raise ValueError("missing standalone timer schedule")
    validate_stirrer_work_points(points, pre_seconds=pre_seconds)
    # Exercise the actual timer encoder before clearing any existing slots.
    create_dosing_schedule_command((0, 0), 0, DosingMode.TIMER, points)
    frequency = setup.get("frequency", 127)
    if isinstance(frequency, bool) or not isinstance(frequency, int) or not 0 <= frequency <= 255:
        raise ValueError("invalid standalone schedule frequency")
    return points, frequency


async def _restore_stirrer_channel(
    client: StirrerChihirosClient, channel: int, program: tuple[bool, list[DosingWorkPoint], int] | None
) -> None:
    """Restore a standalone timer or remove the mirrored slots."""
    if program is None or not program[0]:
        # Inactive standalone writes do not replace timer slots. Reset first
        # so a later activation cannot resurrect a mirrored pump schedule.
        await client.program_channel(channel, active=False)
        await client.send_frame(create_reset_dosing_channel_command(client.get_next_msg_id(), channel))
    if program is not None:
        active, points, frequency = program
        await client.set_stir_schedule(channel, points, frequency=frequency, active=active)


async def _recover_master_channels(
    data: StirrerChihirosData, master: DosingChihirosData | None, touched: range
) -> list[str]:
    """Attempt to return each touched channel to the still-linked master."""
    if master is None:
        return ["linked master is not loaded"]
    legacy = is_legacy_dosing_pump(master.device)
    owned_count = data.mirror_channel_count or len(data.stirrer_states)
    channels = master.dosing_programming.channels
    replay_count = min(owned_count, master.dosing_totals.pump_count)
    failures: list[str] = []
    for channel in touched:
        setup = channels.get(channel) if channel < replay_count else None
        try:
            if setup is not None:
                _validate_replay({channel: setup}, replay_count, legacy_pump=legacy)
            await _replay_master_channel(data.device, channel, setup, legacy_pump=legacy)
        except Exception as err:  # noqa: BLE001 — attempt recovery of every touched channel
            failures.append(f"channel {channel + 1}: {err}")
    return failures


def _standalone_programs(
    data: StirrerChihirosData, channel_count: int
) -> dict[int, tuple[bool, list[DosingWorkPoint], int]]:
    """Validate every saved timer before clearing even one mirrored channel."""
    programs = {}
    settings = data.dosing_programming.device_settings
    for channel, setup in data.dosing_programming.channels.items():
        if channel >= channel_count or not setup:
            continue
        # The options flow can expand the channel count while unlinking.
        pair = stored_stirrer_settings(settings, channel)
        seconds = require_pre_run(pair[0] if pair else None, channel)
        try:
            points, frequency = _validate_standalone_setup(setup, pre_seconds=seconds)
        except (KeyError, TypeError, ValueError, OverflowError) as err:
            raise HomeAssistantError(f"Corrupt standalone programming for channel {channel + 1}: {err}") from err
        programs[channel] = (bool(setup.get("active")), points, frequency)
    return programs


async def async_restore_standalone_stirrer(
    data: StirrerChihirosData, channel_count: int, master: DosingChihirosData | None
) -> None:
    """Restore retained timers and clear retired channels before hiding their controls."""
    programs = _standalone_programs(data, channel_count)
    old_count = data.mirror_channel_count or len(data.stirrer_states)
    for channel in range(channel_count, old_count):
        await async_stop_retiring_channel(data, channel)
    for channel in range(max(old_count, channel_count)):
        try:
            await _restore_stirrer_channel(data.device, channel, programs.get(channel))
        except Exception as err:
            failures = await _recover_master_channels(data, master, range(channel + 1))
            if failures:
                raise HomeAssistantError(
                    f"Standalone restore failed: {err}; master recovery failed: {'; '.join(failures)}"
                ) from err
            if isinstance(err, KeyError | ValueError):
                raise HomeAssistantError(f"Corrupt standalone programming for channel {channel + 1}: {err}") from err
            raise


async def _async_set_stirrer_master(hass: HomeAssistant, call: ServiceCall) -> None:
    """Link a stirrer to a master pump (or unlink) and optionally mirror."""
    data, entry = _resolve_stirrer_target(hass, call)
    master = _resolve_master(hass, call.data)
    async with data.dosing_programming.channel_lock(-1):
        if master is None:
            if not entry.data.get(ATTR_MASTER_ADDRESS):
                return
            master_address = str(entry.data[ATTR_MASTER_ADDRESS])
            master_entry = config_entry_for_address(hass, master_address)
            linked_master = hass.data.get(DOMAIN, {}).get(master_entry.entry_id) if master_entry else None
            await async_restore_standalone_stirrer(
                data, len(data.stirrer_states), linked_master if isinstance(linked_master, DosingChihirosData) else None
            )
            stored = {key: value for key, value in entry.data.items() if key != ATTR_MASTER_ADDRESS}
        else:
            if call.data[ATTR_MIRROR]:
                await async_mirror_pump_to_stirrer(master, data, delay=call.data.get(ATTR_DELAY), allow_empty=True)
            stored = {**entry.data, ATTR_MASTER_ADDRESS: master.device.address}
        hass.config_entries.async_update_entry(entry, data=stored)
        data.coordinator.async_update_listeners()
        set_stirrer_pre_run_entities_enabled(hass, data.device.address, len(data.stirrer_states), enabled=True)


async def _async_mirror_stirrer(hass: HomeAssistant, call: ServiceCall) -> None:
    """Replay the linked pump's programming onto the stirrer."""
    data, entry = _resolve_stirrer_target(hass, call)
    async with data.dosing_programming.channel_lock(-1):
        master_address = str(entry.data.get(ATTR_MASTER_ADDRESS, ""))
        if not master_address:
            raise HomeAssistantError(f"{data.device.name} has no master pump linked")
        master = resolve_service_device(hass, {ATTR_ADDRESS: master_address})
        if not isinstance(master, DosingChihirosData):
            raise HomeAssistantError(f"Linked master {master.device.name} is not a dosing pump")
        await async_mirror_pump_to_stirrer(master, data, delay=call.data.get(ATTR_DELAY))


def async_register_stirrer_link_services(hass: HomeAssistant) -> None:
    """Register the stirrer master/link services."""
    if not hass.services.has_service(DOMAIN, SERVICE_SET_STIRRER_MASTER):
        async_register_admin_service(
            hass,
            DOMAIN,
            SERVICE_SET_STIRRER_MASTER,
            functools.partial(_async_set_stirrer_master, hass),
            schema=SET_STIRRER_MASTER_SCHEMA,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_MIRROR_STIRRER):
        async_register_admin_service(
            hass,
            DOMAIN,
            SERVICE_MIRROR_STIRRER,
            functools.partial(_async_mirror_stirrer, hass),
            schema=MIRROR_STIRRER_SCHEMA,
        )


def async_remove_stirrer_link_services(hass: HomeAssistant) -> None:
    """Remove the stirrer master/link services."""
    for service in (SERVICE_SET_STIRRER_MASTER, SERVICE_MIRROR_STIRRER):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
