"""Local lamp scene draft and last schedule write."""

from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass, fields
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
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
from .models import LedChihirosData
from .schedule_services import _primary_channel, async_apply_schedule
from .storage import async_write_program
from .temporary_light import TemporaryLight
from .vendor.chihiros_led_control.models import LedControllerMode, LedSpec


@dataclass
class LightSceneDraft:
    """Editable settings, never presented as device readback."""

    on_time: str = "00:00"
    off_time: str = "00:00"
    brightness: int = 100
    ramp_minutes: int = 0
    temporary_minutes: int = 15
    temporary_brightness: int = 50
    acclim_start: int = 50
    acclim_weeks: int = 4


@dataclass(frozen=True)
class LightScheduleWrite:
    """The last explicit schedule write completed by Home Assistant."""

    sent_at: datetime.datetime
    attributes: dict[str, Any]


def light_schedule_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Return the lamp's address-scoped control and restore state."""
    key = f"chihiros_light_controls_{address.lower().replace(':', '_')}"
    return Store(hass, 1, key, atomic_writes=True)


def _is_blank_scene(periods: list[dict[str, Any]] | None) -> bool:
    """Return whether periods equal the untouched blank default scene."""
    if not periods or len(periods) != 1:
        return False
    period = periods[0]
    defaults = (period.get("start"), period.get("end"), period.get("ramp_up_minutes"), period.get("weekdays"))
    if defaults != ("00:00", "00:00", 0, ["everyday"]):
        return False
    brightness = period.get("brightness")
    if isinstance(brightness, dict):
        return bool(brightness) and all(level == 100 for level in brightness.values())
    return brightness == 100


class LightScheduleStore:
    """Persist the local draft separately from the last successful schedule write."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Keep the scene fields of existing light-control drafts."""
        self.draft = LightSceneDraft()
        self.last_sent: LightScheduleWrite | None = None
        self.temporary = TemporaryLight()
        self.acclimation = Acclimation()
        self.manual_levels: dict[str, int] = {}
        self.auto_controller: LedControllerMode | None = None
        self.managed_periods: list[dict[str, Any]] | None = None
        self.draft_periods: list[dict[str, Any]] = []
        self.draft_curve: dict[str, list[list[int]]] | None = None
        self.scene_baseline: list[dict[str, Any]] | None = None
        self.curve_baseline: dict[str, list[list[int]]] = {}
        self.curve_channel: str | None = None
        self.curve_point = 0
        self.saved_kind = "unknown"
        self._dirty = False
        self._revision = 0
        self._hass = hass
        self._signal = f"chihiros_light_draft_{address}"
        self._store = light_schedule_store(hass, address)

    async def async_load(self) -> None:
        """Load the local record without sending any commands."""
        saved = await self._store.async_load() or {}
        values = {field.name: saved[field.name] for field in fields(self.draft) if field.name in saved}
        self.draft = LightSceneDraft(**values)
        self.manual_levels = saved.get("manual_levels", {})
        if controller := saved.get("auto_controller"):
            self.auto_controller = LedControllerMode(controller)
        self.managed_periods = saved.get("managed_periods")
        self.draft_periods = saved.get("draft_periods") or [
            {
                "start": self.draft.on_time,
                "end": self.draft.off_time,
                "ramp_up_minutes": self.draft.ramp_minutes,
                "weekdays": ["everyday"],
                "brightness": self.draft.brightness,
            }
        ]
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
        self.draft_curve = saved.get("draft_curve", self.saved_curve)
        baseline = saved.get("scene_baseline", self.managed_periods if self.saved_kind == "scene" else None)
        self.scene_baseline = None if _is_blank_scene(baseline) else baseline
        self.curve_baseline = saved.get(
            "curve_baseline",
            self.saved_curve if self.saved_kind == "curve" and self.saved_curve is not None else {},
        )

    def _legacy_kind(self) -> str:
        """Migrate only authoritative records, never infer a program from the draft."""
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

    @property
    def curve(self) -> dict[str, list[list[int]]]:
        """Get the offline draft, independent of subsequent device writes."""
        return self.draft_curve or {}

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
            manual_levels=self.manual_levels,
            auto_controller=self.auto_controller,
            managed_periods=self.managed_periods,
            draft_periods=self.draft_periods,
            draft_curve=self.draft_curve,
            scene_baseline=self.scene_baseline,
            curve_baseline=self.curve_baseline,
            saved_kind=self.saved_kind,
        )
        if (last_sent := self.last_sent) is not None:
            data["last_sent"] = {"sent_at": last_sent.sent_at.isoformat(), "attributes": last_sent.attributes}
        return data

    @callback
    def set_draft_periods(self, periods: list[dict[str, Any]], primary: str) -> None:
        """Replace the offline draft and mirror its first row into native fields."""
        self.draft_periods = periods
        first = periods[0]
        self.draft.on_time = first["start"]
        self.draft.off_time = first["end"]
        self.draft.ramp_minutes = first["ramp_up_minutes"]
        brightness = first["brightness"]
        self.draft.brightness = brightness.get(primary, 0) if isinstance(brightness, dict) else brightness
        self.async_changed()

    @callback
    def async_changed(self) -> None:
        """Persist local changes shortly."""
        self._dirty = True
        self._revision += 1
        self._store.async_delay_save(self._storage_data, 5)
        self.notify_draft()

    @callback
    def notify_draft(self) -> None:
        """Refresh only this lamp's editor controls."""
        async_dispatcher_send(self._hass, self._signal)

    async def async_flush(self) -> None:
        """Persist pending edits before unload."""
        if self._dirty:
            revision = self._revision
            try:
                await async_write_program(self._store, self._storage_data())
            except WriteError as ex:
                raise HomeAssistantError("Failed to save light schedule state") from ex
            if self._revision == revision:
                self._dirty = False


def supports_light_schedule(data: LedChihirosData) -> bool:
    """Return whether the lamp profile has a scene programming path."""
    spec = data.device.model.spec
    return isinstance(spec, LedSpec) and spec.scene_min_firmware is not None and bool(data.device.colors)


class LightSceneEntity(Entity):
    """Shared setup for the native scene editor controls."""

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
        """Subscribe to draft changes and, for online controls, availability."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._store._signal, self.async_write_ha_state))
        if not self._offline_draft:
            self.async_on_remove(self.coordinator.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        """Return whether the device can be reached."""
        return self.coordinator.always_available or self.coordinator.available


class LightSceneSetting(LightSceneEntity):
    """An offline-editable field of the scene draft."""

    _offline_draft = True

    @property
    def available(self) -> bool:
        """Allow editing the draft while the device is unavailable."""
        return True

    @callback
    def _async_changed(self, key: str, value: str | int) -> None:
        """Keep published HA state immutable while editing the first scene."""
        setattr(self._store.draft, key, value)
        if key in ("on_time", "off_time", "ramp_minutes", "brightness"):
            field = {"on_time": "start", "off_time": "end", "ramp_minutes": "ramp_up_minutes"}.get(key, key)
            first, *rest = self._store.draft_periods
            updated = {**first, field: value}
            if key == "brightness" and isinstance(first[field], dict):
                channels = self._data.device.colors
                primary = _primary_channel(channels)
                updated[field] = {**first[field], primary: value}
            self._store.draft_periods = [updated, *rest]
        self._store.async_changed()


class LightSceneTime(LightSceneSetting, TimeEntity):
    """Clock time at which the scene starts or ends."""

    def __init__(self, data: LedChihirosData, store: LightScheduleStore, *, start: bool) -> None:
        """Initialize a start or end field."""
        self._key = "on_time" if start else "off_time"
        super().__init__(data, store, self._key, "schedule_on_time" if start else "schedule_off_time")

    @property
    def native_value(self) -> datetime.time:
        """Return the draft time."""
        return datetime.time.fromisoformat(getattr(self._store.draft, self._key))

    async def async_set_value(self, value: datetime.time) -> None:
        """Stage a time without writing to the lamp."""
        self._async_changed(self._key, value.isoformat(timespec="minutes"))


class LightSceneNumber(LightSceneSetting, NumberEntity):
    """A staged scene or timed lighting setting."""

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
    def native_value(self) -> int:
        """Return the draft setting."""
        return getattr(self._store.draft, self._key)

    async def async_set_native_value(self, value: float) -> None:
        """Stage a setting without writing to the lamp."""
        self._async_changed(self._key, int(value))


class LightSceneApplyButton(LightSceneEntity, ButtonEntity):
    """Explicitly replace the stored scene program."""

    _attr_icon = "mdi:content-save"

    def __init__(self, data: LedChihirosData, store: LightScheduleStore) -> None:
        """Initialize the apply action."""
        super().__init__(data, store, "schedule_apply", "replace_light_schedule")
        self._data = data

    @property
    def available(self) -> bool:
        """Allow a write when the lamp is reachable or simulated."""
        return self.coordinator.always_available or super().available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the draft and the last known complete HA-managed baseline."""
        store = self._store
        saved = store.managed_periods
        return {
            "draft_periods": store.draft_periods,
            "draft_baseline_periods": store.scene_baseline,
            "saved_periods": [] if store.saved_kind == "cleared" else saved,
            "saved_kind": store.saved_kind,
            "schedule_dirty": (
                not _is_blank_scene(store.draft_periods)
                if store.scene_baseline is None
                else store.scene_baseline != store.draft_periods
            ),
        }

    async def async_press(self) -> None:
        """Write the complete staged program through the schedule action path."""
        await async_apply_schedule(self._data, self._store.draft_periods)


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


def _program_entities(data: LedChihirosData, platform: str) -> list[Any]:
    store = data.light_schedule
    if platform == "switch":
        switches = [LightProgramSwitch(data, "temporary_light", store.temporary)]
        if supports_light_schedule(data):
            switches.append(LightProgramSwitch(data, "acclimatization", store.acclimation))
        return switches
    numbers = [
        LightSceneNumber(data, "temporary_brightness", "temporary_brightness", 1, 100, PERCENTAGE),
        LightSceneNumber(data, "temporary_minutes", "temporary_minutes", 1, 120, UnitOfTime.MINUTES),
    ]
    if supports_light_schedule(data):
        numbers.extend(
            (
                LightSceneNumber(data, "brightness", "schedule_brightness", 0, 100, PERCENTAGE),
                LightSceneNumber(data, "ramp_minutes", "schedule_ramp", 0, 255, UnitOfTime.MINUTES),
                LightSceneNumber(data, "acclim_start", "acclim_start", 10, 99, PERCENTAGE),
                LightSceneNumber(data, "acclim_weeks", "acclim_weeks", 1, 12, UnitOfTime.WEEKS),
            )
        )
    return numbers


def light_control_entities(data: object, platform: str) -> list[Any]:
    """Expose temporary lighting on controllable lamps and scenes where supported."""
    if not isinstance(data, LedChihirosData) or not data.device.colors:
        return []
    if platform in ("number", "switch"):
        return _program_entities(data, platform)
    if not supports_light_schedule(data):
        return []
    store = data.light_schedule
    if platform == "time":
        return [LightSceneTime(data, store, start=start) for start in (True, False)]
    return [LightSceneApplyButton(data, store)]
