"""Master-light to New/Smart CO2 (DYNCO2 / DYNSCO2) scene linking.

Reproduces ``ChihirosNewCo2::onMasterDeviceDataChange`` from My Chihiros v2.8.61:

1. Compares the master light's schedule durations against the last synced
   ``slave_scene_data`` snapshot (keyed by ``start,end,weekdays``).
2. Cancels every previously synced window via ``0xA5/0x26`` with state ``0xFF``.
3. If a master duration has ``start == end`` (constant/manual output), sends
   ``0x5A/0x27`` (``0x64`` when brightness > 0, else ``0x00``).
4. Otherwise adds ``slave_delay_time`` to both ``start`` and ``end`` and sends
   ``0xA5/0x26`` with state ``0x64``, then persists the un-delayed master snapshot.
"""

from __future__ import annotations

import datetime
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import CONF_CO2_DELAY_MINUTES, CONF_CO2_MASTER_ADDRESS, DOMAIN
from .lib.chihiros_led_control.exceptions import CharacteristicMissingError
from .lib.chihiros_led_control.weekday_encoding import WeekdaySelect, encode_selected_weekdays
from .models import Co2ChihirosData, LedChihirosData

_LOGGER = logging.getLogger(__name__)
_LINK_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, CharacteristicMissingError, ValueError, HomeAssistantError)


@dataclass(frozen=True)
class Co2LinkedScene:
    """One un-delayed master-light window persisted for future diff/cancel."""

    start: str
    end: str
    weekdays: int

    @property
    def key(self) -> str:
        """Return the ``start,end,weekdays`` identity key matching ``DeviceWorkDuration::getName``."""
        return f"{self.start},{self.end},{self.weekdays}"

    @property
    def start_time(self) -> datetime.time:
        """Return ``start`` parsed as a wall-clock time."""
        return datetime.time.fromisoformat(self.start)

    @property
    def end_time(self) -> datetime.time:
        """Return ``end`` parsed as a wall-clock time."""
        return datetime.time.fromisoformat(self.end)

    def as_dict(self) -> dict[str, Any]:
        """Serialize for Home Assistant Store persistence."""
        return {"start": self.start, "end": self.end, "weekdays": self.weekdays}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Co2LinkedScene:
        """Restore from Home Assistant Store persistence."""
        return cls(str(raw["start"]), str(raw["end"]), int(raw["weekdays"]))


def _normalize_hhmm(value: object) -> str | None:
    if isinstance(value, datetime.time):
        return value.isoformat(timespec="minutes")
    if isinstance(value, str) and len(value) >= 5:
        return value[:5]
    return None


def _period_level_sum(brightness: object) -> int:
    if isinstance(brightness, Mapping):
        return sum(int(v) for v in brightness.values())
    if isinstance(brightness, int | float):
        return int(brightness)
    return 0


def _period_weekday_mask(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw & 0x7F
    if not isinstance(raw, Sequence) or isinstance(raw, str | bytes):
        return 0x7F
    selected: list[WeekdaySelect] = []
    for item in raw:
        try:
            selected.append(WeekdaySelect(str(item).lower()))
        except ValueError:
            continue
    return encode_selected_weekdays(selected) if selected else 0x7F


def _scene_from_period(period: Mapping[str, Any]) -> tuple[Co2LinkedScene, bool | None] | None:
    start = _normalize_hhmm(period.get("start"))
    end = _normalize_hhmm(period.get("end"))
    if not start or not end:
        return None
    weekdays = _period_weekday_mask(period.get("weekdays"))
    if weekdays == 0:
        return None
    level_sum = _period_level_sum(period.get("brightness", 100))
    if start == end:
        return Co2LinkedScene(start, end, weekdays), level_sum > 0
    return (Co2LinkedScene(start, end, weekdays), None) if level_sum > 0 else None


def extract_light_scenes(light_data: LedChihirosData) -> tuple[list[Co2LinkedScene], bool | None]:
    """Derive CO2 linked scenes (or a manual state) from a light's saved schedule."""
    store = light_data.light_schedule
    if store.saved_kind == "cleared" or not store.managed_periods:
        return [], None
    scenes: list[Co2LinkedScene] = []
    for period in store.managed_periods:
        if (parsed := _scene_from_period(period)) is None:
            continue
        scene, manual_on = parsed
        if manual_on is not None:
            return [scene], manual_on
        scenes.append(scene)
    return scenes, None


def _config_entry_for_address(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        stored = str(entry.data.get(CONF_ADDRESS, "") or entry.unique_id or "")
        if stored.upper() == address.upper():
            return entry
    return None


def linked_co2_entries(hass: HomeAssistant, light_address: str) -> list[tuple[ConfigEntry, Co2ChihirosData]]:
    """Return all loaded New/Smart CO2 controllers linked to ``light_address``."""
    target = light_address.upper()
    results: list[tuple[ConfigEntry, Co2ChihirosData]] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if str(entry.data.get(CONF_CO2_MASTER_ADDRESS, "")).upper() != target:
            continue
        data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
        if isinstance(data, Co2ChihirosData) and data.device.supports_linked_co2:
            results.append((entry, data))
    return results


@callback
def async_notify_light_entries_changed(hass: HomeAssistant) -> None:
    """Refresh linked controller choices after a light loads, unloads, or changes title."""
    for data in hass.data.get(DOMAIN, {}).values():
        if isinstance(data, Co2ChihirosData) and data.device.supports_linked_co2:
            data.coordinator.async_update_listeners()


async def async_set_co2_master(
    hass: HomeAssistant,
    entry: ConfigEntry,
    data: Co2ChihirosData,
    master: LedChihirosData | None,
    *,
    delay: int,
    sync_now: bool = True,
) -> None:
    """Cancel old scenes before unlinking, or persist the link and synchronize the new master."""
    if master is None:
        try:
            await async_cancel_synced_scenes(data)
        except _LINK_ERRORS as ex:
            raise HomeAssistantError(f"Failed to cancel old CO2 scenes; master link kept: {ex}") from ex
        new_data = dict(entry.data)
        new_data.pop(CONF_CO2_MASTER_ADDRESS, None)
        new_data[CONF_CO2_DELAY_MINUTES] = 0
        hass.config_entries.async_update_entry(entry, data=new_data)
        data.coordinator.async_update_listeners()
        return
    new_data = {**entry.data, CONF_CO2_MASTER_ADDRESS: master.device.address, CONF_CO2_DELAY_MINUTES: delay}
    hass.config_entries.async_update_entry(entry, data=new_data)
    try:
        if sync_now:
            await async_sync_co2_from_light(entry, data, master, force=True)
    except _LINK_ERRORS as ex:
        raise HomeAssistantError(f"Linked master, but syncing CO2 scenes failed: {ex}") from ex
    finally:
        data.coordinator.async_update_listeners()


async def async_sync_co2_from_master(hass: HomeAssistant, entry: ConfigEntry, data: Co2ChihirosData) -> None:
    """Synchronize from the configured, loaded light."""
    address = str(entry.data.get(CONF_CO2_MASTER_ADDRESS, ""))
    if not address:
        raise HomeAssistantError(f"{data.device.name} is not linked to a master light")
    light = find_light_data_by_address(hass, address)
    if light is None:
        raise HomeAssistantError(f"Linked master light {address} is not loaded")
    try:
        await async_sync_co2_from_light(entry, data, light, force=True)
    except _LINK_ERRORS as ex:
        raise HomeAssistantError(f"Could not sync CO2 scenes from master light: {ex}") from ex


def _scene_keys(scenes: Sequence[Co2LinkedScene]) -> set[str]:
    return {scene.key for scene in scenes}


async def _async_cancel_into(co2_data: Co2ChihirosData, remaining: list[Co2LinkedScene], delay_minutes: int) -> None:
    for scene in tuple(remaining):
        await co2_data.device.set_linked_scene(
            scene.start_time, scene.end_time, scene.weekdays, cancel=True, offset_minutes=delay_minutes
        )
        remaining.pop(0)


async def _async_write_into(
    co2_data: Co2ChihirosData, scenes: list[Co2LinkedScene], written: list[Co2LinkedScene], delay_minutes: int
) -> None:
    for scene in scenes:
        await co2_data.device.set_linked_scene(
            scene.start_time, scene.end_time, scene.weekdays, cancel=False, offset_minutes=delay_minutes
        )
        written.append(scene)


async def _async_persist_sync_state(
    co2_data: Co2ChihirosData,
    remaining_old: list[Co2LinkedScene],
    written_new: list[Co2LinkedScene],
    old_delay: int,
    new_delay: int,
) -> None:
    if remaining_old:
        await co2_data.co2_schedule.async_set_synced_scenes(
            [scene.as_dict() for scene in remaining_old], delay_minutes=old_delay
        )
    else:
        await co2_data.co2_schedule.async_set_synced_scenes(
            [scene.as_dict() for scene in written_new],
            delay_minutes=new_delay if written_new else 0,
        )


async def async_cancel_synced_scenes(co2_data: Co2ChihirosData) -> None:
    """Cancel every previously synced scene on a CO2 controller and clear the snapshot."""
    async with co2_data.co2_schedule.linking_lock:
        old_delay = co2_data.co2_schedule.synced_delay_minutes
        previous = [Co2LinkedScene.from_dict(raw) for raw in co2_data.co2_schedule.synced_scenes]
        remaining = list(previous)
        try:
            await _async_cancel_into(co2_data, remaining, old_delay)
        finally:
            await _async_persist_sync_state(co2_data, remaining, [], old_delay, 0)


async def _async_apply_sync(
    co2_data: Co2ChihirosData,
    old_scenes: list[Co2LinkedScene],
    old_delay: int,
    new_scenes: list[Co2LinkedScene],
    delay_minutes: int,
    manual_on: bool | None,
) -> None:
    remaining_old = list(old_scenes)
    written_new: list[Co2LinkedScene] = []
    persisted_delay = delay_minutes
    try:
        await _async_cancel_into(co2_data, remaining_old, old_delay)
        if manual_on is not None:
            persisted_delay = 0
            await co2_data.device.set_linked_manual(on=manual_on)
            await co2_data.co2_schedule.async_set_manual_state(manual_on)
        else:
            await _async_write_into(co2_data, new_scenes, written_new, delay_minutes)
    finally:
        if remaining_old != old_scenes or written_new or (not old_scenes and old_delay != 0):
            await _async_persist_sync_state(co2_data, remaining_old, written_new, old_delay, persisted_delay)


async def async_sync_co2_from_light(
    co2_entry: ConfigEntry,
    co2_data: Co2ChihirosData,
    light_data: LedChihirosData,
    *,
    force: bool = False,
) -> bool:
    """Mirror a master light's saved schedule onto a linked New/Smart CO2 controller."""
    async with co2_data.co2_schedule.linking_lock:
        delay_minutes = int(co2_entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0)
        new_scenes, manual_on = extract_light_scenes(light_data)
        old_delay = co2_data.co2_schedule.synced_delay_minutes
        old_scenes = [Co2LinkedScene.from_dict(raw) for raw in co2_data.co2_schedule.synced_scenes]
        unchanged = _scene_keys(old_scenes) == _scene_keys(new_scenes) and old_delay == delay_minutes
        if not force and manual_on is None and unchanged:
            return False
        await _async_apply_sync(co2_data, old_scenes, old_delay, new_scenes, delay_minutes, manual_on)
        return True


async def async_propagate_light_to_linked_co2(hass: HomeAssistant, light_data: LedChihirosData) -> None:
    """Propagate a master light schedule update to every linked CO2 controller."""
    for entry, co2_data in linked_co2_entries(hass, light_data.device.address):
        try:
            await async_sync_co2_from_light(entry, co2_data, light_data)
        except Exception:  # noqa: BLE001 — one offline slave must not fail light programming
            _LOGGER.warning("Failed to sync linked CO2 %s from light %s", co2_data.device.name, light_data.device.name)


def find_light_data_by_address(hass: HomeAssistant, address: str) -> LedChihirosData | None:
    """Return loaded ``LedChihirosData`` matching ``address`` if available."""
    target = address.upper()
    for data in hass.data.get(DOMAIN, {}).values():
        if isinstance(data, LedChihirosData) and data.device.address.upper() == target:
            return data
    return None


def _disambiguate_light_labels(raw: list[tuple[str, str]]) -> list[dict[str, str]]:
    name_counts = Counter(name for _addr, name in raw)
    suffixed = [(addr, name, f"{name} ({addr[-5:]})" if name_counts[name] > 1 else name) for addr, name in raw]
    label_counts = Counter(label for _addr, _name, label in suffixed)
    items = [
        {"address": addr, "name": f"{name} ({addr})" if label_counts[label] > 1 else label}
        for addr, name, label in suffixed
    ]
    items.sort(key=lambda item: (item["name"].lower(), item["address"].upper()))
    return items


def co2_linked_card_state(hass: HomeAssistant, entry: ConfigEntry | None, data: Co2ChihirosData) -> dict[str, Any]:
    """Return shared linked-CO2 metadata for the dashboard card and select entity."""
    raw = [
        (light.device.address, light.title or light.device.name)
        for light in hass.data.get(DOMAIN, {}).values()
        if isinstance(light, LedChihirosData)
    ]
    lights = _disambiguate_light_labels(raw)
    master_addr = entry.data.get(CONF_CO2_MASTER_ADDRESS) if entry else None
    delay = int(entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0) if entry else 0
    target = str(master_addr or "").upper()
    master_name = next((item["name"] for item in lights if item["address"].upper() == target), None)
    return {
        "linked_master": master_addr,
        "linked_master_name": master_name,
        "linked_delay_minutes": delay,
        "synced_scenes": data.co2_schedule.synced_scenes,
        "available_lights": lights,
    }


def entry_for_address(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    """Return the config entry matching ``address`` if present."""
    return _config_entry_for_address(hass, address)
