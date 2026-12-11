"""Heater schedule: an on/off switch and up to five timed target temperatures.

The heater runs stored "scenes" in its automatic mode, like the vendor app's
heater automation: each scene holds a period and a target temperature. Outside
every scene the heater keeps the shared target. Home Assistant is the source of
truth: turning the schedule on deletes the scenes stored by the app and writes
the ones set here; with no scene set it only selects automatic mode.
"""

from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass, field
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .coordinator import MODE_AUTO, MODE_MANUAL, ChihirosDataUpdateCoordinator
from .entity import chihiros_unique_id
from .heater import ChihirosHeaterEntity, heater_client, is_heater_capable
from .runtime import HeaterChihirosClient
from .vendor.chihiros_led_control.protocol.heater import HEATER_MAX_SCENES, HeaterScene

STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_heater_schedule"
# Scene targets stay within a range that is safe for an aquarium.
SCENE_MIN_TEMPERATURE_C = 10.0
SCENE_MAX_TEMPERATURE_C = 35.0
SCENE_DEFAULT_TEMPERATURE_C = 25.0
REPLACED_ENTITIES = (("select", "heater_mode"),)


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

    def to_device(self) -> list[HeaterScene]:
        """Return the used scenes as device scenes."""
        return [
            HeaterScene(
                datetime.time.fromisoformat(scene.start),
                datetime.time.fromisoformat(scene.end),
                scene.temperature,
            )
            for scene in self.scenes
            if scene.used
        ]


class HeaterScheduleStore:
    """Load and save one heater's schedule."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Create the store; call ``async_load`` before use."""
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{address.lower().replace(':', '_')}"
        )
        self.schedule = HeaterSchedule()

    async def async_load(self) -> None:
        """Load known scenes, ignoring anything else."""
        data = await self._store.async_load() or {}
        for index, item in enumerate(data.get("scenes", [])[:HEATER_MAX_SCENES]):
            if isinstance(item, dict):
                self.schedule.scenes[index] = _Scene(
                    str(item.get("start", "00:00")),
                    str(item.get("end", "00:00")),
                    float(item.get("temperature", SCENE_DEFAULT_TEMPERATURE_C)),
                )

    @callback
    def async_save(self) -> None:
        """Save the schedule shortly."""
        self._store.async_delay_save(lambda: asdict(self.schedule), 1)


@callback
def async_remove_replaced_heater_entities(hass: HomeAssistant, address: str) -> None:
    """Drop the registry entries the schedule switch replaces."""
    registry = er.async_get(hass)
    for platform, suffix in REPLACED_ENTITIES:
        if entity_id := registry.async_get_entity_id(platform, DOMAIN, chihiros_unique_id(address, suffix)):
            registry.async_remove(entity_id)


async def async_write_heater_schedule(
    coordinator: ChihirosDataUpdateCoordinator, client: HeaterChihirosClient, schedule: HeaterSchedule
) -> None:
    """Write the used scenes and select automatic mode, or only select it when none is set."""
    try:
        scenes = schedule.to_device()
    except ValueError as ex:
        raise HomeAssistantError(str(ex)) from ex
    try:
        async with coordinator.async_mode_command(MODE_AUTO):
            if scenes:
                await client.replace_scenes(scenes)
            else:
                await client.set_auto_mode()
    except Exception as ex:
        raise HomeAssistantError(f"Could not write the heater schedule of {client.name}: {ex}") from ex


class _HeaterScheduleEntity(ChihirosHeaterEntity):
    def __init__(
        self,
        coordinator: ChihirosDataUpdateCoordinator,
        device: HeaterChihirosClient,
        store: HeaterScheduleStore,
        unique_id_suffix: str,
        name_suffix: str,
    ) -> None:
        super().__init__(coordinator, device, unique_id_suffix, name_suffix)
        self._store = store

    @property
    def _schedule_on(self) -> bool:
        return self.coordinator.commanded_mode == MODE_AUTO

    async def _async_changed(self) -> None:
        """Save, and rewrite the scenes while the schedule runs."""
        self._store.async_save()
        if self._schedule_on:
            await async_write_heater_schedule(self.coordinator, self._client, self._store.schedule)
        self.coordinator.async_update_listeners()


class ChihirosHeaterScheduleSwitch(_HeaterScheduleEntity, SwitchEntity):
    """Run the scenes in automatic mode, or keep the target in manual mode.

    The heater does not report its mode, so this shows the last mode Home
    Assistant commanded, restored across restarts.
    """

    # A plain on/off toggle in the UI instead of separate on and off buttons.
    _attr_assumed_state = False
    _attr_icon = "mdi:calendar-clock"

    def __init__(
        self, coordinator: ChihirosDataUpdateCoordinator, device: HeaterChihirosClient, store: HeaterScheduleStore
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device, store, "heater_schedule", "Schedule")

    @property
    def is_on(self) -> bool | None:
        """Return the last commanded mode, or None if unknown."""
        mode = self.coordinator.commanded_mode
        return None if mode is None else mode == MODE_AUTO

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Write the scenes and select automatic mode."""
        await async_write_heater_schedule(self.coordinator, self._client, self._store.schedule)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Select manual mode with the shared target."""
        try:
            async with self.coordinator.async_mode_command(MODE_MANUAL):
                await self._client.set_manual_mode()
        except Exception as ex:
            raise HomeAssistantError(f"Could not stop the heater schedule of {self._client.name}: {ex}") from ex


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
        label = "on" if is_start else "off"
        super().__init__(
            coordinator, device, store, f"heater_scene_{index + 1}_{which}", f"Heater scene {index + 1} {label} time"
        )
        self._index = index
        self._field = which
        self._attr_icon = "mdi:clock-start" if is_start else "mdi:clock-end"

    @property
    def native_value(self) -> datetime.time:
        """Return the scene time."""
        return datetime.time.fromisoformat(getattr(self._store.schedule.scenes[self._index], self._field))

    async def async_set_value(self, value: datetime.time) -> None:
        """Change the scene time."""
        setattr(self._store.schedule.scenes[self._index], self._field, value.strftime("%H:%M"))
        await self._async_changed()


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
            coordinator, device, store, f"heater_scene_{index + 1}_temperature", f"Heater scene {index + 1} temperature"
        )
        self._index = index

    @property
    def native_value(self) -> float:
        """Return the scene target."""
        return self._store.schedule.scenes[self._index].temperature

    async def async_set_native_value(self, value: float) -> None:
        """Change the scene target."""
        self._store.schedule.scenes[self._index].temperature = round(float(value), 1)
        await self._async_changed()


def heater_schedule_entities(data: object, platform: str) -> list[Any]:
    """Build one platform's heater schedule entities."""
    store = getattr(data, "heater_schedule", None)
    if store is None or not is_heater_capable(getattr(data, "device", None)):
        return []
    coordinator = data.coordinator  # type: ignore[attr-defined]
    device = heater_client(data.device)  # type: ignore[attr-defined]
    if platform == "switch":
        return [ChihirosHeaterScheduleSwitch(coordinator, device, store)]
    if platform == "time":
        return [
            ChihirosHeaterSceneTime(coordinator, device, store, index, is_start=is_start)
            for index in range(HEATER_MAX_SCENES)
            for is_start in (True, False)
        ]
    if platform == "number":
        return [ChihirosHeaterSceneTemperature(coordinator, device, store, index) for index in range(HEATER_MAX_SCENES)]
    return []


async def async_create_heater_schedule(hass: HomeAssistant, entry: ConfigEntry, address: str) -> HeaterScheduleStore:
    """Load the schedule and drop the entities it replaces."""
    async_remove_replaced_heater_entities(hass, address)
    store = HeaterScheduleStore(hass, address)
    await store.async_load()
    return store
