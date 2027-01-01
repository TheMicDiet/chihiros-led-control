"""Magnetic-stirrer support: capability check and Home Assistant entities.

The stirrer (``DYMIXR``, app device type ``MagStirrer``) speaks the dosing
pump protocol in timer mode (``chihiros_xapk/DOSING_CONTROL.md`` §6). The
device sends no notifications that the vendor app parses (§6.5 — its UI is
fire-and-forget), so every stirrer entity is optimistic and restored across
Home Assistant restarts, mirroring the app's own behaviour of showing the
locally persisted model state.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, cast

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util.file import WriteError

from .const import CONF_MASTER_ADDRESS, DOMAIN
from .dosing import deserialize_points
from .entity import ChihirosCoordinatorEntity, chihiros_unique_id
from .lib.chihiros_led_control.models import DeviceKind
from .lib.chihiros_led_control.protocol.stirrer import (
    STIRRER_MAX_SECONDS,
    STIRRER_MAX_SPEED,
    stirrer_seconds_for_dosage,
    validate_stirrer_work_points,
)
from .models import StirrerChannelState, StirrerChihirosData
from .runtime import StirrerChihirosClient

_LOGGER = logging.getLogger(__name__)

# Chihiros magnetic stirrers expose up to 4 physical channels.
STIRRER_CHANNEL_MAX = 4
CONF_STIRRER_CHANNEL_COUNT = "stirrer_channel_count"
STIRRER_CHANNEL_COUNT_OPTIONS = (2, 4)


def normalize_stirrer_channel_count(value: object) -> int:
    """Return a supported stirrer channel count, defaulting to all channels."""
    try:
        count = int(value)
    except (TypeError, ValueError):
        return STIRRER_CHANNEL_MAX
    return count if count in STIRRER_CHANNEL_COUNT_OPTIONS else STIRRER_CHANNEL_MAX


def entry_stirrer_channel_count(entry: ConfigEntry) -> int:
    """Return the configured stirrer channel count."""
    value = entry.options.get(CONF_STIRRER_CHANNEL_COUNT, entry.data.get(CONF_STIRRER_CHANNEL_COUNT))
    return normalize_stirrer_channel_count(value)


def is_stirrer_capable(device: object) -> bool:
    """Return whether a runtime client or model is a magnetic stirrer."""
    candidate = getattr(device, "device_kind", None)
    return candidate is DeviceKind.MAG_STIRRER or candidate == DeviceKind.MAG_STIRRER.value


def stirrer_client(device: object) -> StirrerChihirosClient:
    """Return the device as a stirrer client, raising if it is not one."""
    if not is_stirrer_capable(device):
        raise HomeAssistantError(f"{getattr(device, 'name', device)} is not a magnetic stirrer")
    return cast(StirrerChihirosClient, device)


def stored_stirrer_settings(settings: dict[str, Any], channel: int) -> tuple[int, int] | None:
    """Load only complete settings recorded after a successful paired write."""
    pair = settings.get(f"stirrer_{channel}")
    if not isinstance(pair, dict):
        return None
    seconds, speed = pair.get("pre_seconds"), pair.get("speed")
    if type(seconds) is not int or not 0 <= seconds <= STIRRER_MAX_SECONDS:
        return None
    if type(speed) is not int or not 0 <= speed <= STIRRER_MAX_SPEED:
        return None
    return seconds, speed


def stirrer_states(settings: dict[str, Any], count: int) -> list[StirrerChannelState]:
    """Restore channel settings without relying on enabled number entities."""
    states = [StirrerChannelState() for _ in range(count)]
    for channel, state in enumerate(states):
        if pair := stored_stirrer_settings(settings, channel):
            state.pre_seconds, state.speed = pair
    return states


def require_pre_run(seconds: int | None, channel: int) -> int:
    """Never validate timer duration or overlap against an assumed zero."""
    if seconds is None:
        raise ServiceValidationError(
            f"Set speed and pre-run for channel {channel + 1} using chihiros.set_stirrer_settings"
        )
    return seconds


def _stir_uncertain_signal(address: str, channel: int) -> str:
    return f"{DOMAIN}_stir_uncertain_{address.lower()}_{channel}"


def require_stirrer_channel(data: StirrerChihirosData, channel: int) -> None:
    """Reject writes to channels being retired or already retired."""
    count = data.active_channel_count
    if channel >= count:
        raise ServiceValidationError(f"{data.device.name} has {count} stir channels configured")


def publish_stirrer_running(data: StirrerChihirosData, channel: int, running: bool | None) -> None:
    """Publish a confirmed or ambiguous motor command immediately."""
    data.stirrer_states[channel].running = running is True
    async_dispatcher_send(data.coordinator.hass, _stir_uncertain_signal(data.device.address, channel), running)


async def async_stop_retiring_channel(data: StirrerChihirosData, channel: int) -> None:
    """Stop a retiring motor under its state lock while ownership is held."""
    async with data.stirrer_states[channel].lock:
        try:
            await data.device.stir(channel, False)
        except BaseException:
            publish_stirrer_running(data, channel, None)
            raise
        publish_stirrer_running(data, channel, False)


async def async_write_stirrer_settings(data: StirrerChihirosData, channel: int, seconds: int, speed: int) -> None:
    """Send and persist the pair while the caller holds the channel state lock."""
    state = data.stirrer_states[channel]
    restart = state.running and state.speed != speed
    if restart:
        # A partial or cancelled stop/settings/start batch leaves the motor unknown.
        state.running = False
    try:
        await data.device.set_pre_second(channel, seconds, speed, restart=restart)
    except (Exception, asyncio.CancelledError) as ex:
        if restart:
            async_dispatcher_send(data.coordinator.hass, _stir_uncertain_signal(data.device.address, channel))
        if isinstance(ex, asyncio.CancelledError):
            raise
        raise HomeAssistantError(f"Failed to set stirrer settings: {ex}") from ex
    if restart:
        state.running = True
    state.pre_seconds, state.speed = seconds, speed
    try:
        pair = {"pre_seconds": seconds, "speed": speed}
        await data.dosing_programming.async_record_device({f"stirrer_{channel}": pair})
    except WriteError as ex:
        raise HomeAssistantError(f"Stirrer settings were applied but could not be saved: {ex}") from ex
    finally:
        data.coordinator.async_update_listeners()


def async_remove_excess_stirrer_entities(
    hass: HomeAssistant, entry: ConfigEntry, address: str, channel_count: int
) -> None:
    """Remove stirrer entities beyond the configured channel count (including legacy channels 5–8)."""
    registry = er.async_get(hass)
    prefix = f"{address}_stir_channel_"
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not registry_entry.unique_id.startswith(prefix):
            continue
        channel_number, _, _ = registry_entry.unique_id.removeprefix(prefix).partition("_")
        if channel_number.isdigit() and int(channel_number) > channel_count:
            registry.async_remove(registry_entry.entity_id)


def set_stirrer_pre_run_entities_enabled(
    hass: HomeAssistant, address: str, channel_count: int, *, enabled: bool
) -> None:
    """Enable or disable a stirrer's pre-run numbers.

    Pre-run entities are enabled by default in both standalone and linked modes.
    Calling this with ``enabled=True`` migrates integration-disabled entries from
    older versions without overriding entities a user disabled manually.
    """
    registry = er.async_get(hass)
    for channel in range(1, channel_count + 1):
        unique_id = chihiros_unique_id(address, f"stir_channel_{channel}_pre_run")
        entity_id = registry.async_get_entity_id("number", DOMAIN, unique_id)
        if entity_id is None:
            continue
        entity_entry = registry.async_get(entity_id)
        if entity_entry is None:
            continue
        if enabled:
            if entity_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
                registry.async_update_entity(entity_id, disabled_by=None)
        elif entity_entry.disabled_by is None:
            registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.INTEGRATION)


def _stirrer_master(entity: ChihirosCoordinatorEntity) -> str | None:
    """Return the linked master pump address for a stirrer entity, if any."""
    registry_entry = entity.registry_entry
    entry = entity.hass.config_entries.async_get_entry(registry_entry.config_entry_id) if registry_entry else None
    master = entry.data.get(CONF_MASTER_ADDRESS) if entry else None
    return str(master) if master else None


def _channel_states(chihiros_data: StirrerChihirosData) -> list[StirrerChannelState]:
    """Return the per-channel state list for a configured stirrer."""
    if not chihiros_data.stirrer_states:
        raise HomeAssistantError(f"{chihiros_data.device.name} has no stirrer channels configured")
    return chihiros_data.stirrer_states


def _schedule_attributes(entity: ChihirosCoordinatorEntity, data: StirrerChihirosData, channel: int) -> dict[str, Any]:
    """Expose the master link and locally recorded standalone timer schedule."""
    master = _stirrer_master(entity)
    record = data.dosing_programming.channel_record(channel)
    if not record or master:
        return {"stirrer_master": master, "saved_stir_schedule": None}
    points = [
        {
            "start": f"{int(point['start_hour']):02d}:{int(point['start_minute']):02d}",
            "seconds": max(1, round(stirrer_seconds_for_dosage(float(point["volume_ml"])))),
        }
        for point in (record.get("points") or [])
        if "start_hour" in point and "start_minute" in point and "volume_ml" in point
    ]
    return {
        "stirrer_master": master,
        "saved_stir_schedule": {
            "active": bool(record.get("active", True)),
            "frequency": int(record.get("frequency", 127)),
            "points": points,
        },
    }


class ChihirosStirSwitch(
    ChihirosCoordinatorEntity,
    SwitchEntity,
    RestoreEntity,
):
    """Switch to manually start/stop one stir channel (app's ``tempRun``).

    State is optimistic: the device confirms nothing back, and the vendor app
    likewise only shows its persisted model (§6.5). The restored value is not
    re-sent on Home Assistant restart — the device keeps running its own
    schedule regardless of this switch. Availability follows the coordinator's
    bluetooth reachability so automations can react to the device going away.
    """

    _attr_translation_key = "stir_channel"
    _attr_is_on = False

    def __init__(self, device: StirrerChihirosClient, chihiros_data: StirrerChihirosData, channel: int) -> None:
        """Initialize the stir switch for one channel."""
        super().__init__(chihiros_data, f"stir_channel_{channel + 1}")
        self._device = device
        self._chihiros_data = chihiros_data
        self._state = _channel_states(chihiros_data)[channel]
        self._channel = channel
        channel_number = channel + 1
        self._attr_translation_placeholders = {"channel": str(channel_number)}

    async def async_added_to_hass(self) -> None:
        """Restore the last known optimistic state without re-sending it."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                _stir_uncertain_signal(self._chihiros_data.device.address, self._channel),
                self._async_mark_uncertain,
            )
        )
        if last_state := await self.async_get_last_state():
            # A restored command is not evidence that the motor is still running.
            self._attr_is_on = last_state.state == "on" if last_state.state in ("on", "off") else None

    @callback
    def _async_mark_uncertain(self, running: bool | None = None) -> None:
        self._attr_is_on = running
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the master link and the locally recorded standalone timer schedule."""
        return _schedule_attributes(self, self._chihiros_data, self._channel)

    async def async_turn_on(self, **kwargs: object) -> None:
        """Start stirring the channel (unlimited duration)."""
        await self._apply(True)

    async def async_turn_off(self, **kwargs: object) -> None:
        """Stop stirring the channel."""
        await self._apply(False)

    async def _apply(self, on: bool) -> None:
        """Serialize start/stop with configuration and commit after success."""
        async with self._state.lock:
            require_stirrer_channel(self._chihiros_data, self._channel)
            client = stirrer_client(self._device)
            # A failed or cancelled command may already have reached the device.
            self._state.running = False
            try:
                await client.stir(self._channel, on)
            except asyncio.CancelledError:
                self._attr_is_on = None
                self.async_write_ha_state()
                raise
            except Exception as ex:
                self._attr_is_on = None
                self.async_write_ha_state()
                raise HomeAssistantError(f"Failed to {'start' if on else 'stop'} {self.name}") from ex
            self._state.running = on
            self._attr_is_on = on
            self.async_write_ha_state()


class ChihirosStirNumberBase(ChihirosCoordinatorEntity, NumberEntity):
    """Base for the per-channel stir speed and pre-run numbers.

    Both values ride on one ``(0xA5, 42)`` frame (``stirrerPreSecond``), so
    every write sends the shared current state for both. State is optimistic
    and restored across restarts without re-sending (§6.5).
    """

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_step = 1

    _unique_id_suffix = ""

    def __init__(self, chihiros_data: StirrerChihirosData, channel: int) -> None:
        """Initialize the number for one stir channel."""
        super().__init__(chihiros_data, f"stir_channel_{channel + 1}_{self._unique_id_suffix}")
        self._chihiros_data = chihiros_data
        self._state = _channel_states(chihiros_data)[channel]
        self._channel = channel
        channel_number = channel + 1
        self._attr_translation_placeholders = {"channel": str(channel_number)}

    def _read_state(self) -> int | None:
        """Return this number's value from the shared channel state."""
        raise NotImplementedError

    def _paired_values(self, value: int) -> tuple[int | None, int | None]:
        """Return the proposed pre-run and speed without changing committed state."""
        raise NotImplementedError

    @property
    def native_value(self) -> float | None:
        """Return the current optimistic value."""
        value = self._read_state()
        return float(value) if value is not None else None

    async def async_set_native_value(self, value: float) -> None:
        """Write the value to the device and update the shared state."""
        # Speed and pre-run share one (0xA5, 42) frame: serialize concurrent
        # writes so the second frame always carries both committed values.
        async with self._state.lock:
            require_stirrer_channel(self._chihiros_data, self._channel)
            clamped = int(min(max(value, self.native_min_value), self.native_max_value))
            seconds, speed = self._paired_values(clamped)
            if seconds is None or speed is None:
                raise ServiceValidationError(
                    "Set both pre-run and speed using the chihiros.set_stirrer_settings action first"
                )
            await async_write_stirrer_settings(self._chihiros_data, self._channel, seconds, speed)


class ChihirosStirSpeedNumber(ChihirosStirNumberBase):
    """Number entity for one channel's app stir-speed setting (0-20)."""

    _attr_native_max_value = STIRRER_MAX_SPEED
    _unique_id_suffix = "speed"
    _attr_translation_key = "stir_speed"

    def _read_state(self) -> int | None:
        """Return the channel's stir speed."""
        return self._state.speed

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the channel's schedule even when its switch is disabled."""
        return _schedule_attributes(self, self._chihiros_data, self._channel)

    def _paired_values(self, value: int) -> tuple[int | None, int | None]:
        """Pair the requested speed with the committed pre-run duration."""
        return self._state.pre_seconds, value


class ChihirosStirPreRunNumber(ChihirosStirNumberBase):
    """Number entity for one channel's pre-stir time (0-999 s, app bound).

    Matches the vendor app's channel detail screen, which exposes pre-run in
    both standalone and linked modes.
    """

    _attr_native_max_value = 999
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_entity_registry_enabled_default = True
    _unique_id_suffix = "pre_run"
    _attr_translation_key = "stir_pre_run"

    def __init__(self, chihiros_data: StirrerChihirosData, channel: int) -> None:
        """Keep the saved timers available for pre-run validation."""
        super().__init__(chihiros_data, channel)
        self._programming = chihiros_data.dosing_programming

    async def async_set_native_value(self, value: float) -> None:
        """Keep standalone timers valid without blocking pre-run changes while linked."""
        async with self._programming.channel_lock(-1):
            async with self._programming.channel_lock(self._channel):
                record = self._programming.channel_record(self._channel)
                if not _stirrer_master(self) and record and "points" in record:
                    try:
                        validate_stirrer_work_points(deserialize_points(record["points"]), pre_seconds=int(value))
                    except (KeyError, TypeError, ValueError, OverflowError) as ex:
                        raise ServiceValidationError(f"Cannot set pre-run for {self.name}: {ex}") from ex
                await super().async_set_native_value(value)

    def _read_state(self) -> int | None:
        """Return the channel's pre-stir seconds."""
        return self._state.pre_seconds

    def _paired_values(self, value: int) -> tuple[int | None, int | None]:
        """Pair the requested pre-run duration with the committed speed."""
        return value, self._state.speed


@dataclass
class _StirChannelNameStoredData(ExtraStoredData):
    """Persist custom stirrer channel label across offline restarts."""

    name: str

    def as_dict(self) -> dict[str, Any]:
        """Serialize label."""
        return {"name": self.name}


class ChihirosStirChannelNameText(ChihirosCoordinatorEntity, TextEntity, RestoreEntity):
    """Local custom label for one magnetic-stirrer channel (app's ``changeChannelLabel``)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_max = 40
    _attr_translation_key = "stir_channel_name"

    def __init__(self, chihiros_data: StirrerChihirosData, channel: int) -> None:
        """Initialize the channel name entity."""
        super().__init__(chihiros_data, f"stir_channel_{channel + 1}_name")
        self._state = _channel_states(chihiros_data)[channel]
        self._attr_translation_placeholders = {"channel": str(channel + 1)}

    @property
    def extra_restore_state_data(self) -> _StirChannelNameStoredData:
        """Persist label even when the stirrer is unavailable."""
        return _StirChannelNameStoredData(self._state.name)

    async def async_added_to_hass(self) -> None:
        """Restore the last saved channel label."""
        await super().async_added_to_hass()
        if (extra := await self.async_get_last_extra_data()) is not None:
            saved = extra.as_dict().get("name")
            if isinstance(saved, str):
                self._state.name = saved.strip()[:40]
                return
        if last_state := await self.async_get_last_state():
            if last_state.state not in ("unknown", "unavailable"):
                self._state.name = last_state.state.strip()[:40]

    @property
    def native_value(self) -> str:
        """Return the custom label, or empty string for default."""
        return self._state.name

    async def async_set_value(self, value: str) -> None:
        """Store the trimmed channel label locally."""
        self._state.name = value.strip()[:40]
        self.async_write_ha_state()


def stirrer_text_entities(data: object) -> list[Any]:
    """Return stirrer channel name text entities when ``data`` is a stirrer entry."""
    if not isinstance(data, StirrerChihirosData):
        return []
    return [ChihirosStirChannelNameText(data, channel) for channel in range(len(data.stirrer_states))]
