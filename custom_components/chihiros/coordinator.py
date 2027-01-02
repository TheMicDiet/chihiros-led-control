"""Coordinator for passive Chihiros Bluetooth notifications."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.passive_update_coordinator import PassiveBluetoothDataUpdateCoordinator
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

from .const import DOMAIN
from .lib.chihiros_led_control.models import DeviceKind
from .lib.chihiros_led_control.protocol.heater import heater_alarm_names
from .lib.chihiros_led_control.protocol.notifications import (
    DosingDailyNotification,
    DosingModesNotification,
    DosingTotalsNotification,
    FanStatusNotification,
    FanTemperatureNotification,
    HeaterPowerNotification,
    HeaterStatusNotification,
    HeaterTemperatureNotification,
    ParsedNotification,
    RuntimeNotification,
    SchedulePoint,
    ScheduleSnapshotNotification,
)
from .runtime import BaseChihirosClient
from .storage import DeferredProgramStore

_LOGGER: logging.Logger = logging.getLogger(__name__)
ATTR_FIRMWARE_VERSION = "firmware_version"
ATTR_RUNTIME_MINUTES = "runtime_minutes"
ATTR_LAST_NOTIFICATION = "last_notification"
ATTR_SCHEDULE_POINTS = "schedule_points"
ATTR_FAN_RPM = "fan_rpm"
ATTR_FAN_TEMPERATURE_CELSIUS = "fan_temperature_celsius"
ATTR_FAN_AMBIENT_TEMPERATURE_CELSIUS = "fan_ambient_temperature_celsius"
ATTR_FAN_HUMIDITY_PERCENT = "fan_humidity_percent"
ATTR_DOSING_LIFETIME_UL = "dosing_lifetime_ul"
ATTR_DOSING_DAILY_UL = "dosing_daily_ul"
ATTR_DOSING_SCHEDULE_MODE = "schedule_mode"
ATTR_HEATER_MEASURED_POWER_WATTS = "heater_measured_power_watts"
ATTR_HEATER_POWER_WATTS = "heater_power_watts"
ATTR_HEATER_HEATING_TIME_SECONDS = "heater_heating_time_seconds"
ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS = "heater_current_temperature_celsius"
ATTR_HEATER_WORK_TIME_HOURS = "heater_work_time_hours"
ATTR_HEATER_ALARMS = "heater_alarms"
ATTR_HEATER_ALARM_BITS = "heater_alarm_bits"

DOSING_STATUS_INTERVAL = timedelta(minutes=5)
HEATER_STATUS_INTERVAL = timedelta(minutes=15)
MODE_SAVE_DELAY = 1.0

MODE_MANUAL = "manual"
MODE_AUTO = "auto"
MODES = (MODE_MANUAL, MODE_AUTO)
_LAST_NOTIFICATION_ONLY = object()


def commanded_mode_store(hass: HomeAssistant, entry_id: str) -> Store[str | None]:
    """Store mode commands separately from legacy entity state and driver defaults."""
    return Store(hass, 1, f"{DOMAIN}.commanded_mode.{entry_id}", atomic_writes=True)


class ChihirosDataUpdateCoordinator(PassiveBluetoothDataUpdateCoordinator):
    """Coordinator that tracks passive Bluetooth availability events."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: BaseChihirosClient,
        address: str,
        always_available: bool = False,
    ) -> None:
        """Initialize."""
        self.api: BaseChihirosClient = client
        self.data: dict[str, Any] = {}
        self.dosing_counter_observer: Callable[[Sequence[int] | None], None] | None = None
        self.active_notification: object | None = None
        self._last_notification: ParsedNotification | None = None
        self._last_notification_raw: bytes | None = None
        self._last_by_type: dict[type, tuple[ParsedNotification, bytes, dict[str, Any]]] = {}
        self.commanded_mode: str | None = None
        self.mode_revision = 0
        self._mode_state: DeferredProgramStore[str | None] | None = None
        self._command_lock = asyncio.Lock()
        self._remove_mode_callback: Callable[[], None] | None = None
        self._closed = False
        self.always_available = always_available
        self._remove_notification_callback = client.add_notification_callback(self._queue_notification)
        self._remove_bluetooth_callback: CALLBACK_TYPE | None = None
        self._remove_status_refresh: CALLBACK_TYPE | None = None
        super().__init__(
            hass,
            _LOGGER,
            address,
            bluetooth.BluetoothScanningMode.ACTIVE,
        )

    async def async_load_commanded_mode(self, entry_id: str) -> None:
        """Load only a mode recorded from a successful command, without replaying it."""
        if self.api.device_kind not in (DeviceKind.LED, DeviceKind.HEATER):
            return
        store = commanded_mode_store(self.hass, entry_id)
        self._mode_state = DeferredProgramStore(self.hass, store, self._mode_to_save, MODE_SAVE_DELAY)
        self._remove_mode_callback = self.api.add_mode_uncertainty_callback(self._async_invalidate_commanded_mode)
        try:
            saved = await store.async_load()
        except HomeAssistantError:
            _LOGGER.warning("%s: Could not restore the last commanded mode", self.address, exc_info=True)
            return
        if saved in MODES:
            self.commanded_mode = saved

    @callback
    def _invalidate_notification_cache(self) -> None:
        """Clear passive notification dedup caches after a local device command."""
        self._last_notification = None
        self._last_notification_raw = None
        self._last_by_type.clear()

    @asynccontextmanager
    async def async_device_command(self) -> AsyncIterator[None]:
        """Keep device writes and their local records ordered through unload."""
        async with self._command_lock:
            if self._closed:
                raise HomeAssistantError("Chihiros device is unloading")
            try:
                yield
            finally:
                self._invalidate_notification_cache()

    @asynccontextmanager
    async def async_mode_command(self, mode: str) -> AsyncIterator[None]:
        """Record a successful command in write order and let the driver flag uncertainty."""
        if mode not in MODES:
            raise ValueError(f"Unknown Chihiros mode: {mode}")
        async with self.async_device_command():
            yield
            self.async_record_mode(mode)

    @callback
    def _async_invalidate_commanded_mode(self) -> None:
        """Forget the assumed mode if a failed command may have changed it."""
        self.async_record_mode(None)

    @callback
    def async_record_mode(self, mode: str | None, *, notify: bool = True) -> None:
        """Record a completed mode change or uncertainty under the command lock."""
        # Even another command for the same mode supersedes an interrupted replay.
        self.mode_revision += 1
        if self.commanded_mode == mode:
            return
        self.commanded_mode = mode
        if self._mode_state is not None:
            self._mode_state.async_mark_dirty()
        if notify:
            self.async_update_listeners()

    def _mode_to_save(self) -> str:
        return self.commanded_mode or "unknown"

    async def async_request_status(self) -> None:
        """Request the latest runtime/status notification from the device."""
        await self.api.query_status()

    @callback
    def async_start_bluetooth(self) -> None:
        """Start tracking passive Bluetooth availability events."""
        if self._remove_bluetooth_callback is not None:
            return
        self._remove_bluetooth_callback = self.async_start()

    @callback
    def async_start_status_refresh(self, interval: timedelta = DOSING_STATUS_INTERVAL) -> None:
        """Ask the device for its status periodically, so readings change without user action.

        Pumps refresh their counters after doses made outside Home Assistant; heaters
        their water temperature and power, which they only report when asked.
        """
        if self._remove_status_refresh is None:
            self._remove_status_refresh = async_track_time_interval(self.hass, self._async_refresh_status, interval)

    async def _async_refresh_status(self, _now: datetime) -> None:
        """Request device status without disrupting other Home Assistant updates."""
        if self._closed:
            return
        try:
            await self.async_request_status()
        except Exception:
            _LOGGER.debug("%s: Failed to refresh device status", self.address, exc_info=True)

    async def async_close(self) -> None:
        """Remove callbacks and flush the last mode before the entry can reload."""
        self._closed = True
        if self._remove_status_refresh is not None:
            self._remove_status_refresh()
            self._remove_status_refresh = None
        if self._remove_bluetooth_callback is not None:
            self._remove_bluetooth_callback()
            self._remove_bluetooth_callback = None
        self._remove_notification_callback()
        async with self._command_lock:
            if self._remove_mode_callback is not None:
                self._remove_mode_callback()
            if self._mode_state is not None:
                await self._async_close_mode(self._mode_state)

    async def _async_close_mode(self, state: DeferredProgramStore[str | None]) -> None:
        try:
            await state.async_close()
        except WriteError:
            _LOGGER.exception("%s: Could not save the last commanded mode", self.address)

    def _queue_notification(self, notification: ParsedNotification) -> None:
        """Queue notification handling on the Home Assistant event loop."""
        if self._closed:
            return
        self.hass.loop.call_soon_threadsafe(self._async_handle_notification, notification)

    @callback
    def _async_handle_notification(self, notification: ParsedNotification) -> None:
        """Store parsed notification data and update entities."""
        if self._closed:
            return
        if notification == self._last_notification and notification.raw == self._last_notification_raw:
            if isinstance(notification, DosingTotalsNotification) and self.dosing_counter_observer is not None:
                self.dosing_counter_observer(notification.total_dosed_ul)
            return
        notif_type = type(notification)
        apply_notification = _NOTIFICATION_APPLIERS.get(notif_type)
        if apply_notification is None:
            return
        self._last_notification = notification
        self._last_notification_raw = notification.raw
        previous = self._last_by_type.get(notif_type)
        if previous is not None and previous[0] == notification and previous[1] == notification.raw:
            if isinstance(notification, DosingTotalsNotification) and self.dosing_counter_observer is not None:
                self.dosing_counter_observer(notification.total_dosed_ul)
            self.data[ATTR_LAST_NOTIFICATION] = previous[2]
            if self.api.device_kind is DeviceKind.DOSING_PUMP:
                return
            self.active_notification = _LAST_NOTIFICATION_ONLY
        else:
            apply_notification(self, notification)
            self._last_by_type[notif_type] = (notification, notification.raw, self.data[ATTR_LAST_NOTIFICATION])
            self.active_notification = notification
        try:
            self.async_update_listeners()
        finally:
            self.active_notification = None

    @callback
    def _async_handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Handle a Bluetooth event."""
        if not self.always_available:
            self.api.set_ble_device_and_advertisement_data(service_info.device, service_info.advertisement)
            if not self.available:
                _LOGGER.debug("%s: Chihiros device available: %s", self.address, change)
                super()._async_handle_bluetooth_event(service_info, change)

    @callback
    def _async_handle_unavailable(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        """Handle the device going unavailable."""
        _LOGGER.debug("%s: Chihiros device unavailable", self.address)
        super()._async_handle_unavailable(service_info)


def _schedule_point_to_dict(point: SchedulePoint) -> dict[str, Any]:
    """Return a Home Assistant-friendly schedule point."""
    return {
        "time": f"{point.hour:02d}:{point.minute:02d}",
        "levels": dict(point.levels),
    }


def _notification_to_debug_dict(notification: ParsedNotification, parsed_type: str) -> dict[str, Any]:
    """Return a Home Assistant-friendly raw notification diagnostic payload."""
    raw = notification.raw
    mode = raw[5] if len(raw) > 5 else None
    return {
        "firmware_version": getattr(notification, "firmware_version", None),
        "frame": raw.hex(" "),
        "payload": raw[6:].hex(" "),
        "mode": f"0x{mode:02x}" if mode is not None else None,
        "parsed_type": parsed_type,
    }


def _apply_runtime_notification(coordinator: ChihirosDataUpdateCoordinator, notification: RuntimeNotification) -> None:
    """Store runtime/status notification data."""
    coordinator.data[ATTR_FIRMWARE_VERSION] = notification.firmware_version
    coordinator.data[ATTR_RUNTIME_MINUTES] = notification.runtime_minutes
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "runtime")


def _apply_fan_status_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: FanStatusNotification
) -> None:
    """Store fan status notification data."""
    coordinator.data[ATTR_FIRMWARE_VERSION] = notification.firmware_version
    coordinator.data[ATTR_FAN_RPM] = notification.fan_rpm
    coordinator.data[ATTR_FAN_TEMPERATURE_CELSIUS] = notification.temperature_celsius
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "fan_status")


def _apply_fan_temperature_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: FanTemperatureNotification
) -> None:
    """Store standalone fan live telemetry notification data."""
    coordinator.data[ATTR_FAN_TEMPERATURE_CELSIUS] = notification.water_temperature_celsius
    coordinator.data[ATTR_FAN_AMBIENT_TEMPERATURE_CELSIUS] = notification.ambient_temperature_celsius
    coordinator.data[ATTR_FAN_HUMIDITY_PERCENT] = notification.humidity_percent
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "fan_temperature")


def _apply_schedule_snapshot_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: ScheduleSnapshotNotification
) -> None:
    """Store schedule snapshot notification data."""
    coordinator.data[ATTR_FIRMWARE_VERSION] = notification.firmware_version
    coordinator.data[ATTR_SCHEDULE_POINTS] = tuple(_schedule_point_to_dict(point) for point in notification.points)
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "schedule_snapshot")


def _apply_dosing_totals_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: DosingTotalsNotification
) -> None:
    """Store dosing totals notification data."""
    coordinator.data[ATTR_DOSING_LIFETIME_UL] = notification.total_dosed_ul
    if coordinator.dosing_counter_observer is not None:
        coordinator.dosing_counter_observer(notification.total_dosed_ul)
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "dosing_totals")


def _apply_dosing_modes_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: DosingModesNotification
) -> None:
    """Store channel schedule modes reported by legacy pumps."""
    coordinator.data[ATTR_DOSING_SCHEDULE_MODE] = notification.modes
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "dosing_modes")


def _apply_dosing_daily_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: DosingDailyNotification
) -> None:
    """Store dosing daily notification data."""
    coordinator.data[ATTR_DOSING_DAILY_UL] = notification.dose_use_in_day_ul
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "dosing_daily")


def _apply_heater_temperature_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: HeaterTemperatureNotification
) -> None:
    """Store heater temperature notification data."""
    coordinator.data[ATTR_HEATER_MEASURED_POWER_WATTS] = notification.measured_power_watts
    coordinator.data[ATTR_HEATER_CURRENT_TEMPERATURE_CELSIUS] = notification.current_temperature_celsius
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "heater_temperature")


def _apply_heater_power_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: HeaterPowerNotification
) -> None:
    """Store the configured power and lifetime heating counter."""
    coordinator.data[ATTR_HEATER_POWER_WATTS] = notification.power_watts
    coordinator.data[ATTR_HEATER_HEATING_TIME_SECONDS] = notification.heating_time_seconds
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "heater_power")


def _apply_heater_status_notification(
    coordinator: ChihirosDataUpdateCoordinator, notification: HeaterStatusNotification
) -> None:
    """Store heater runtime/alarm notification data."""
    coordinator.data[ATTR_HEATER_WORK_TIME_HOURS] = notification.work_time_hours
    coordinator.data[ATTR_HEATER_ALARMS] = heater_alarm_names(notification.alarms)
    coordinator.data[ATTR_HEATER_ALARM_BITS] = notification.alarms
    coordinator.data[ATTR_LAST_NOTIFICATION] = _notification_to_debug_dict(notification, "heater_status")


_NOTIFICATION_APPLIERS: dict[type, Callable[[ChihirosDataUpdateCoordinator, Any], None]] = {
    RuntimeNotification: _apply_runtime_notification,
    FanStatusNotification: _apply_fan_status_notification,
    FanTemperatureNotification: _apply_fan_temperature_notification,
    ScheduleSnapshotNotification: _apply_schedule_snapshot_notification,
    DosingTotalsNotification: _apply_dosing_totals_notification,
    DosingDailyNotification: _apply_dosing_daily_notification,
    DosingModesNotification: _apply_dosing_modes_notification,
    HeaterTemperatureNotification: _apply_heater_temperature_notification,
    HeaterPowerNotification: _apply_heater_power_notification,
    HeaterStatusNotification: _apply_heater_status_notification,
}
