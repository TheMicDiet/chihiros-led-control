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
from .lib.chihiros_led_control.protocol.co2 import shift_window_minutes, validate_linked_scene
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

    def legacy_weekdays(self, delay: int) -> int:
        """Return the weekday mask installed by pre-upgrade weekday rotation."""
        start = self.start_time
        days = ((start.hour * 60 + start.minute + delay) // 1440) % 7
        return ((self.weekdays >> days) | (self.weekdays << (7 - days))) & 0x7F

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


_LIGHT_CHANGE_PENDING_KEY = f"{DOMAIN}_co2_light_change_pending"


@callback
def _async_flush_light_entries_changed(hass: HomeAssistant) -> None:
    hass.data.pop(_LIGHT_CHANGE_PENDING_KEY, None)
    for data in hass.data.get(DOMAIN, {}).values():
        if isinstance(data, Co2ChihirosData) and data.device.supports_linked_co2:
            data.coordinator.async_update_listeners()


@callback
def async_notify_light_entries_changed(hass: HomeAssistant) -> None:
    """Coalesce linked controller refreshes across simultaneous light entry changes."""
    if hass.data.get(_LIGHT_CHANGE_PENDING_KEY):
        return
    hass.data[_LIGHT_CHANGE_PENDING_KEY] = True
    hass.loop.call_soon(_async_flush_light_entries_changed, hass)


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
    async with data.co2_schedule.linking_lock:
        _check_loaded(hass, entry, data)
        if master is not None and find_light_data_by_address(hass, master.device.address) is not master:
            raise HomeAssistantError("Master light is not loaded")
        try:
            if master is None:
                await _async_cancel_synced_scenes_locked(data)
                new_data = dict(entry.data)
                new_data.pop(CONF_CO2_MASTER_ADDRESS, None)
                new_data[CONF_CO2_DELAY_MINUTES] = 0
            else:
                old_master = str(entry.data.get(CONF_CO2_MASTER_ADDRESS) or "")
                new_data = {**entry.data, CONF_CO2_MASTER_ADDRESS: master.device.address, CONF_CO2_DELAY_MINUTES: delay}
                if sync_now:
                    await _async_sync_locked(data, master, delay, force=True)
                elif old_master.upper() != master.device.address.upper():
                    await _async_cancel_synced_scenes_locked(data)
            hass.config_entries.async_update_entry(entry, data=new_data)
        except _LINK_ERRORS as ex:
            raise HomeAssistantError(f"Could not change CO2 master: {ex}") from ex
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


def _check_loaded(hass: HomeAssistant, entry: ConfigEntry, data: Co2ChihirosData) -> None:
    if hass.data.get(DOMAIN, {}).get(entry.entry_id) is not data:
        raise HomeAssistantError("CO2 controller is not loaded")


def _scene_keys(scenes: Sequence[Co2LinkedScene]) -> set[str]:
    return {scene.key for scene in scenes}


async def _async_cancel_synced_scenes_locked(co2_data: Co2ChihirosData, *, clear_manual: bool = True) -> None:
    schedule = co2_data.co2_schedule
    delay = schedule.synced_delay_minutes
    remaining = [Co2LinkedScene.from_dict(raw) for raw in schedule.recoverable_scenes]
    rotated = schedule.synced_rotated
    if remaining:
        await schedule.async_set_synced_scenes(
            [scene.as_dict() for scene in remaining], delay_minutes=delay, pending=True, rotated=rotated
        )
    for scene in tuple(remaining):
        start, end = scene.start_time, scene.end_time
        weekdays = scene.weekdays
        offset = delay
        if rotated:
            # Snapshots written by releases that rotated weekdays cancel their exact rotated wire frame.
            weekdays = scene.legacy_weekdays(delay)
            start, end = shift_window_minutes(start, end, delay)
            offset = 0
        await co2_data.device.set_linked_scene(start, end, weekdays, cancel=True, offset_minutes=offset)
        remaining.pop(0)
        await schedule.async_set_synced_scenes(
            [item.as_dict() for item in remaining],
            delay_minutes=delay if remaining else 0,
            pending=bool(remaining),
            rotated=rotated and bool(remaining),
        )
    if clear_manual and schedule.synced_manual_on:
        await co2_data.device.set_linked_manual(on=False)
        await schedule.async_set_manual_state(False, from_sync=False)


async def async_cancel_synced_scenes(co2_data: Co2ChihirosData) -> None:
    """Cancel every previously synced scene on a CO2 controller and clear the snapshot."""
    async with co2_data.co2_schedule.linking_lock:
        await _async_cancel_synced_scenes_locked(co2_data)


def _validate_light_scenes(scenes: Sequence[Co2LinkedScene], delay_minutes: int) -> None:
    """Reject invalid master periods before cancelling any installed scenes."""
    for scene in scenes:
        start, end = scene.start_time, scene.end_time
        if start > end and end != datetime.time.min:
            raise ValueError("Master light periods cannot span midnight")
        validate_linked_scene(start, end, scene.weekdays, offset_minutes=delay_minutes)


async def _async_sync_locked(
    co2_data: Co2ChihirosData, light_data: LedChihirosData, delay_minutes: int, *, force: bool
) -> bool:
    schedule = co2_data.co2_schedule
    new_scenes, manual_on = extract_light_scenes(light_data)
    old_scenes = [Co2LinkedScene.from_dict(raw) for raw in schedule.recoverable_scenes]
    unchanged = _scene_keys(old_scenes) == _scene_keys(new_scenes) and schedule.synced_delay_minutes == delay_minutes
    if (
        not force
        and manual_on is None
        and unchanged
        and not schedule.synced_manual_on
        and not schedule.synced_pending
        and not schedule.synced_rotated
    ):
        return False
    if manual_on is None:
        _validate_light_scenes(new_scenes, delay_minutes)
    await _async_cancel_synced_scenes_locked(co2_data, clear_manual=manual_on is None)
    if manual_on is not None:
        await co2_data.device.set_linked_manual(on=manual_on)
        await schedule.async_set_manual_state(manual_on, from_sync=True)
    else:
        written: list[Co2LinkedScene] = []
        for scene in new_scenes:
            written.append(scene)
            await schedule.async_set_synced_scenes(
                [item.as_dict() for item in written], delay_minutes=delay_minutes, pending=True, rotated=False
            )
            await co2_data.device.set_linked_scene(
                scene.start_time, scene.end_time, scene.weekdays, offset_minutes=delay_minutes
            )
        await schedule.async_set_synced_scenes(
            [item.as_dict() for item in written], delay_minutes=delay_minutes if written else 0, rotated=False
        )
    return True


async def async_sync_co2_from_light(
    co2_entry: ConfigEntry,
    co2_data: Co2ChihirosData,
    light_data: LedChihirosData,
    *,
    force: bool = False,
    delay_override: int | None = None,
) -> bool:
    """Mirror a master light's saved schedule onto a linked New/Smart CO2 controller."""
    async with co2_data.co2_schedule.linking_lock:
        return await _async_sync_co2_from_light_locked(
            co2_entry, co2_data, light_data, force=force, delay_override=delay_override
        )


async def _async_sync_co2_from_light_locked(
    co2_entry: ConfigEntry,
    co2_data: Co2ChihirosData,
    light_data: LedChihirosData,
    *,
    force: bool = False,
    delay_override: int | None = None,
) -> bool:
    hass = co2_data.coordinator.hass
    _check_loaded(hass, co2_entry, co2_data)
    if (
        str(co2_entry.data.get(CONF_CO2_MASTER_ADDRESS, "")).upper() != light_data.device.address.upper()
        or find_light_data_by_address(hass, light_data.device.address) is not light_data
    ):
        return False
    store = light_data.light_schedule
    if store.saved_kind in ("partial", "writing"):
        raise HomeAssistantError(
            f"Master light {light_data.title or light_data.device.name} schedule is {store.saved_kind}; "
            "save a complete light schedule before syncing CO2"
        )
    delay_minutes = (
        int(co2_entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0) if delay_override is None else delay_override
    )
    return await _async_sync_locked(co2_data, light_data, delay_minutes, force=force)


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
    schedule = data.co2_schedule
    scenes = schedule.synced_scenes
    if schedule.synced_rotated:
        scenes = [
            {**raw, "installed_weekdays": Co2LinkedScene.from_dict(raw).legacy_weekdays(schedule.synced_delay_minutes)}
            for raw in scenes
        ]
    return {
        "linked": bool(master_addr),
        "linked_master": master_addr,
        "linked_master_name": master_name,
        "linked_delay_minutes": delay,
        "synced_scenes": scenes,
        "synced_delay_minutes": schedule.synced_delay_minutes,
        "available_lights": lights,
    }


def entry_for_address(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    """Return the config entry matching ``address`` if present."""
    return _config_entry_for_address(hass, address)
