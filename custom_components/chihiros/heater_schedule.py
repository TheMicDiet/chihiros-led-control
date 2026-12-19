"""Draft and explicitly save up to five timed heater target temperatures."""

from __future__ import annotations

import datetime
import math
from dataclasses import asdict, dataclass, field
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.components.time import TimeEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.storage import Store

from .coordinator import MODE_AUTO, ChihirosDataUpdateCoordinator
from .heater import ChihirosHeaterEntity, heater_client, is_heater_capable
from .runtime import HeaterChihirosClient
from .vendor.chihiros_led_control.protocol.heater import HEATER_MAX_SCENES, HeaterScene, validate_heater_scenes

STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_heater_schedule"
# Scene targets stay within a range that is safe for an aquarium.
SCENE_MIN_TEMPERATURE_C = 10.0
SCENE_MAX_TEMPERATURE_C = 35.0
SCENE_DEFAULT_TEMPERATURE_C = 25.0


@dataclass
class _Scene:
    start: str = "00:00"
    end: str = "00:00"
    temperature: float = SCENE_DEFAULT_TEMPERATURE_C

    @property
    def used(self) -> bool:
        return self.start != self.end


@dataclass
class HeaterSchedule:
    """Persisted scenes of one heater."""

    scenes: list[_Scene] = field(default_factory=lambda: [_Scene() for _ in range(HEATER_MAX_SCENES)])

    def to_device(self) -> tuple[HeaterScene, ...]:
        """Snapshot the used scenes before programming the heater."""
        return tuple(
            HeaterScene(
                datetime.time.fromisoformat(scene.start),
                datetime.time.fromisoformat(scene.end),
                scene.temperature,
            )
            for scene in self.scenes
            if scene.used
        )


def heater_schedule_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the draft and command history store for one heater."""
    return Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}_{address.lower().replace(':', '_')}")


def _load_scene_draft(item: object) -> _Scene | None:
    if not isinstance(item, dict):
        return None
    start = str(item.get("start", "00:00"))
    end = str(item.get("end", "00:00"))
    raw_temp = item.get("temperature", SCENE_DEFAULT_TEMPERATURE_C)
    if isinstance(raw_temp, bool):
        return None
    try:
        datetime.time.fromisoformat(start)
        datetime.time.fromisoformat(end)
        temperature = float(raw_temp)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(temperature):
        return None
    return _Scene(start, end, temperature)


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
    """Load and save one heater's schedule."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Create the store; call ``async_load`` before use."""
        self._store = heater_schedule_store(hass, address)
        self.schedule = HeaterSchedule()
        self.saved_scenes: tuple[HeaterScene, ...] | None = None

    async def async_load(self) -> None:
        """Load known scenes, ignoring anything else."""
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return
        raw_scenes = data.get("scenes", [])
        if isinstance(raw_scenes, list):
            for index, item in enumerate(raw_scenes[:HEATER_MAX_SCENES]):
                scene = _load_scene_draft(item)
                if scene is not None:
                    self.schedule.scenes[index] = scene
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
        data = asdict(self.schedule)
        data["saved_scenes"] = self.saved_program()
        return data

    @callback
    def async_save(self) -> None:
        """Save the draft shortly."""
        self._store.async_delay_save(self._data, 1)

    async def async_flush(self) -> None:
        """Persist pending draft edits before unloading."""
        await self._store.async_save(self._data())


async def async_write_heater_schedule(
    coordinator: ChihirosDataUpdateCoordinator, client: HeaterChihirosClient, store: HeaterScheduleStore
) -> None:
    """Replace all stored scenes, including an empty schedule, and select auto."""
    try:
        scenes = store.schedule.to_device()
        validate_heater_scenes(scenes)
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    try:
        async with coordinator.async_mode_command(MODE_AUTO):
            # Persist uncertainty before the first potentially destructive command.
            store.saved_scenes = None
            coordinator.async_update_listeners()
            await store.async_flush()
            await client.replace_scenes(scenes)
            store.saved_scenes = scenes
            await store.async_flush()
    except Exception as ex:
        raise HomeAssistantError(f"Could not write the heater schedule of {client.name}: {ex}") from ex
    finally:
        coordinator.async_update_listeners()


class _HeaterScheduleEntity(ChihirosHeaterEntity):
    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: HeaterChihirosClient,
        store: HeaterScheduleStore,
        unique_id_suffix: str,
        translation_key: str,
    ) -> None:
        super().__init__(coordinator, device, unique_id_suffix, translation_key)
        self._store = store

    @callback
    def _async_changed(self) -> None:
        """Persist draft edits without changing the heater."""
        self._store.async_save()
        self.coordinator.async_update_listeners()


class ChihirosHeaterScheduleSaveButton(_HeaterScheduleEntity, ButtonEntity):
    """Replace the heater's stored scenes with the current draft."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:content-save"

    def __init__(
        self, coordinator: ChihirosDataUpdateCoordinator, device: HeaterChihirosClient, store: HeaterScheduleStore
    ) -> None:
        """Initialize the save button."""
        super().__init__(coordinator, device, store, "heater_schedule_save", "heater_schedule_save")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the last program sent separately from the editable draft."""
        return {
            "saved_heater_schedule": self._store.saved_program(),
            "schedule_dirty": self._store.saved_scenes is None
            or self._store.schedule.to_device() != self._store.saved_scenes,
        }

    async def async_press(self) -> None:
        """Explicitly replace the stored scenes and select automatic mode."""
        await async_write_heater_schedule(self.coordinator, self._client, self._store)


class ChihirosHeaterSceneTime(_HeaterScheduleEntity, TimeEntity):
    """Start or end of one scene; equal times leave the scene unused."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: HeaterChihirosClient,
        store: HeaterScheduleStore,
        index: int,
        *,
        is_start: bool,
    ) -> None:
        """Initialize the scene time."""
        which = "start" if is_start else "end"
        super().__init__(
            coordinator,
            device,
            store,
            f"heater_scene_{index + 1}_{which}",
            "heater_scene_on" if is_start else "heater_scene_off",
        )
        self._attr_translation_placeholders = {"scene": str(index + 1)}
        self._index = index
        self._field = which
        self._attr_icon = "mdi:clock-start" if is_start else "mdi:clock-end"

    @property
    def available(self) -> bool:
        """Keep draft times editable while Bluetooth is disconnected."""
        return True

    @property
    def native_value(self) -> datetime.time:
        """Return the scene time."""
        return datetime.time.fromisoformat(getattr(self._store.schedule.scenes[self._index], self._field))

    async def async_set_value(self, value: datetime.time) -> None:
        """Change the scene time."""
        setattr(self._store.schedule.scenes[self._index], self._field, value.strftime("%H:%M"))
        self._async_changed()


class ChihirosHeaterSceneTemperature(_HeaterScheduleEntity, NumberEntity):
    """Target temperature of one scene."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = SCENE_MIN_TEMPERATURE_C
    _attr_native_max_value = SCENE_MAX_TEMPERATURE_C
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: HeaterChihirosClient,
        store: HeaterScheduleStore,
        index: int,
    ) -> None:
        """Initialize the scene temperature."""
        super().__init__(
            coordinator, device, store, f"heater_scene_{index + 1}_temperature", "heater_scene_temperature"
        )
        self._attr_translation_placeholders = {"scene": str(index + 1)}
        self._index = index

    @property
    def available(self) -> bool:
        """Keep draft temperatures editable while Bluetooth is disconnected."""
        return True

    @property
    def native_value(self) -> float:
        """Return the scene target."""
        return self._store.schedule.scenes[self._index].temperature

    async def async_set_native_value(self, value: float) -> None:
        """Change the scene target."""
        self._store.schedule.scenes[self._index].temperature = round(float(value), 1)
        self._async_changed()


def heater_schedule_entities(data: object, platform: str) -> list[Any]:
    """Build one platform's heater schedule entities."""
    store = getattr(data, "heater_schedule", None)
    if store is None or not is_heater_capable(getattr(data, "device", None)):
        return []
    coordinator = data.coordinator  # type: ignore[attr-defined]
    device = heater_client(data.device)  # type: ignore[attr-defined]
    if platform == "button":
        return [ChihirosHeaterScheduleSaveButton(coordinator, device, store)]
    if platform == "time":
        return [
            ChihirosHeaterSceneTime(coordinator, device, store, index, is_start=is_start)
            for index in range(HEATER_MAX_SCENES)
            for is_start in (True, False)
        ]
    if platform == "number":
        return [ChihirosHeaterSceneTemperature(coordinator, device, store, index) for index in range(HEATER_MAX_SCENES)]
    return []


async def async_create_heater_schedule(hass: HomeAssistant, address: str) -> HeaterScheduleStore:
    """Load the local schedule draft."""
    store = HeaterScheduleStore(hass, address)
    await store.async_load()
    return store
