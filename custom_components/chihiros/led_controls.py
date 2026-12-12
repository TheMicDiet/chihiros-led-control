"""Home Assistant-side light features: feeding light, managed schedule, sun cycle and acclimatization.

All of these run in Home Assistant and drive the lamp with the same commands
as the vendor app: manual levels for the feeding light, and a one-period scene
schedule (written with ``replace_settings``) for the managed schedule. The lamp
keeps playing the last written schedule on its own when Home Assistant is down.

Settings persist in one store per lamp. Nothing is written to the lamp until
the user turns the feeding light or the managed schedule on.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from typing import Any, cast

from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothCoordinatorEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.time import TimeEntity
from homeassistant.const import PERCENTAGE, SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET, UnitOfTime
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.event import async_call_later, async_track_point_in_utc_time, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from .coordinator import MODE_AUTO, MODE_MANUAL, ChihirosDataUpdateCoordinator
from .entity import chihiros_device_info, chihiros_unique_id
from .names import set_entity_name
from .runtime import LedChihirosClient
from .vendor.chihiros_led_control.devices.led import LedSchedule
from .vendor.chihiros_led_control.models import LedSpec

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = "chihiros_light_controls"
SAVE_DELAY = 5
# Nightly rewrite: today's sun times and acclimatization step, and a clock re-sync after power cuts.
SCHEDULE_DAILY_REWRITE = datetime.time(0, 10)
SCHEDULE_FIRST_RETRY = datetime.timedelta(minutes=1)
SCHEDULE_RETRY = datetime.timedelta(minutes=15)
# Settings that change the written schedule.
SCHEDULE_KEYS = frozenset(
    {
        "on_time",
        "off_time",
        "brightness",
        "ramp_minutes",
        "sun_cycle",
        "acclimatization",
        "acclim_start",
        "acclim_weeks",
    }
)


@dataclass
class LightSettings:
    """Persisted settings and runtime memory of one lamp."""

    schedule: bool = False
    on_time: str = "10:00"
    off_time: str = "20:00"
    brightness: int = 100
    ramp_minutes: int = 30
    sun_cycle: bool = False
    acclimatization: bool = False
    acclim_start: int = 50
    acclim_weeks: int = 4
    acclim_since: str | None = None
    feeding_minutes: int = 15
    feeding_until: str | None = None
    feeding_restore_mode: str | None = None
    feeding_restore_levels: dict[str, int] | None = None
    manual_levels: dict[str, int] | None = None

    @classmethod
    def from_dict(cls, data: object) -> LightSettings:
        """Load known fields, ignoring anything else."""
        if not isinstance(data, dict):
            return cls()
        names = {field.name for field in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in names})


@dataclass(frozen=True)
class DailySchedule:
    """The schedule written for one day."""

    on: datetime.time
    off: datetime.time
    brightness: int
    ramp_minutes: int


def _parse_time(value: str) -> datetime.time:
    return datetime.time.fromisoformat(value).replace(second=0, microsecond=0)


def acclimatization_factor(settings: LightSettings, today: datetime.date) -> float:
    """Scale from the start percentage up to full brightness over the configured weeks."""
    if not settings.acclimatization or not settings.acclim_since:
        return 1.0
    days = (today - datetime.date.fromisoformat(settings.acclim_since)).days
    share = min(1.0, max(0.0, days / max(1, settings.acclim_weeks * 7)))
    return (settings.acclim_start + (100 - settings.acclim_start) * share) / 100


def _sun_window(hass: HomeAssistant, today: datetime.date) -> tuple[datetime.time, datetime.time] | None:
    sunrise = get_astral_event_date(hass, SUN_EVENT_SUNRISE, today)
    sunset = get_astral_event_date(hass, SUN_EVENT_SUNSET, today)
    if sunrise is None or sunset is None:
        return None
    return (
        dt_util.as_local(sunrise).time().replace(second=0, microsecond=0),
        dt_util.as_local(sunset).time().replace(second=0, microsecond=0),
    )


def daily_schedule(hass: HomeAssistant, settings: LightSettings, today: datetime.date) -> DailySchedule:
    """Compute today's schedule; the sun cycle stays within the configured on and off times."""
    on, off = _parse_time(settings.on_time), _parse_time(settings.off_time)
    if settings.sun_cycle and (window := _sun_window(hass, today)) is not None:
        sun_on, sun_off = max(on, window[0]), min(off, window[1])
        if sun_on < sun_off:
            on, off = sun_on, sun_off
    brightness = max(1, round(settings.brightness * acclimatization_factor(settings, today)))
    minutes = (off.hour * 60 + off.minute) - (on.hour * 60 + on.minute)
    return DailySchedule(on, off, brightness, min(settings.ramp_minutes, max(0, minutes // 2)))


def supports_light_controls(device: object) -> bool:
    """Return whether a lamp stores scene schedules (the managed schedule's write path)."""
    spec = getattr(getattr(device, "model", None), "spec", None)
    return isinstance(spec, LedSpec) and spec.scene_min_firmware is not None and bool(getattr(device, "colors", None))


class LightControls:
    """Feeding light and managed schedule of one lamp."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: ChihirosDataUpdateCoordinator,
        device: LedChihirosClient,
        cancel_fades: Callable[[], None],
    ) -> None:
        """Create the controls; call ``async_load`` before use."""
        self.hass = hass
        self._cancel_fades = cancel_fades
        self.coordinator = coordinator
        self.device = device
        self.settings = LightSettings()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{coordinator.address.lower().replace(':', '_')}"
        )
        self._unsubs: list[CALLBACK_TYPE] = []
        self._feeding_timer: CALLBACK_TYPE | None = None
        self._retry_timer: CALLBACK_TYPE | None = None
        self._failed_writes = 0
        self.last_written: DailySchedule | None = None

    @property
    def spec(self) -> LedSpec:
        """Return the lamp's LED specification."""
        return cast(LedSpec, self.device.model.spec)

    async def async_load(self) -> None:
        """Load settings and resume a feeding light that was running."""
        self.settings = LightSettings.from_dict(await self._store.async_load())
        self._unsubs.append(
            async_track_time_change(
                self.hass,
                self._async_daily,
                hour=SCHEDULE_DAILY_REWRITE.hour,
                minute=SCHEDULE_DAILY_REWRITE.minute,
                second=0,
            )
        )
        if (until := self.feeding_until) is not None:
            self._feeding_timer = async_track_point_in_utc_time(self.hass, self._async_feeding_timeout, until)

    async def async_close(self) -> None:
        """Cancel timers and write pending settings."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_timer("_feeding_timer")
        self._cancel_timer("_retry_timer")
        await self._store.async_save(asdict(self.settings))

    def _cancel_timer(self, name: str) -> None:
        if (timer := getattr(self, name)) is not None:
            timer()
            setattr(self, name, None)

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: asdict(self.settings), SAVE_DELAY)
        self.coordinator.async_update_listeners()

    # Manual levels -----------------------------------------------------------------

    @callback
    def remember_manual_levels(self, levels: dict[str, int]) -> None:
        """Remember the last manual levels written by the light entities, for the feeding light."""
        if self.feeding_until is not None:
            return
        self.settings.manual_levels = {**(self.settings.manual_levels or {}), **levels}
        if self.settings.schedule:
            # Manual levels switch the lamp to manual mode: stop rewriting the schedule at night.
            self.settings.schedule = False
            self._cancel_timer("_retry_timer")
            self._save()
            return
        self._store.async_delay_save(lambda: asdict(self.settings), SAVE_DELAY)

    # Feeding light ---------------------------------------------------------------

    @property
    def feeding_until(self) -> datetime.datetime | None:
        """Return when a running feeding light ends."""
        return dt_util.parse_datetime(self.settings.feeding_until) if self.settings.feeding_until else None

    async def async_start_feeding(self) -> None:
        """Light the tank fully for the feeding duration, then restore the previous state."""
        if self.feeding_until is None:
            self.settings.feeding_restore_mode = self.coordinator.commanded_mode
            self.settings.feeding_restore_levels = dict(self.settings.manual_levels or {})
        full = {color: self.spec.max_level(channel) for color, channel in self.device.colors.items()}
        self._cancel_fades()
        try:
            async with self.coordinator.async_mode_command(MODE_MANUAL):
                await self.device.set_brightness(full)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to start the feeding light on {self.device.name}") from ex
        until = dt_util.utcnow() + datetime.timedelta(minutes=self.settings.feeding_minutes)
        self.settings.feeding_until = until.isoformat()
        self._cancel_timer("_feeding_timer")
        self._feeding_timer = async_track_point_in_utc_time(self.hass, self._async_feeding_timeout, until)
        self._save()

    async def _async_feeding_timeout(self, _now: datetime.datetime) -> None:
        self._feeding_timer = None
        try:
            await self.async_stop_feeding()
        except HomeAssistantError:
            _LOGGER.warning("%s: Could not end the feeding light, retrying", self.device.name, exc_info=True)
            self._feeding_timer = async_call_later(self.hass, SCHEDULE_FIRST_RETRY, self._async_feeding_timeout)

    async def async_stop_feeding(self) -> None:
        """Restore the state from before the feeding light."""
        self._cancel_timer("_feeding_timer")
        self._cancel_fades()
        try:
            if self.settings.feeding_restore_mode == MODE_AUTO:
                async with self.coordinator.async_mode_command(MODE_AUTO):
                    await self.device.enable_auto_mode(dt_util.now())
            else:
                levels = self.settings.feeding_restore_levels or dict.fromkeys(self.device.colors, 0)
                async with self.coordinator.async_mode_command(MODE_MANUAL):
                    await self.device.set_brightness(levels)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to end the feeding light on {self.device.name}") from ex
        self.settings.feeding_until = None
        self.settings.feeding_restore_mode = None
        self.settings.feeding_restore_levels = None
        self._save()

    @callback
    def discard_feeding(self) -> None:
        """Forget a running feeding light without restoring, when the mode is chosen explicitly."""
        self._cancel_timer("_feeding_timer")
        self.settings.feeding_until = None
        self.settings.feeding_restore_mode = None
        self.settings.feeding_restore_levels = None
        self._save()

    # Managed schedule ------------------------------------------------------------

    async def async_set(self, key: str, value: Any) -> None:
        """Change one setting and rewrite the schedule when it is managed by Home Assistant."""
        if key == "acclimatization" and value and not self.settings.acclimatization:
            self.settings.acclim_since = dt_util.now().date().isoformat()
        previous = getattr(self.settings, key)
        setattr(self.settings, key, value)
        if key == "schedule" and value or key in SCHEDULE_KEYS and self.settings.schedule:
            try:
                await self.async_write_schedule()
            except HomeAssistantError:
                setattr(self.settings, key, previous)
                raise
        self._save()

    async def async_write_schedule(self) -> None:
        """Write today's schedule and switch the lamp to auto mode."""
        self._cancel_fades()
        today = dt_util.now().date()
        if self.settings.acclimatization and acclimatization_factor(self.settings, today) >= 1:
            self.settings.acclimatization = False
            self._save()
        plan = daily_schedule(self.hass, self.settings, today)
        if plan.on >= plan.off:
            raise HomeAssistantError("The light must switch on before it switches off")
        levels = {
            color: self.spec.percent_to_level(channel, plan.brightness) for color, channel in self.device.colors.items()
        }
        setting = LedSchedule(
            sunrise=datetime.datetime.combine(today, plan.on),
            sunset=datetime.datetime.combine(today, plan.off),
            max_brightness=levels,
            ramp_up_in_minutes=plan.ramp_minutes,
        )
        try:
            async with self.coordinator.async_mode_command(MODE_AUTO):
                await self.device.replace_settings([setting])
        except ValueError as ex:
            raise HomeAssistantError(str(ex)) from ex
        except Exception as ex:
            raise HomeAssistantError(f"Failed to write the light schedule of {self.device.name}") from ex
        self.last_written = plan
        self.coordinator.async_update_listeners()

    async def _async_daily(self, _now: datetime.datetime) -> None:
        await self._async_background_write("daily rewrite")

    async def _async_retry(self, _now: datetime.datetime) -> None:
        self._retry_timer = None
        await self._async_background_write("retry")

    async def _async_background_write(self, reason: str) -> None:
        if not self.settings.schedule or self.feeding_until is not None:
            return
        self._cancel_timer("_retry_timer")
        try:
            await self.async_write_schedule()
        except HomeAssistantError as ex:
            delay = SCHEDULE_RETRY if self._failed_writes else SCHEDULE_FIRST_RETRY
            self._failed_writes += 1
            _LOGGER.warning(
                "%s: Could not write the light schedule (%s), retrying in %s: %s", self.device.name, reason, delay, ex
            )
            self._retry_timer = async_call_later(self.hass, delay, self._async_retry)
        else:
            self._failed_writes = 0


# Entities --------------------------------------------------------------------------


class LightControlEntity(PassiveBluetoothCoordinatorEntity[ChihirosDataUpdateCoordinator]):
    """Base for the light control entities: one setting of one lamp."""

    _attr_should_poll = False
    _key = ""
    _label = ""

    def __init__(self, controls: LightControls) -> None:
        """Initialize the entity."""
        super().__init__(controls.coordinator)
        self._controls = controls
        set_entity_name(self, self._label)
        self._attr_unique_id = chihiros_unique_id(controls.coordinator.address, f"light_{self._key}")
        self._attr_device_info = chihiros_device_info(controls.device, controls.coordinator.address)

    @property
    def available(self) -> bool:
        """Settings stay editable while the lamp is out of reach."""
        return True

    async def _async_set(self, value: Any) -> None:
        await self._controls.async_set(self._key, value)


class LightSettingSwitch(LightControlEntity, SwitchEntity):
    """On/off setting."""

    @property
    def is_on(self) -> bool:
        """Return the setting."""
        return bool(getattr(self._controls.settings, self._key))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the setting."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the setting."""
        await self._async_set(False)


class SunCycleSwitch(LightSettingSwitch):
    """Follow the real sunrise and sunset within the on and off times."""

    _key = "sun_cycle"
    _label = "Schedule follows sun"
    _attr_icon = "mdi:weather-sunset"
    _attr_entity_category = EntityCategory.CONFIG


class AcclimatizationSwitch(LightSettingSwitch):
    """Start dimmed and reach full brightness over the configured weeks."""

    _key = "acclimatization"
    _label = "Acclimatization"
    _attr_icon = "mdi:sprout"
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show when it started and today's brightness share."""
        settings = self._controls.settings
        return {
            "since": settings.acclim_since,
            "factor": round(acclimatization_factor(settings, dt_util.now().date()), 2),
        }


class FeedingLightSwitch(LightControlEntity, SwitchEntity):
    """Full light for the feeding duration, then back to the previous state."""

    _key = "feeding"
    _label = "Feeding light"
    _attr_icon = "mdi:fish"

    @property
    def is_on(self) -> bool:
        """Return whether the feeding light runs."""
        return self._controls.feeding_until is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show when it ends."""
        until = self._controls.feeding_until
        return {"until": until.isoformat() if until else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start, or restart the timer of, the feeding light."""
        await self._controls.async_start_feeding()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End the feeding light early."""
        if self._controls.feeding_until is not None:
            await self._controls.async_stop_feeding()


class LightSettingNumber(LightControlEntity, NumberEntity):
    """Numeric setting."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    @property
    def native_value(self) -> float:
        """Return the setting."""
        return float(getattr(self._controls.settings, self._key))

    async def async_set_native_value(self, value: float) -> None:
        """Change the setting."""
        await self._async_set(int(value))


def _number(key: str, label: str, minimum: int, maximum: int, unit: str | None, icon: str) -> type[LightSettingNumber]:
    attributes = {
        "_key": key,
        "_label": label,
        "_attr_native_min_value": minimum,
        "_attr_native_max_value": maximum,
        "_attr_native_unit_of_measurement": unit,
        "_attr_icon": icon,
    }
    return type(f"LightSettingNumber_{key}", (LightSettingNumber,), attributes)


LIGHT_NUMBERS = (
    _number("brightness", "Schedule brightness", 1, 100, PERCENTAGE, "mdi:brightness-6"),
    _number("ramp_minutes", "Schedule ramp", 0, 150, UnitOfTime.MINUTES, "mdi:transition"),
    _number("acclim_start", "Acclimatization start", 10, 100, PERCENTAGE, "mdi:brightness-4"),
    _number("acclim_weeks", "Acclimatization weeks", 1, 12, None, "mdi:calendar-range"),
    _number("feeding_minutes", "Feeding light duration", 1, 120, UnitOfTime.MINUTES, "mdi:timer-outline"),
)


class LightSettingTime(LightControlEntity, TimeEntity):
    """On or off time of the managed schedule; with the sun cycle, the earliest on and latest off."""

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def native_value(self) -> datetime.time:
        """Return the setting."""
        return _parse_time(getattr(self._controls.settings, self._key))

    async def async_set_value(self, value: datetime.time) -> None:
        """Change the setting."""
        await self._async_set(value.replace(second=0, microsecond=0).isoformat(timespec="minutes"))


class LightOnTime(LightSettingTime):
    """Daily on time."""

    _key = "on_time"
    _label = "Schedule on time"
    _attr_icon = "mdi:weather-sunset-up"


class LightOffTime(LightSettingTime):
    """Daily off time."""

    _key = "off_time"
    _label = "Schedule off time"
    _attr_icon = "mdi:weather-sunset-down"


def light_control_entities(data: object, platform: str) -> list[Any]:
    """Build one platform's light control entities for an LED entry."""
    controls = getattr(data, "light_controls", None)
    if controls is None:
        return []
    classes: tuple[type[LightControlEntity], ...] = {
        "switch": (SunCycleSwitch, AcclimatizationSwitch, FeedingLightSwitch),
        "number": LIGHT_NUMBERS,
        "time": (LightOnTime, LightOffTime),
    }[platform]
    return [entity_class(controls) for entity_class in classes]
