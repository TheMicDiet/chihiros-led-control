"""Runtime device resolution for the Home Assistant integration."""
# ruff: noqa: D102

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Protocol

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util import dt as dt_util

from .dosing import entry_pump_count
from .fake import FAKE_DEVICES_BY_ADDRESS, create_fake_device, fake_devices_enabled, is_fake_address
from .vendor.chihiros_led_control import create_device
from .vendor.chihiros_led_control.devices.led import LedSchedule
from .vendor.chihiros_led_control.exceptions import UnsupportedDeviceError
from .vendor.chihiros_led_control.models import DeviceKind, DeviceModel, LedControllerMode, LedFeature, LedSpec
from .vendor.chihiros_led_control.protocol.co2 import Co2Window
from .vendor.chihiros_led_control.protocol.dosing import DosingMode, DosingWorkPoint
from .vendor.chihiros_led_control.protocol.fan import FanSchedulePeriod
from .vendor.chihiros_led_control.protocol.heater import HeaterScene
from .vendor.chihiros_led_control.protocol.notifications import (
    DosingDailyNotification,
    DosingTotalsNotification,
    FanStatusNotification,
    FanTemperatureNotification,
    HeaterPowerNotification,
    HeaterStatusNotification,
    HeaterTemperatureNotification,
    ParsedNotification,
    RuntimeNotification,
    ScheduleSnapshotNotification,
)
from .vendor.chihiros_led_control.protocol.stirrer import STIRRER_SPEED_DEFAULT
from .vendor.chihiros_led_control.transport import BleTransport
from .vendor.chihiros_led_control.weekday_encoding import WeekdaySelect

NotificationCallback = Callable[[ParsedNotification], None]


def is_device_kind(device: object, kind: DeviceKind) -> bool:
    """Return whether a runtime device belongs to a family."""
    candidate = getattr(device, "device_kind", None)
    return candidate is kind or candidate == kind or candidate == kind.value


def has_led_feature(device: object, feature: LedFeature) -> bool:
    """Return whether an LED profile advertises an optional feature."""
    model = getattr(device, "model", None)
    spec = getattr(model, "spec", None)
    return isinstance(spec, LedSpec) and feature in spec.features


class BaseChihirosClient(Protocol):
    """Common identity, notification, status, and lifecycle operations."""

    model: DeviceModel

    @property
    def device_kind(self) -> DeviceKind:
        """Return the device-family discriminator."""

    @property
    def address(self) -> str:
        """Return the device address."""

    @property
    def name(self) -> str:
        """Return the advertised/display name."""

    @property
    def model_name(self) -> str:
        """Return the model name."""

    def add_notification_callback(self, callback: NotificationCallback) -> Callable[[], None]:
        """Register a parsed notification callback."""

    def add_mode_uncertainty_callback(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Subscribe to failed commands that may have changed LED or heater mode."""

    async def query_status(self) -> None:
        """Request the latest status snapshot."""

    async def disconnect(self) -> None:
        """Disconnect the client."""


class LedChihirosClient(BaseChihirosClient, Protocol):
    """Home Assistant-facing LED client surface."""

    last_runtime_notification: RuntimeNotification | None
    last_fan_status_notification: FanStatusNotification | None
    last_schedule_snapshot_notification: ScheduleSnapshotNotification | None

    @property
    def colors(self) -> Mapping[str, int]:
        """Return supported color channels."""

    @property
    def schedule_revision(self) -> int:
        """Identify potentially submitted schedule changes, not just successful writes."""

    @property
    def controller_mode(self) -> LedControllerMode:
        """Return the selected scene or custom-curve controller."""

    @property
    def supports_weekdays(self) -> bool:
        """Return whether the app exposes a weekday selector."""

    @property
    def fan_auto(self) -> bool:
        """Return whether the fan is in automatic mode."""

    @property
    def fan_start_temp(self) -> int:
        """Return the fan start temperature."""

    @property
    def fan_stop_temp(self) -> int:
        """Return the fan stop temperature."""

    async def set_brightness(self, brightness: int | Sequence[int] | Mapping[str | int, int]) -> None: ...

    async def turn_on(self) -> None: ...

    async def turn_off(self) -> None: ...

    async def enable_auto_mode(
        self, timestamp: datetime | None = None, *, controller_mode: LedControllerMode | None = None
    ) -> None: ...

    async def set_manual_mode(self) -> None: ...

    async def set_auto_point(self, channel: int, minutes: int, level: int) -> None: ...

    async def set_auto_curve(self, points: Sequence[tuple[int, int, int]]) -> None: ...

    async def set_fan_speed(self, speed_percent: int) -> None: ...

    async def set_fan_auto(self) -> None: ...

    async def set_fan_start_stop_temp(self, start_temp: int, stop_temp: int) -> None: ...

    async def set_temp_protect(self, enabled: bool) -> None: ...

    async def set_bluetooth_led(self, enabled: bool) -> None: ...

    async def add_setting(
        self,
        sunrise: datetime,
        sunset: datetime,
        max_brightness: int | Sequence[int] | Mapping[str | int, int] = 100,
        ramp_up_in_minutes: int = 0,
        weekdays: list[WeekdaySelect] | None = None,
    ) -> None: ...

    async def replace_settings(self, settings: Sequence[LedSchedule]) -> None: ...

    async def remove_setting(
        self,
        sunrise: datetime,
        sunset: datetime,
        ramp_up_in_minutes: int = 0,
        weekdays: list[WeekdaySelect] | None = None,
    ) -> None: ...

    async def reset_settings(self, *, controller_mode: LedControllerMode | None = None) -> None: ...


class DosingChihirosClient(BaseChihirosClient, Protocol):
    """Home Assistant-facing dosing pump client surface."""

    last_dosing_totals_notification: DosingTotalsNotification | None
    last_dosing_daily_notification: DosingDailyNotification | None

    async def dose_ml(self, pump_idx: int, volume_ml: float, *, extra: bool = True) -> bytes: ...

    async def reset_channel(self, channel: int) -> bytes: ...

    async def reset_total_dosed(self, channel: int) -> None: ...

    async def set_channel_color(self, channel: int, color: int) -> None: ...

    async def calibrate_channel(
        self,
        channel: int,
        *,
        seconds: int | None = None,
        volume_ml: float | None = None,
    ) -> bytes: ...

    async def set_channel_active(self, channel: int, *, active: bool = True, compensate: bool = False) -> None: ...

    async def apply_dosing_settings(
        self,
        channel: int,
        dose_per_day_ml: float | None,
        frequency: int = 127,
        *,
        is_first_setting: bool | None = None,
    ) -> None: ...

    async def set_schedule(self, channel: int, mode: object, points: Sequence[object]) -> None: ...

    async def set_dose_delay(self, enabled: bool) -> None: ...

    async def program_channel(self, channel: int, **kwargs: Any) -> bool | None: ...


class StirrerChihirosClient(BaseChihirosClient, Protocol):
    """Home Assistant-facing magnetic stirrer client surface."""

    def get_next_msg_id(self) -> tuple[int, int]: ...

    async def stir(self, channel: int, on: bool, *, seconds: int | None = None) -> None: ...

    async def set_pre_second(
        self,
        channel: int,
        seconds: int,
        speed: int = STIRRER_SPEED_DEFAULT,
        *,
        restart: bool = False,
    ) -> None: ...

    async def program_channel(
        self,
        channel: int,
        *,
        active: bool,
        compensate: bool = False,
        dose_per_day_ml: float | None = None,
        frequency: int = 127,
        is_first_setting: bool = True,
        mode: DosingMode | None = None,
        points: Sequence[DosingWorkPoint] = (),
    ) -> None: ...

    async def set_stir_schedule(
        self,
        channel: int,
        points: Sequence[object],
        *,
        frequency: int = 127,
        active: bool = True,
        is_first_setting: bool = True,
    ) -> None: ...

    async def send_frame(self, frame: bytes | bytearray) -> None: ...

    async def set_dose_delay(self, enabled: bool) -> None: ...


class Co2ChihirosClient(BaseChihirosClient, Protocol):
    """Home Assistant-facing CO2 controller surface."""

    @property
    def supports_temporary_override(self) -> bool: ...

    @property
    def supports_linked_co2(self) -> bool: ...

    def add_schedule_interruption_callback(self, callback: Callable[[bool], None]) -> Callable[[], None]: ...

    async def replace_schedule(self, windows: Sequence[Co2Window], *, disabled: Sequence[Co2Window] = ()) -> None: ...

    async def sync_clock(self) -> None: ...

    async def set_temporary_override(self, duration_minutes: int, *, on: bool, duration_seconds: int = 0) -> None: ...

    async def cancel_temporary_override(self) -> None: ...

    async def set_linked_manual(self, *, on: bool) -> None: ...

    async def set_linked_scene(
        self,
        start: time,
        end: time,
        weekdays: int = 0x7F,
        *,
        cancel: bool = False,
        offset_minutes: int = 0,
    ) -> None: ...


class FanChihirosClient(BaseChihirosClient, Protocol):
    """Home Assistant-facing standalone cooling fan client surface."""

    last_temperature_notification: FanTemperatureNotification | None

    async def set_speed(self, speed: int, normal_mode_temp: int | None = None) -> None: ...

    async def set_temperature_range(self, low_temp_c: int, high_temp_c: int) -> None: ...

    async def set_alert_temperature(self, alert_temp_c: int) -> None: ...

    async def calibrate_temperature(self, measured_temp_c: float) -> None: ...

    async def set_eco_mode(self, enabled: bool) -> None: ...

    async def set_schedule(self, periods: Sequence[FanSchedulePeriod]) -> None: ...

    async def clear_schedule(self) -> None: ...


class HeaterChihirosClient(BaseChihirosClient, Protocol):
    """Home Assistant-facing heater client surface."""

    last_heater_temperature_notification: HeaterTemperatureNotification | None
    last_heater_status_notification: HeaterStatusNotification | None
    last_heater_power_notification: HeaterPowerNotification | None

    @property
    def setting_temperature_celsius(self) -> float: ...

    @property
    def power_watts(self) -> int: ...

    @property
    def protector_temperature_celsius(self) -> float: ...

    @property
    def measured_power_watts(self) -> int | None: ...

    @property
    def heating_time_seconds(self) -> int | None: ...

    @property
    def backlight(self) -> bool | None: ...

    async def set_temperature(self, temperature_c: float) -> None: ...

    async def set_power(self, power_watts: int) -> None: ...

    async def set_manual_state(self, temperature_c: float, power_watts: int) -> None: ...

    async def set_manual_mode(self) -> None: ...

    async def set_auto_mode(self) -> None: ...

    async def replace_scenes(self, scenes: Sequence[HeaterScene]) -> None: ...

    async def set_state(self, temperature_c: float, power_watts: int) -> None: ...

    def restore_setting_temperature(self, temperature_c: float) -> None: ...

    def restore_power(self, power_watts: int) -> None: ...

    async def set_automatic_power(self, enabled: bool) -> None: ...

    async def set_temperature_unit(self, *, celsius: bool) -> None: ...

    async def set_backlight(self, enabled: bool) -> None: ...

    async def set_protector_temperature(self, temperature_c: float) -> None: ...

    async def calibrate(self, measured_temperature_c: float) -> None: ...

    async def reset_work_time(self) -> None: ...


ChihirosClient = (
    LedChihirosClient
    | DosingChihirosClient
    | StirrerChihirosClient
    | HeaterChihirosClient
    | Co2ChihirosClient
    | FanChihirosClient
)


@dataclass(frozen=True)
class ChihirosRuntime:
    """Resolved runtime device data for a config entry."""

    client: ChihirosClient
    address: str
    always_available: bool = False


def _resolve_fake_runtime(address: str, entry: ConfigEntry) -> ChihirosRuntime:
    info = FAKE_DEVICES_BY_ADDRESS[address]
    client = create_fake_device(address, entry_pump_count(entry, info))
    return ChihirosRuntime(client=client, address=address, always_available=True)


async def resolve_chihiros_runtime(hass: HomeAssistant, entry: ConfigEntry) -> ChihirosRuntime:
    """Resolve a config entry to a real BLE client or development fake."""
    if entry.unique_id is None:
        raise ConfigEntryNotReady(f"Entry doesn't have any unique_id {entry.title}")
    address: str = entry.unique_id
    if fake_devices_enabled() and is_fake_address(address):
        return _resolve_fake_runtime(address, entry)
    return await _resolve_ble_runtime(hass, entry, address)


def _ble_transport(ble_device: Any) -> BleTransport | None:
    """Honor non-realtime simulated Bluetooth proxies without altering real hardware timing."""
    details = getattr(ble_device, "details", None)
    if isinstance(details, Mapping) and details.get("realtime") is False:
        return BleTransport(ble_device, realtime=False)
    return None


async def _resolve_ble_runtime(hass: HomeAssistant, entry: ConfigEntry, address: str) -> ChihirosRuntime:
    """Resolve a config entry to a real BLE client."""
    ble_device = bluetooth.async_ble_device_from_address(hass, address.upper(), True)
    if not ble_device:
        raise ConfigEntryNotReady(f"Could not find Chihiros BLE device with address {address}")
    if not ble_device.name:
        raise ConfigEntryNotReady(f"Found Chihiros BLE device with address {address} but can not find its name")
    try:
        client = create_device(
            ble_device,
            device_type=entry.data.get("device_type"),
            transport=_ble_transport(ble_device),
            clock=dt_util.now,
        )
    except UnsupportedDeviceError as ex:
        raise ConfigEntryNotReady(str(ex)) from ex
    return ChihirosRuntime(client=client, address=ble_device.address)
