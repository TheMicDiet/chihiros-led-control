"""Heater schedule service, persistence, and legacy draft entity cleanup."""

from __future__ import annotations

import datetime
import math
from typing import Any

import voluptuous as vol
from homeassistant.components.number import NumberExtraStoredData
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.restore_state import async_get as async_get_restore_state
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

from .const import DOMAIN
from .coordinator import MODE_AUTO, ChihirosDataUpdateCoordinator
from .entity import chihiros_unique_id
from .lib.chihiros_led_control.devices.heater import HeaterSettingsUnknownError
from .lib.chihiros_led_control.protocol.heater import (
    HEATER_MAX_POWER_WATTS,
    HEATER_MAX_SCENES,
    HEATER_PROTECTOR_GAP_C,
    HEATER_PROTECTOR_MAX_TEMPERATURE_C,
    HeaterBacklightSchedule,
    HeaterScene,
    validate_heater_scenes,
)
from .lib.chihiros_led_control.weekday_encoding import WeekdaySelect, encode_selected_weekdays
from .models import HeaterChihirosData
from .runtime import HeaterChihirosClient
from .service_utils import (
    DEVICE_SELECTOR_SCHEMA,
    WEEKDAY_VALUES,
    async_require_device_control,
    finite_float,
    parse_start_minutes,
    resolve_service_device,
)
from .storage import DeferredProgramStore

SERVICE_SET_HEATER_SCHEDULE = "set_heater_schedule"
SERVICE_SET_HEATER_AUTO_DEFAULTS = "set_heater_auto_defaults"
SERVICE_SET_HEATER_BACKLIGHT_SCHEDULE = "set_heater_backlight_schedule"
HEATER_SETTINGS_UNKNOWN_MESSAGE = (
    f"Heater target temperature and power are not both known; "
    f"set both using {DOMAIN}.{SERVICE_SET_HEATER_AUTO_DEFAULTS} first"
)
STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_heater_schedule"
# Scene targets stay within the vendor app's default 10–35 °C range (protector - 2 °C).
SCENE_MIN_TEMPERATURE_C = 10.0
SCENE_MAX_TEMPERATURE_C = HEATER_PROTECTOR_MAX_TEMPERATURE_C - HEATER_PROTECTOR_GAP_C


def max_heater_target_temperature(protector_c: float | None) -> float:
    """Return the app's dynamic target-temperature ceiling (protector - 2 °C)."""
    if protector_c is None:
        return SCENE_MAX_TEMPERATURE_C
    return max(SCENE_MIN_TEMPERATURE_C, min(SCENE_MAX_TEMPERATURE_C, round(protector_c - HEATER_PROTECTOR_GAP_C, 1)))


def min_heater_protector_temperature(target_c: float | None, saved_scenes: tuple[HeaterScene, ...] | None) -> float:
    """Return the app's dynamic protector floor (highest target/scene + 2 °C)."""
    highest = SCENE_MIN_TEMPERATURE_C
    if target_c is not None:
        highest = max(highest, target_c)
    if saved_scenes:
        highest = max(highest, *(scene.temperature_c for scene in saved_scenes))
    return min(HEATER_PROTECTOR_MAX_TEMPERATURE_C, round(highest + HEATER_PROTECTOR_GAP_C, 1))


def validate_heater_target_against_protector(protector_c: float | None, *temperatures: float) -> None:
    """Reject targets above the known overheat protector minus the app's 2 °C gap."""
    limit = max_heater_target_temperature(protector_c)
    for temp in temperatures:
        if temp > limit:
            raise ServiceValidationError(
                f"Heater target temperature must not exceed {limit:.1f} °C (protection temperature minus 2 °C)"
            )


def _strict_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise vol.Invalid("Expected an integer")
    return value


def _validate_power_step(value: int) -> int:
    if value % 10:
        raise vol.Invalid("Heater power must be divisible by 10 watts")
    return value


def _validate_auto_defaults(data: dict[str, Any]) -> dict[str, Any]:
    if "temperature_c" not in data and "power_watts" not in data:
        raise vol.Invalid("Provide temperature_c and/or power_watts")
    return data


def _validate_backlight_schedule(data: dict[str, Any]) -> dict[str, Any]:
    if data["start"] == data["end"]:
        raise vol.Invalid("Backlight schedule start and end time must differ")
    if "weekdays" in data and "frequency" in data:
        raise vol.Invalid("Provide weekdays or frequency, not both")
    return data


def _validate_heater_time(value: Any) -> datetime.time:
    try:
        total = parse_start_minutes(value)
    except (HomeAssistantError, TypeError, ValueError, vol.Invalid) as ex:
        raise vol.Invalid(str(ex)) from ex
    return datetime.time(total // 60, total % 60)


def _validate_heater_period(period: dict[str, Any]) -> dict[str, Any]:
    if period["start"] == period["end"]:
        raise vol.Invalid("Heater scene start and end time must differ")
    return period


_HEATER_PERIOD_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("start"): _validate_heater_time,
            vol.Required("end"): _validate_heater_time,
            vol.Required("temperature_c"): vol.All(
                finite_float,
                vol.Range(min=SCENE_MIN_TEMPERATURE_C, max=SCENE_MAX_TEMPERATURE_C),
                lambda value: round(value, 1),
            ),
        }
    ),
    _validate_heater_period,
)
HEATER_SCHEDULE_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required("periods"): vol.All(list, vol.Length(max=HEATER_MAX_SCENES), [_HEATER_PERIOD_SCHEMA]),
    }
)
HEATER_AUTO_DEFAULTS_SCHEMA = vol.All(
    vol.Schema(
        {
            **DEVICE_SELECTOR_SCHEMA,
            vol.Optional("temperature_c"): vol.All(
                finite_float,
                vol.Range(min=SCENE_MIN_TEMPERATURE_C, max=SCENE_MAX_TEMPERATURE_C),
                lambda value: round(value, 1),
            ),
            vol.Optional("power_watts"): vol.All(
                _strict_int,
                vol.Range(min=0, max=HEATER_MAX_POWER_WATTS),
                _validate_power_step,
            ),
        }
    ),
    _validate_auto_defaults,
)
HEATER_BACKLIGHT_SCHEDULE_SCHEMA = vol.All(
    vol.Schema(
        {
            **DEVICE_SELECTOR_SCHEMA,
            vol.Required("start"): _validate_heater_time,
            vol.Required("end"): _validate_heater_time,
            vol.Optional("weekdays"): vol.All(list, vol.Length(min=1), [vol.In(WEEKDAY_VALUES)]),
            vol.Optional("frequency"): vol.All(_strict_int, vol.Range(min=1, max=127)),
        }
    ),
    _validate_backlight_schedule,
)


def heater_schedule_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the saved schedule history store for one heater."""
    return Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}_{address.lower().replace(':', '_')}", atomic_writes=True)


@callback
def async_remove_obsolete_heater_entities(hass: HomeAssistant, entry: ConfigEntry, address: str) -> None:
    """Remove superseded heater schedule draft-editor entities from the registry."""
    registry = er.async_get(hass)
    obsolete: list[tuple[str, str]] = [("button", "heater_schedule_save")]
    for index in range(1, HEATER_MAX_SCENES + 1):
        obsolete.extend(
            (
                ("time", f"heater_scene_{index}_start"),
                ("time", f"heater_scene_{index}_end"),
                ("number", f"heater_scene_{index}_temperature"),
            )
        )
    for platform, suffix in obsolete:
        entity_id = registry.async_get_entity_id(platform, DOMAIN, chihiros_unique_id(address, suffix))
        if entity_id is not None and registry.async_get(entity_id).config_entry_id == entry.entry_id:
            registry.async_remove(entity_id)


def _load_saved_scenes(raw: object) -> tuple[HeaterScene, ...] | None:
    if not isinstance(raw, list):
        return None
    scenes: list[HeaterScene] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        try:
            scenes.append(
                HeaterScene(
                    datetime.time.fromisoformat(item["start"]),
                    datetime.time.fromisoformat(item["end"]),
                    float(item["temperature_c"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            return None
    return tuple(scenes)


def _load_backlight_schedule(raw: object) -> HeaterBacklightSchedule | None:
    if not isinstance(raw, dict):
        return None
    try:
        start = datetime.time.fromisoformat(raw["start"])
        end = datetime.time.fromisoformat(raw["end"])
        weekdays = raw["weekdays"]
        return HeaterBacklightSchedule(start.hour, start.minute, end.hour, end.minute, weekdays)
    except (KeyError, TypeError, ValueError):
        return None


class HeaterScheduleStore:
    """Load and save the last schedule written by Home Assistant for one heater."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Create the store; call ``async_load`` before use."""
        self.saved_scenes: tuple[HeaterScene, ...] | None = None
        self.backlight_schedule: HeaterBacklightSchedule | None = None
        self.protector_temperature: float | None = None
        self._state = DeferredProgramStore(hass, heater_schedule_store(hass, address), self._data, 1)
        self.signal = f"{STORAGE_KEY}_{address.lower()}"

    async def async_load(self) -> None:
        """Load known saved scenes and backlight schedule, ignoring malformed records."""
        data = await self._state.store.async_load()
        if not isinstance(data, dict):
            return
        self.saved_scenes = _load_saved_scenes(data.get("saved_scenes"))
        self.backlight_schedule = _load_backlight_schedule(data.get("backlight_schedule"))
        value = data.get("protector_temperature")
        if (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and math.isfinite(value)
            and SCENE_MIN_TEMPERATURE_C + HEATER_PROTECTOR_GAP_C <= value <= HEATER_PROTECTOR_MAX_TEMPERATURE_C
        ):
            self.protector_temperature = float(value)

    async def async_restore_protector(self, hass: HomeAssistant, address: str, client: HeaterChihirosClient) -> None:
        """Restore confirmed protection independently of the number entity."""
        if self.protector_temperature is None:
            registry = er.async_get(hass)
            entity_id = registry.async_get_entity_id(
                "number", DOMAIN, chihiros_unique_id(address, "heater_protector_temperature")
            )
            restore = async_get_restore_state(hass)
            lookup = getattr(restore, "async_get_stored_state", None) or restore.last_states.get
            stored = lookup(entity_id) if entity_id is not None else None
            if stored is not None and stored.extra_data is not None:
                extra = stored.extra_data.as_dict()
                number = NumberExtraStoredData.from_dict(extra)
                value = number.native_value if number is not None else None
                if (
                    extra.get("protection_confirmed") is True
                    and isinstance(value, int | float)
                    and not isinstance(value, bool)
                    and math.isfinite(value)
                    and SCENE_MIN_TEMPERATURE_C + HEATER_PROTECTOR_GAP_C <= value <= HEATER_PROTECTOR_MAX_TEMPERATURE_C
                ):
                    self.protector_temperature = float(value)
                    self.async_save()
                    await self.async_flush()
        if self.protector_temperature is not None and client.protector_temperature_celsius is None:
            client.restore_protector_temperature(self.protector_temperature)

    def saved_program(self) -> list[dict[str, str | float]] | None:
        """Serialize the last daily program sent by HA, distinct from device readback."""
        if self.saved_scenes is None:
            return None
        return [
            {
                "start": scene.start.isoformat(timespec="minutes"),
                "end": scene.end.isoformat(timespec="minutes"),
                "temperature_c": scene.temperature_c,
            }
            for scene in self.saved_scenes
        ]

    def saved_backlight_schedule(self) -> dict[str, str | int] | None:
        """Serialize the saved backlight schedule, if active."""
        schedule = self.backlight_schedule
        if schedule is None:
            return None
        return {
            "start": f"{schedule.start_hour:02d}:{schedule.start_minute:02d}",
            "end": f"{schedule.end_hour:02d}:{schedule.end_minute:02d}",
            "weekdays": schedule.weekdays,
        }

    def _data(self) -> dict[str, Any]:
        return {
            "saved_scenes": self.saved_program(),
            "backlight_schedule": self.saved_backlight_schedule(),
            "protector_temperature": self.protector_temperature,
        }

    @callback
    def async_save(self) -> None:
        """Save the schedule record shortly."""
        self._state.async_mark_dirty()

    async def async_flush(self) -> None:
        """Persist the current scene state before sending a device write."""
        await self._state.async_flush()

    async def async_close(self) -> None:
        """Finish all pending writes before unloading."""
        await self._state.async_close()


async def _replace_heater_scenes(
    coordinator: ChihirosDataUpdateCoordinator,
    client: HeaterChihirosClient,
    store: HeaterScheduleStore,
    scenes: tuple[HeaterScene, ...],
) -> None:
    previous = store.saved_scenes
    uncertain = False

    def mark_uncertain() -> None:
        nonlocal uncertain
        uncertain = True

    remove_callback = client.add_mode_uncertainty_callback(mark_uncertain)
    try:
        try:
            store.saved_scenes = None
            store.async_save()
            await store.async_flush()
            await client.replace_scenes(scenes)
        except BaseException:
            if not uncertain:
                store.saved_scenes = previous
                store.async_save()
                await store.async_flush()
            raise
        # The device accepted auto mode; record it before the trailing disk flush.
        coordinator.async_record_mode(MODE_AUTO)
        store.saved_scenes = scenes
        store.async_save()
        await store.async_flush()
    finally:
        remove_callback()


async def async_write_heater_schedule(
    coordinator: ChihirosDataUpdateCoordinator,
    client: HeaterChihirosClient,
    store: HeaterScheduleStore,
    scenes: tuple[HeaterScene, ...],
) -> None:
    """Replace all stored scenes, including an empty schedule, and select auto."""
    try:
        validate_heater_scenes(scenes)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    try:
        async with coordinator.async_mode_command(MODE_AUTO):
            validate_heater_target_against_protector(
                client.protector_temperature_celsius, *(scene.temperature_c for scene in scenes)
            )
            await _replace_heater_scenes(coordinator, client, store, scenes)
    except ServiceValidationError:
        raise
    except HeaterSettingsUnknownError as ex:
        raise ServiceValidationError(HEATER_SETTINGS_UNKNOWN_MESSAGE) from ex
    except Exception as ex:
        raise HomeAssistantError(f"Could not write the heater schedule of {client.name}: {ex}") from ex
    finally:
        async_dispatcher_send(coordinator.hass, store.signal)


def _resolve_heater(hass: HomeAssistant, data: dict[str, Any]) -> HeaterChihirosData:
    resolved = resolve_service_device(hass, data)
    if not isinstance(resolved, HeaterChihirosData):
        raise HomeAssistantError(f"{resolved.device.name} is not a heater")
    return resolved


def _backlight_mask(data: dict[str, Any]) -> int:
    if "weekdays" in data:
        return encode_selected_weekdays([WeekdaySelect(day) for day in data["weekdays"]])
    return int(data.get("frequency", 127))


async def _handle_set_heater_schedule(call: ServiceCall) -> None:
    data = _resolve_heater(call.hass, call.data)
    await async_require_device_control(call, data, [("select", "heater_mode")])
    try:
        scenes = tuple(
            HeaterScene(period["start"], period["end"], period["temperature_c"]) for period in call.data["periods"]
        )
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    await async_write_heater_schedule(data.coordinator, data.device, data.heater_schedule, scenes)


async def _handle_set_heater_auto_defaults(call: ServiceCall) -> None:
    data = _resolve_heater(call.hass, call.data)
    await async_require_device_control(call, data, [("select", "heater_mode")])
    temperature_c = call.data.get("temperature_c")
    try:
        async with data.coordinator.async_device_command():
            if temperature_c is not None:
                validate_heater_target_against_protector(data.device.protector_temperature_celsius, temperature_c)
            await data.device.set_state(temperature_c, call.data.get("power_watts"))
    except ServiceValidationError:
        raise
    except HeaterSettingsUnknownError as ex:
        raise ServiceValidationError(HEATER_SETTINGS_UNKNOWN_MESSAGE) from ex
    except Exception as ex:
        raise HomeAssistantError(f"Could not set heater auto defaults for {data.device.name}: {ex}") from ex
    data.coordinator.async_update_listeners()


async def _handle_set_heater_backlight_schedule(call: ServiceCall) -> None:
    data = _resolve_heater(call.hass, call.data)
    await async_require_device_control(call, data, [("switch", "heater_backlight")])
    start: datetime.time = call.data["start"]
    end: datetime.time = call.data["end"]
    schedule = HeaterBacklightSchedule(start.hour, start.minute, end.hour, end.minute, _backlight_mask(call.data))
    async with data.coordinator.async_device_command():
        try:
            await data.device.set_backlight_schedule(
                schedule.start_hour,
                schedule.start_minute,
                schedule.end_hour,
                schedule.end_minute,
                weekdays=schedule.weekdays,
            )
        except Exception as ex:
            raise HomeAssistantError(f"Could not set backlight schedule for {data.device.name}: {ex}") from ex
        data.heater_schedule.backlight_schedule = schedule
        data.heater_schedule.async_save()
        try:
            await data.heater_schedule.async_flush()
        except WriteError as ex:
            raise HomeAssistantError(
                f"Backlight schedule was sent to {data.device.name}, but saving it failed: {ex}"
            ) from ex
        finally:
            async_dispatcher_send(data.coordinator.hass, data.heater_schedule.signal)


_HEATER_SERVICES = (
    (SERVICE_SET_HEATER_SCHEDULE, _handle_set_heater_schedule, HEATER_SCHEDULE_SCHEMA),
    (SERVICE_SET_HEATER_AUTO_DEFAULTS, _handle_set_heater_auto_defaults, HEATER_AUTO_DEFAULTS_SCHEMA),
    (SERVICE_SET_HEATER_BACKLIGHT_SCHEDULE, _handle_set_heater_backlight_schedule, HEATER_BACKLIGHT_SCHEDULE_SCHEMA),
)


def async_register_heater_service(hass: HomeAssistant) -> None:
    """Register heater schedule, auto-default, and backlight-schedule services."""
    for name, handler, schema in _HEATER_SERVICES:
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, handler, schema=schema)


def async_remove_heater_service(hass: HomeAssistant) -> None:
    """Unregister heater services when no heaters remain."""
    for name, _handler, _schema in _HEATER_SERVICES:
        if hass.services.has_service(DOMAIN, name):
            hass.services.async_remove(DOMAIN, name)
