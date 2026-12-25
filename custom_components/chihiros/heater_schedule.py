"""Heater schedule service, persistence, and legacy draft entity cleanup."""

from __future__ import annotations

import datetime
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .coordinator import MODE_AUTO, ChihirosDataUpdateCoordinator
from .entity import chihiros_unique_id
from .lib.chihiros_led_control.protocol.heater import HEATER_MAX_SCENES, HeaterScene, validate_heater_scenes
from .models import HeaterChihirosData
from .runtime import HeaterChihirosClient
from .service_utils import (
    DEVICE_SELECTOR_SCHEMA,
    finite_float,
    parse_start_minutes,
    resolve_service_device,
)
from .storage import DeferredProgramStore

SERVICE_SET_HEATER_SCHEDULE = "set_heater_schedule"
STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_heater_schedule"
# Scene targets stay within a range that is safe for an aquarium.
SCENE_MIN_TEMPERATURE_C = 10.0
SCENE_MAX_TEMPERATURE_C = 35.0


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


class HeaterScheduleStore:
    """Load and save the last schedule written by Home Assistant for one heater."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Create the store; call ``async_load`` before use."""
        self.saved_scenes: tuple[HeaterScene, ...] | None = None
        self._state = DeferredProgramStore(hass, heater_schedule_store(hass, address), self._data, 1)
        self.signal = f"{STORAGE_KEY}_{address.lower()}"

    async def async_load(self) -> None:
        """Load known saved scenes, ignoring malformed records."""
        data = await self._state.store.async_load()
        if not isinstance(data, dict):
            return
        self.saved_scenes = _load_saved_scenes(data.get("saved_scenes"))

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

    def _data(self) -> dict[str, Any]:
        return {"saved_scenes": self.saved_program()}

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
    client: HeaterChihirosClient, store: HeaterScheduleStore, scenes: tuple[HeaterScene, ...]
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
            await _replace_heater_scenes(client, store, scenes)
    except Exception as ex:
        raise HomeAssistantError(f"Could not write the heater schedule of {client.name}: {ex}") from ex
    finally:
        async_dispatcher_send(coordinator.hass, store.signal)


def async_register_heater_service(hass: HomeAssistant) -> None:
    """Register the ``chihiros.set_heater_schedule`` service."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_HEATER_SCHEDULE):
        return

    async def _handle_set_heater_schedule(call: ServiceCall) -> None:
        data = resolve_service_device(hass, call.data)
        if not isinstance(data, HeaterChihirosData):
            raise HomeAssistantError(f"{data.device.name} is not a heater")
        try:
            scenes = tuple(
                HeaterScene(period["start"], period["end"], period["temperature_c"]) for period in call.data["periods"]
            )
        except ValueError as ex:
            raise HomeAssistantError(str(ex)) from ex
        await async_write_heater_schedule(data.coordinator, data.device, data.heater_schedule, scenes)

    hass.services.async_register(
        DOMAIN, SERVICE_SET_HEATER_SCHEDULE, _handle_set_heater_schedule, schema=HEATER_SCHEDULE_SCHEMA
    )


def async_remove_heater_service(hass: HomeAssistant) -> None:
    """Unregister the heater schedule service when no heaters remain."""
    if hass.services.has_service(DOMAIN, SERVICE_SET_HEATER_SCHEDULE):
        hass.services.async_remove(DOMAIN, SERVICE_SET_HEATER_SCHEDULE)
