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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from .const import CONF_CO2_DELAY_MINUTES, CONF_CO2_MASTER_ADDRESS, DOMAIN
from .models import Co2ChihirosData, LedChihirosData
from .vendor.chihiros_led_control.weekday_encoding import WeekdaySelect, encode_selected_weekdays

_LOGGER = logging.getLogger(__name__)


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
    level_sum = _period_level_sum(period.get("brightness", 100))
    if weekdays == 0 or level_sum <= 0:
        return None
    return Co2LinkedScene(start, end, weekdays), (level_sum > 0 if start == end else None)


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


async def async_cancel_synced_scenes(co2_data: Co2ChihirosData) -> None:
    """Cancel every previously synced scene on a CO2 controller and clear the snapshot."""
    previous = co2_data.co2_schedule.synced_scenes
    for raw in previous:
        scene = Co2LinkedScene.from_dict(raw)
        await co2_data.device.set_linked_scene(scene.start_time, scene.end_time, scene.weekdays, cancel=True)
    await co2_data.co2_schedule.async_set_synced_scenes([])


async def async_sync_co2_from_light(
    co2_entry: ConfigEntry,
    co2_data: Co2ChihirosData,
    light_data: LedChihirosData,
    *,
    force: bool = False,
) -> bool:
    """Mirror a master light's saved schedule onto a linked New/Smart CO2 controller."""
    delay_minutes = int(co2_entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0)
    new_scenes, manual_on = extract_light_scenes(light_data)
    old_scenes = [Co2LinkedScene.from_dict(raw) for raw in co2_data.co2_schedule.synced_scenes]
    old_keys = {scene.key for scene in old_scenes}
    new_keys = {scene.key for scene in new_scenes}
    if not force and manual_on is None and old_keys == new_keys:
        return False

    for old in old_scenes:
        await co2_data.device.set_linked_scene(old.start_time, old.end_time, old.weekdays, cancel=True)

    if manual_on is not None:
        await co2_data.device.set_linked_manual(on=manual_on)
        await co2_data.co2_schedule.async_set_manual_state(manual_on)
    else:
        for scene in new_scenes:
            await co2_data.device.set_linked_scene(
                scene.start_time,
                scene.end_time,
                scene.weekdays,
                cancel=False,
                offset_minutes=delay_minutes,
            )

    await co2_data.co2_schedule.async_set_synced_scenes([scene.as_dict() for scene in new_scenes])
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


def light_entry_for_address(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    """Return the config entry matching ``address`` if present."""
    return _config_entry_for_address(hass, address)
