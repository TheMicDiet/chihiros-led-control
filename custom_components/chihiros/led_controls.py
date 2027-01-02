"""Local lamp control state for temporary lighting, acclimatization, and schedule history."""

from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass, fields
from functools import cached_property
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import Entity, EntityCategory
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .acclimation import Acclimation
from .entity import chihiros_device_info, chihiros_unique_id
from .lib.chihiros_led_control.led_timing import curve_level, scene_factor
from .lib.chihiros_led_control.models import LedControllerMode, LedSpec
from .lib.chihiros_led_control.schedule_validation import SCHEDULE_WEEKDAYS
from .models import LedChihirosData
from .storage import DeferredProgramStore
from .temporary_light import TemporaryLight


@dataclass
class LightSceneDraft:
    """Editable timed-lighting settings, never presented as device readback."""

    temporary_minutes: int = 15
    temporary_brightness: int = 50
    acclim_start: int = 50
    acclim_weeks: int = 4


@dataclass(frozen=True)
class LightScheduleWrite:
    """The last explicit schedule write completed by Home Assistant."""

    sent_at: datetime.datetime
    attributes: dict[str, Any]

    @cached_property
    def _daily_points(self) -> dict[int, list[tuple[int, int]]]:
        """Index the confirmed curve once, including points beyond midnight."""
        return {
            int(channel): sorted({minute % 1440: level for minute, level in points}.items())
            for channel, points in self.attributes["curve"].items()
        }

    @cached_property
    def _parsed_periods(self) -> tuple[tuple[frozenset[str] | None, int, int, int, Any], ...]:
        """Pre-parse scene periods once so minute ticks avoid reparsing ISO times."""
        periods = self.attributes.get("periods")
        if not periods:
            return ()
        parsed: list[tuple[frozenset[str] | None, int, int, int, Any]] = []
        for period in periods:
            days = period.get("weekdays")
            day_set = None if (not days or "everyday" in days) else frozenset(days)
            start = datetime.time.fromisoformat(period["start"])
            end = datetime.time.fromisoformat(period["end"])
            parsed.append(
                (
                    day_set,
                    start.hour * 60 + start.minute,
                    end.hour * 60 + end.minute or 1439,
                    period["ramp_up_minutes"],
                    period["brightness"],
                )
            )
        return tuple(parsed)

    def levels_at(self, now: datetime.datetime, channels: dict[str, int]) -> dict[int, int] | None:
        """Resolve the actual HA write, including any acclimatization scaling, in app units."""
        minute = now.hour * 60 + now.minute
        if self.attributes.get("curve"):
            return {ch: curve_level(points, minute) for ch, points in self._daily_points.items()}
        if not (periods := self._parsed_periods):
            return None
        weekday = SCHEDULE_WEEKDAYS[now.weekday()]
        for day_set, start_min, end_min, ramp, levels in periods:
            if day_set is not None and weekday not in day_set:
                continue
            factor = scene_factor(minute, start_min, end_min, ramp)
            if not factor:
                continue
            if isinstance(levels, int):
                primary = channels["white"] if "white" in channels else min(channels.values())
                return {primary: round(levels * factor)}
            return {channels[name]: round(level * factor) for name, level in levels.items()}
        return {}


def light_schedule_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the lamp's address-scoped control and restore state."""
    key = f"chihiros_light_controls_{address.lower().replace(':', '_')}"
    return Store(hass, 1, key, atomic_writes=True)


class LightScheduleStore:
    """Persist timed-program state and the last successful schedule/curve write."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Initialize empty lamp state before calling ``async_load``."""
        self.draft = LightSceneDraft()
        self.last_sent: LightScheduleWrite | None = None
        self.temporary = TemporaryLight()
        self.acclimation = Acclimation()
        self.manual_levels: dict[str, int] = {}
        self.last_manual_levels: dict[str, int] = {}
        self.auto_controller: LedControllerMode | None = None
        self.managed_periods: list[dict[str, Any]] | None = None
        self.saved_kind = "unknown"
        self._hass = hass
        self._signal = f"chihiros_light_draft_{address}"
        self._state = DeferredProgramStore(hass, light_schedule_store(hass, address), self._storage_data, 5)

    async def async_load(self) -> None:
        """Load the local record without sending any commands."""
        saved = await self._state.store.async_load() or {}
        values = {field.name: saved[field.name] for field in fields(self.draft) if field.name in saved}
        self.draft = LightSceneDraft(**values)
        self.manual_levels = saved.get("manual_levels", {})
        self.last_manual_levels = saved.get("last_manual_levels", {})
        if controller := saved.get("auto_controller"):
            self.auto_controller = LedControllerMode(controller)
        self.managed_periods = saved.get("managed_periods")
        self.saved_kind = saved.get("saved_kind", "unknown")
        self.temporary.load(saved)
        self.acclimation.load(saved)
        if self.saved_kind == "writing":
            # A restart during replacement leaves the device program uncertain.
            self.saved_kind = "partial"
            self.managed_periods = None
            self.auto_controller = None
            self.acclimation.cancel()
        if (last_sent := saved.get("last_sent")) and (sent_at := dt_util.parse_datetime(last_sent["sent_at"])):
            self.last_sent = LightScheduleWrite(sent_at, last_sent["attributes"])
        if "saved_kind" not in saved:
            self.saved_kind = self._legacy_kind()

    def _legacy_kind(self) -> str:
        """Migrate only authoritative records, never infer a program from a draft."""
        if self.managed_periods:
            return "scene"
        if self.last_sent and self.auto_controller == LedControllerMode.CUSTOM_CURVE:
            if self.last_sent.attributes["operation"] == "set_auto_curve":
                return "curve"
        return "unknown"

    @property
    def saved_curve(self) -> dict[str, list[list[int]]] | None:
        """Return the last confirmed HA curve, never stale history or device readback."""
        if self.saved_kind == "curve" and self.last_sent is not None:
            return self.last_sent.attributes.get("curve")
        return None

    @callback
    def supersede(self, data: LedChihirosData, levels: dict[str, int] | None = None) -> None:
        """Retire pending overrides in the same lock as the newer lamp command."""
        if self.temporary.active or levels is None:
            self.manual_levels.clear()
        self.temporary.cancel()
        if self.acclimation.active:
            self._supersede_acclimation()
        if levels is not None:
            self.manual_levels.update(levels)
        self.async_changed()
        data.coordinator.async_update_listeners()

    def _supersede_acclimation(self) -> None:
        """Retain the last accepted step, or mark its outcome uncertain."""
        if not self.acclimation.attributes["error"] and self.last_sent is not None:
            periods = self.last_sent.attributes.get("periods")
            if periods is not None:
                self.managed_periods = periods
                self.acclimation.cancel()
                return
        self.saved_kind = "partial"
        self.managed_periods = None
        self.acclimation.cancel()

    @callback
    def async_record_write(self, operation: str, **details: Any) -> None:
        """Save exactly what the successful schedule action requested, not device readback."""
        self.last_sent = LightScheduleWrite(dt_util.utcnow(), {"operation": operation, **details})
        self.async_changed()

    def _storage_data(self) -> dict[str, Any]:
        data = asdict(self.draft)
        data.update(
            temporary=self.temporary.dump(),
            acclimation=self.acclimation.dump(),
            manual_levels=self.manual_levels.copy(),
            last_manual_levels=self.last_manual_levels.copy(),
            auto_controller=self.auto_controller,
            managed_periods=self.managed_periods,
            saved_kind=self.saved_kind,
        )
        if (last_sent := self.last_sent) is not None:
            data["last_sent"] = {"sent_at": last_sent.sent_at.isoformat(), "attributes": last_sent.attributes}
        return data

    @callback
    def async_changed(self) -> None:
        """Persist local changes shortly."""
        self._state.async_mark_dirty()
        self.notify_draft()

    @callback
    def notify_draft(self) -> None:
        """Refresh listeners subscribed to this lamp's schedule state."""
        async_dispatcher_send(self._hass, self._signal)

    async def async_flush(self) -> None:
        """Persist pending edits and report errors before destructive device commands."""
        try:
            await self._state.async_flush()
        except WriteError as ex:
            raise HomeAssistantError("Failed to save light schedule state") from ex

    async def async_close(self) -> None:
        """Finish persistence before the config entry can reload or remove the store."""
        self.temporary.close()
        self.acclimation.close()
        await self._state.async_close()


def supports_light_schedule(data: LedChihirosData) -> bool:
    """Return whether the lamp profile has a scene programming path."""
    spec = data.device.model.spec
    return isinstance(spec, LedSpec) and spec.scene_min_firmware is not None and bool(data.device.colors)


class LightSceneEntity(Entity):
    """Shared setup for timed lighting program controls."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG
    _offline_draft = False

    def __init__(self, data: LedChihirosData, store: LightScheduleStore, key: str, translation_key: str) -> None:
        """Initialize a control with a stable unique ID."""
        super().__init__()
        self.coordinator = data.coordinator
        self._data = data
        self._store = store
        self._attr_unique_id = chihiros_unique_id(data.coordinator.address, f"light_{key}")
        self._attr_device_info = chihiros_device_info(data.device, data.coordinator.address)
        self._attr_translation_key = translation_key

    async def async_added_to_hass(self) -> None:
        """Subscribe to state updates and, for online controls, availability."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._store._signal, self.async_write_ha_state))
        if not self._offline_draft:
            self.async_on_remove(self.coordinator.async_add_listener(self._handle_coordinator_update))

    @callback
    def _handle_coordinator_update(self) -> None:
        """Ignore passive BLE telemetry frames that cannot change timed-lighting controls."""
        if self.coordinator.active_notification is not None:
            return
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return whether the device can be reached."""
        return self.coordinator.always_available or self.coordinator.available


class LightSceneNumber(LightSceneEntity, NumberEntity):
    """A staged timed-lighting setting."""

    _offline_draft = True
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(self, data: LedChihirosData, key: str, name: str, minimum: int, maximum: int, unit: str) -> None:
        """Initialize a bounded numeric field."""
        self._key = key
        super().__init__(data, data.light_schedule, key, name)
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum
        self._attr_native_unit_of_measurement = unit
        if key.startswith("acclim_"):
            self._attr_icon = "mdi:sprout"
        elif key.startswith("temporary_"):
            self._attr_icon = "mdi:lightbulb-on-outline"

    @property
    def available(self) -> bool:
        """Allow editing timed-lighting settings while the lamp is unavailable."""
        return True

    @property
    def native_value(self) -> int:
        """Return the staged setting."""
        return getattr(self._store.draft, self._key)

    async def async_set_native_value(self, value: float) -> None:
        """Stage a setting without writing to the lamp."""
        setattr(self._store.draft, self._key, int(value))
        self._store.async_changed()


class LightProgramSwitch(LightSceneEntity, SwitchEntity):
    """Run or end a local timed lighting program."""

    def __init__(self, data: LedChihirosData, key: str, program: TemporaryLight | Acclimation) -> None:
        """Expose the timer state, not an assumed lamp reading."""
        super().__init__(data, data.light_schedule, key, key)
        self._program = program
        if isinstance(program, TemporaryLight):
            self._attr_entity_category = None
            self._attr_icon = "mdi:lightbulb-on-outline"
        else:
            self._attr_icon = "mdi:sprout"

    @property
    def available(self) -> bool:
        """Keep pending restores visible even when the lamp is offline."""
        return self._program.active or self.coordinator.always_available or super().available

    @property
    def is_on(self) -> bool:
        """Return whether HA is managing this program."""
        return self._program.active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show active settings and any pending recovery."""
        return {**self._program.attributes, "can_start": self._program.can_start(self._data)}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start using the staged settings."""
        await self._program.async_turn_on(self._data)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End early and restore the original settings."""
        await self._program.async_turn_off(self._data)


def light_control_entities(data: object, platform: str) -> list[Any]:
    """Expose temporary lighting and acclimatization controls where supported."""
    if not isinstance(data, LedChihirosData) or not data.device.colors:
        return []
    store = data.light_schedule
    if platform == "switch":
        switches = [LightProgramSwitch(data, "temporary_light", store.temporary)]
        if supports_light_schedule(data):
            switches.append(LightProgramSwitch(data, "acclimatization", store.acclimation))
        return switches
    if platform == "number":
        numbers = [
            LightSceneNumber(data, "temporary_brightness", "temporary_brightness", 1, 100, PERCENTAGE),
            LightSceneNumber(data, "temporary_minutes", "temporary_minutes", 1, 120, UnitOfTime.MINUTES),
        ]
        if supports_light_schedule(data):
            numbers.extend(
                (
                    LightSceneNumber(data, "acclim_start", "acclim_start", 10, 99, PERCENTAGE),
                    LightSceneNumber(data, "acclim_weeks", "acclim_weeks", 1, 12, UnitOfTime.WEEKS),
                )
            )
        return numbers
    return []
