"""LED family driver."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from ..models import (
    DeviceModel,
    LedControllerMode,
    LedFeature,
    LedSpec,
    replay_auto_on_reconnect,
    supports_weekdays,
)
from ..power import LedPowerProfile, PowerEstimate
from ..power_profiles import POWER_PROFILES, get_power_profile
from ..protocol import led as commands
from ..protocol.frame import create_command_encoding
from ..protocol.notifications import (
    FanStatusNotification,
    ParsedNotification,
    RuntimeNotification,
    ScheduleSnapshotNotification,
)
from ..registry import detect_model
from ..schedule_validation import normalize_schedule_weekdays
from ..transport import ChihirosTransport, WriteBoundary, finish_shielded_cleanup
from ..weekday_encoding import WeekdaySelect, encode_selected_weekdays
from .base import STATUS_NOTIFICATION_WAIT, BaseChihirosDevice, DeviceClock

_COMPLETE_BLEND_REQUIRED = "Unknown LED blend; provide all channel levels"


@dataclass(frozen=True)
class LedSchedule:
    """One scene period; brightness uses the model's raw channel units."""

    sunrise: datetime
    sunset: datetime
    max_brightness: int | Sequence[int] | Mapping[str | int, int] = 100
    ramp_up_in_minutes: int = 0
    weekdays: Sequence[WeekdaySelect] | None = None


class ChihirosDevice(BaseChihirosDevice):
    """Concrete BLE client for LED devices."""

    def __init__(
        self,
        ble_device: BLEDevice,
        model: DeviceModel | None = None,
        advertisement_data: AdvertisementData | None = None,
        *,
        transport: ChihirosTransport | None = None,
        clock: DeviceClock | None = None,
    ) -> None:
        """Create an LED device, detecting the model from its BLE name unless supplied."""
        name = ble_device.name
        detected = detect_model(name)
        profile = get_power_profile(name)
        if model is None:
            model = detected
        if not isinstance(model.spec, LedSpec):
            raise ValueError(f"{model.name} is not an LED model")
        if (profile is not None and model != detected) or (
            profile is None and any(code in POWER_PROFILES for code in model.advertised_codes)
        ):
            raise ValueError(f"Device name does not match a calibrated profile for {model.name}: {name}")
        super().__init__(ble_device, model, advertisement_data, transport=transport, clock=clock)
        self._fan_auto = False
        self._fan_start_temp: int | None = None
        self._fan_stop_temp: int | None = None
        self._temp_protect = False
        self._bluetooth_led = False
        self.last_runtime_notification: RuntimeNotification | None = None
        self.last_fan_status_notification: FanStatusNotification | None = None
        self.last_schedule_snapshot_notification: ScheduleSnapshotNotification | None = None
        self._controller_mode = LedControllerMode.SCENE
        self._schedule_revision = 0
        self._auto_mode = False
        self._owned_schedule: tuple[bytes, ...] | None = None
        self._schedule_lock = asyncio.Lock()
        self._power_profile = profile
        self._channel_levels: dict[int, int] = {}

    @property
    def power_profile(self) -> LedPowerProfile | None:
        """Return the dynamic power profile for this device, if it enforces one."""
        return self._power_profile

    @property
    def channel_levels(self) -> dict[str, int]:
        """Return the optimistically tracked raw channel levels keyed by channel name."""
        return {
            name: self._channel_levels[ch]
            for name, ch in self.model.color_channels.items()
            if ch in self._channel_levels
        }

    @property
    def fan_present(self) -> bool | None:
        """Return the last reported fan connection state, independently of RPM."""
        status = self.last_fan_status_notification
        return status.fan_present if status is not None else None

    @property
    def power_estimate(self) -> PowerEstimate | None:
        """Return the estimated power usage for the tracked channel levels."""
        if self._power_profile is None or not self._channel_levels:
            return None
        return self._power_profile.estimate_power(self._channel_levels, fan_present=self.fan_present)

    @property
    def available_levels(self) -> dict[int, int] | None:
        """Return the dynamic per-channel ceiling given the current channel levels."""
        if self._power_profile is None or not self._channel_levels:
            return None
        return self._power_profile.available_levels(self._channel_levels)

    def _validate_power_limit(self, levels: Mapping[int, int]) -> None:
        """Reject channel combinations outside the model's power envelope."""
        if self._power_profile is not None:
            self._power_profile.validate_levels(levels)

    @property
    def schedule_revision(self) -> int:
        """Change whenever a write may have invalidated the previous program, even on failure."""
        return self._schedule_revision

    @property
    def controller_mode(self) -> LedControllerMode:
        """Return the selected automatic controller independently of power mode."""
        return self._controller_mode

    @property
    def firmware_version(self) -> int | None:
        """Return the last firmware version reported by the controller."""
        for notification in (
            self.last_runtime_notification,
            self.last_fan_status_notification,
            self.last_schedule_snapshot_notification,
        ):
            if notification is not None:
                return notification.firmware_version
        return None

    @property
    def supports_weekdays(self) -> bool:
        """Return whether the app exposes a weekday selector for this device."""
        return self.model.supports_weekdays and supports_weekdays(self.name)

    def _validate_scene_support(self) -> None:
        """Reject scenes when capability or known firmware rules them out."""
        spec = self.model.spec
        if not isinstance(spec, LedSpec) or spec.scene_min_firmware is None:
            raise ValueError(f"Model does not support scenes: {self.model.name}")
        firmware = self.firmware_version
        if firmware is not None and firmware < spec.scene_min_firmware:
            raise ValueError(f"Scenes require firmware {spec.scene_min_firmware} or newer")

    def _scene_weekdays(self, weekdays: Sequence[WeekdaySelect] | None) -> int:
        """Encode weekdays without advertising an unsupported selector."""
        encoded = encode_selected_weekdays(list(normalize_schedule_weekdays(weekdays)))
        if not self.supports_weekdays and encoded != 127:
            raise ValueError(f"Model does not support weekday selection: {self.model.name}")
        return encoded

    def _schedule_setup(self, controller_mode: LedControllerMode | None = None) -> list[bytes]:
        """Build the reset/mode pair for the explicitly selected controller."""
        mode = self._controller_mode if controller_mode is None else controller_mode
        switch = (
            commands.create_switch_to_scene_mode_command
            if mode is LedControllerMode.SCENE
            else commands.create_switch_to_auto_mode_command
        )
        return [bytes(self._schedule_reset(mode)), bytes(switch(self.get_next_msg_id()))]

    def _schedule_reset(self, mode: LedControllerMode) -> bytearray:
        """Encode the reset for the requested controller."""
        reset = (
            commands.create_reset_scene_settings_command
            if mode is LedControllerMode.SCENE
            else commands.create_reset_auto_settings_command
        )
        return reset(self.get_next_msg_id())

    def _start_schedule_edit(self, controller_mode: LedControllerMode) -> None:
        """Revoke replay authority when a schedule-changing write may have reached GATT."""
        self._channel_levels.clear()
        self._schedule_revision += 1
        self._owned_schedule = None
        self._controller_mode = controller_mode

    async def _send_schedule_edit(self, frame: bytearray, controller_mode: LedControllerMode) -> None:
        """Submit an incremental edit while the schedule lock is held."""
        boundary = self._schedule_boundary(0, lambda: self._start_schedule_edit(controller_mode))
        await self._send_command(frame, 3, boundary=boundary)

    def _schedule_boundary(self, index: int, before_write: Callable[[], None]) -> WriteBoundary:
        """Suppress Lite replay only for this batch, without changing the committed replay state."""
        return WriteBoundary(index, before_write, self._connection_prelude_without_replay)

    async def _clear_failed_schedule(self) -> None:
        """Best-effort clear a partial replacement without claiming rollback."""
        try:
            await self._send_command(self._schedule_reset(self._controller_mode), 3)
        except Exception:
            self._logger.exception("%s: Failed to clear a partial schedule replacement", self.name)

    async def _finish_schedule_cleanup(self, failure: BaseException) -> None:
        """Complete failed-replacement cleanup before propagating cancellation."""
        _, cancelled = await finish_shielded_cleanup(self._clear_failed_schedule())
        if isinstance(failure, asyncio.CancelledError):
            raise failure
        if cancelled:
            raise asyncio.CancelledError from failure

    async def _send_schedule_replacement(
        self, frames: list[bytes | bytearray], controller_mode: LedControllerMode, *, reset_index: int
    ) -> None:
        """Only a possibly submitted reset can justify clearing the previous schedule."""
        started = False

        with self._observe_mode_write() as mark_submitted:

            def before_reset() -> None:
                nonlocal started
                started = True
                mark_submitted()
                self._start_schedule_edit(controller_mode)

            try:
                await self._send_command(frames, 3, boundary=self._schedule_boundary(reset_index, before_reset))
            except (Exception, asyncio.CancelledError) as ex:
                if not started:
                    raise
                await self._finish_schedule_cleanup(ex)
                raise

    def _replay_schedule(self) -> list[bytes]:
        """Rebuild fresh message IDs for authoritative wire payloads."""
        assert self._owned_schedule is not None  # nosec
        scene = self._controller_mode is LedControllerMode.SCENE
        return [
            bytes(
                create_command_encoding(165 if scene else 90, 25 if scene else 6, self.get_next_msg_id(), list(payload))
            )
            for payload in self._owned_schedule
        ]

    async def _connection_prelude_without_replay(self) -> Sequence[bytes]:
        """Invalidate manual levels on every connection without replaying a schedule."""
        self._channel_levels.clear()
        return await super()._connection_prelude()

    async def _connection_prelude(self) -> Sequence[bytes]:
        """Invalidate manual levels on connect without replaying schedules."""
        return await self._connection_prelude_without_replay()

    def _parse_notification(self, data: bytes | bytearray) -> ParsedNotification | None:
        """Parse LED and accessory notifications."""
        parsed = commands.parse_notification(data, self.model.spec)
        if isinstance(parsed, FanStatusNotification) and (
            not isinstance(self.model.spec, LedSpec) or LedFeature.FAN not in self.model.spec.features
        ):
            self._logger.debug("%s: Ignoring fan readout frame on non-fan model %s", self.name, self.model.name)
            return None
        return parsed

    def _record_notification(self, parsed: ParsedNotification) -> None:
        """Store the last LED notification and log its values."""
        if isinstance(parsed, RuntimeNotification):
            self.last_runtime_notification = parsed
            self._logger.debug(
                "%s: Runtime notification received; firmware=%s runtime_minutes=%s",
                self.name,
                parsed.firmware_version,
                parsed.runtime_minutes,
            )
        elif isinstance(parsed, FanStatusNotification):
            self.last_fan_status_notification = parsed
            self._logger.debug(
                "%s: Fan status notification received; firmware=%s fan_rpm=%s temperature_celsius=%s",
                self.name,
                parsed.firmware_version,
                parsed.fan_rpm,
                parsed.temperature_celsius,
            )
        elif isinstance(parsed, ScheduleSnapshotNotification):
            self.last_schedule_snapshot_notification = parsed
            self._logger.debug(
                "%s: Schedule snapshot notification received; firmware=%s points=%s",
                self.name,
                parsed.firmware_version,
                parsed.points,
            )

    @property
    def colors(self) -> dict[str, int]:
        """Return supported LED channel names and protocol IDs."""
        return dict(self.model.color_channels)

    def _color_id(self, color: str | int) -> int | None:
        """Return protocol channel id for a color name or id."""
        color_id: int | None = None
        colors = self.model.color_channels
        if isinstance(color, int) and not isinstance(color, bool) and color in colors.values():
            color_id = color
        elif isinstance(color, str) and color in colors:
            color_id = colors[color]
        return color_id

    def _normalize_brightness(self, brightness: int | Sequence[int] | Mapping[str | int, int]) -> dict[int, int]:
        """Normalize raw model-unit brightness inputs to protocol channel ids."""
        if isinstance(brightness, int):
            return self._normalize_brightness_mapping({self._primary_schedule_color(): brightness})
        if isinstance(brightness, Mapping):
            return self._normalize_brightness_mapping(brightness)
        return self._normalize_brightness_sequence(brightness)

    def _normalize_brightness_sequence(self, brightness: Sequence[int]) -> dict[int, int]:
        """Resolve ordered raw levels to the primary channel or all channel slots."""
        brightness_values = list(brightness)
        if not brightness_values:
            raise ValueError("At least one brightness level is required")
        channel_count = self._channel_count()
        if len(brightness_values) == 1:
            return self._normalize_brightness(brightness_values[0])
        if len(brightness_values) != channel_count:
            raise ValueError(f"Expected 1 or {channel_count} brightness levels")
        return self._normalize_brightness_mapping(dict(enumerate(brightness_values)))

    def _normalize_brightness_mapping(self, brightness: Mapping[str | int, int]) -> dict[int, int]:
        """Normalize mapping-style brightness input to protocol channel ids."""
        if not brightness:
            raise ValueError("At least one brightness level is required")
        result: dict[int, int] = {}
        for color, level in brightness.items():
            color_id = self._color_id(color)
            if color_id is None:
                raise ValueError(f"Color not supported: {color}")
            self.model.spec.validate_level(color_id, level)
            result[color_id] = level
        return result

    def _channel_count(self) -> int:
        """Return number of protocol channel slots for this model."""
        return max(self.model.color_channels.values()) + 1

    def _brightness_parameter_values(self, brightness: int | Sequence[int] | Mapping[str | int, int]) -> list[int]:
        """Return auto schedule brightness parameters ordered by channel id."""
        brightness_by_channel = self._normalize_brightness(brightness)
        full_levels = {**dict.fromkeys(self.model.color_channels.values(), 0), **brightness_by_channel}
        self._validate_power_limit(full_levels)
        return [
            self.model.spec.to_wire_level(channel_id, brightness_by_channel[channel_id])
            if channel_id in brightness_by_channel
            else 255
            for channel_id in range(self._channel_count())
        ]

    async def set_brightness(self, brightness: int | Sequence[int] | Mapping[str | int, int]) -> None:
        """Switch to manual mode and set brightness in raw model units.

        The vendor app sends ``switchToManual()`` before manual slider writes;
        keeping both in one paced transaction avoids racing auto mode. On
        power-limited models partial updates require a known manual blend
        on the current BLE connection.
        """
        brightness_by_channel = self._normalize_brightness(brightness)
        partial = self._power_profile is not None and len(brightness_by_channel) != len(self.model.color_channels)
        async with self._schedule_lock:
            blend = brightness_by_channel
            if partial:
                if not self._channel_levels:
                    raise ValueError(_COMPLETE_BLEND_REQUIRED)
                blend = self._channel_levels | brightness_by_channel
            self._validate_power_limit(blend)
            levels = sorted(brightness_by_channel.items())
            if self._power_profile is not None:
                # Off targets also form the first part of a safe reconnect batch.
                levels.sort(key=lambda item: (item[1] != 0, item[1] > self._channel_levels.get(item[0], 0)))
            switch = bytes(commands.create_switch_to_manual_mode_command(self.get_next_msg_id()))
            with self._observe_mode_write() as mark_submitted:
                if self._power_profile is not None and not partial:
                    await self._send_full_blend(switch, levels, mark_submitted)
                else:
                    frames = [switch, *(self._level_frame(ch, level) for ch, level in levels)]
                    boundary = self._manual_write_boundary(mark_submitted, partial=partial)
                    await self._send_command(frames, 1 if partial else 3, boundary=boundary)
            self._auto_mode = False
            self._channel_levels.update(blend)

    def _level_frame(self, channel: int, level: int) -> bytes:
        return bytes(
            commands.create_set_brightness_command(
                self.get_next_msg_id(), channel, self.model.spec.to_wire_level(channel, level)
            )
        )

    async def _send_full_blend(
        self, switch: bytes, levels: list[tuple[int, int]], mark_submitted: Callable[[], None]
    ) -> None:
        """Use the warm ordering only while its validated starting blend survives."""
        frames = [self._level_frame(ch, level) for ch, level in levels]
        prefix = switch

        def invalidate() -> None:
            mark_submitted()
            self._channel_levels.clear()

        def prepare_unknown() -> list[bytes]:
            if not self._needs_blend_staging(levels):
                return [switch]
            # The first nonzero target can overwrite its old level directly once
            # every other channel is down. Zero targets already lead the batch.
            nonzero = [ch for ch, level in levels if level]
            return [switch, *(self._level_frame(ch, 0) for ch in nonzero[1:])]

        async def reconnect() -> Sequence[bytes]:
            nonlocal prefix
            prelude = list(await self._connection_prelude_without_replay())
            invalidate()
            # The transport emits one attempt prefix after the connection prelude.
            # Keep the switch exactly once even when a warm batch reconnects.
            setup = prepare_unknown()
            prefix = setup.pop()
            return [*prelude, *setup]

        def start_attempt() -> bytes:
            invalidate()
            return prefix

        if not self._channel_levels:
            frames = [*prepare_unknown(), *frames]
            boundary = WriteBoundary(0, invalidate, self._connection_prelude_without_replay)
        else:
            boundary = WriteBoundary(0, mark_submitted, reconnect, attempt_prefix=start_attempt)
        await self._send_command(frames, 3, boundary=boundary)

    def _needs_blend_staging(self, levels: list[tuple[int, int]]) -> bool:
        """Reserve staging for overdrive and blends with little power headroom."""
        profile = self._power_profile
        assert profile is not None  # nosec
        # Leave room for any one channel still at its hardware maximum.
        # This is not readback: an external controller can change multiple levels.
        requested = headroom = 0.0
        for channel, level in levels:
            if level > 100:
                return True
            curve = profile.channels[channel]
            watts = curve.power_at(level)
            requested += watts
            headroom = max(headroom, curve.power_at(curve.max_level) - watts)
        return requested + headroom > profile.max_led_power()

    def _manual_write_boundary(
        self,
        before_write: Callable[[], None],
        *,
        partial: bool = False,
    ) -> WriteBoundary | None:
        """Observe a manual-mode write; Lite reconnects must not replay the auto schedule first."""
        if partial:

            def invalidate() -> None:
                before_write()
                self._channel_levels.clear()

            async def reject_partial_reconnect() -> Sequence[bytes]:
                # A different controller could have changed the omitted channels.
                self._channel_levels.clear()
                raise ValueError(_COMPLETE_BLEND_REQUIRED)

            return WriteBoundary(0, invalidate, reject_partial_reconnect)
        replay = self._auto_mode and self._should_replay_owned_schedule()
        return self._mode_write_boundary(
            before_write, prelude=self._connection_prelude_without_replay if replay else None
        )

    def _primary_schedule_color(self) -> str:
        """Return the single channel used by plain auto schedules."""
        if "white" in self.model.color_channels:
            return "white"
        return min(self.model.color_channels, key=self.model.color_channels.__getitem__)

    async def turn_on(self) -> None:
        """Turn on the light to the highest safe uniform brightness."""
        if self._power_profile is None:
            await self.set_brightness(
                {
                    color_name: self.model.spec.max_level(channel)
                    for color_name, channel in self.model.color_channels.items()
                }
            )
            return
        max_uniform = min(100, *(self.model.spec.max_level(ch) for ch in self.model.color_channels.values()))
        target = 0
        for level in range(max_uniform, 0, -1):
            candidate = dict.fromkeys(self.model.color_channels.values(), level)
            if not self._power_profile.exceeds_limit(candidate):
                target = level
                break
        await self.set_brightness(dict.fromkeys(self.model.color_channels, target))

    async def turn_off(self) -> None:
        """Turn off the light."""
        await self.set_brightness({color_name: 0 for color_name in self.model.color_channels})

    async def _send_auxiliary(self, cmd: bytearray, *, notification_wait: float | None = None) -> None:
        """Prevent accessory/status reconnects between blend validation and transmission."""
        async with self._schedule_lock:
            await self._send_command(cmd, 3, notification_wait=notification_wait)

    async def sync_clock(self, timestamp: datetime | None = None) -> None:
        """Synchronize the clock without racing an LED transaction."""
        async with self._schedule_lock:
            await super().sync_clock(timestamp)

    async def query_status(self) -> None:
        """Ask the device to send its runtime/status notification snapshot."""
        cmd = commands.create_query_status_command(self.get_next_msg_id())
        await self._send_auxiliary(cmd, notification_wait=STATUS_NOTIFICATION_WAIT)

    async def set_fan_speed(self, speed_percent: int) -> None:
        """Set the fan speed percentage on fan-equipped models.

        Values below the model's minimum are clamped to it (the app clamps the
        VIVID III to 25 %). Manual speed leaves temperature auto mode.
        """
        if not isinstance(self.model.spec, LedSpec) or LedFeature.FAN not in self.model.spec.features:
            raise ValueError(f"Model does not support fan control: {self.model.name}")
        if speed_percent < 0 or speed_percent > 100:
            raise ValueError("Fan speed must be between 0 and 100 percent")
        if 0 < speed_percent < self.model.min_fan_speed:
            speed_percent = self.model.min_fan_speed
        cmd = commands.create_set_fan_speed_command(self.get_next_msg_id(), speed_percent)
        await self._send_auxiliary(cmd)
        self._fan_auto = False

    async def set_fan_auto(self) -> None:
        """Switch the fan to temperature-controlled auto mode.

        Matches the vendor app's ``LedInfo::setFanAuto()`` frame; the fan then
        starts/stops from the configured start/stop temperatures.
        """
        if not isinstance(self.model.spec, LedSpec) or LedFeature.FAN not in self.model.spec.features:
            raise ValueError(f"Model does not support fan control: {self.model.name}")
        cmd = commands.create_fan_auto_mode_command(self.get_next_msg_id())
        await self._send_auxiliary(cmd)
        self._fan_auto = True

    async def set_fan_start_stop_temp(self, start_temp: int, stop_temp: int) -> None:
        """Set the VIVID3 fan start/stop temperatures used by auto mode."""
        if not isinstance(self.model.spec, LedSpec) or LedFeature.FAN not in self.model.spec.features:
            raise ValueError(f"Model does not support fan control: {self.model.name}")
        cmd = commands.create_vivid3_fan_start_stop_temp_command(
            self.get_next_msg_id(),
            start_temp,
            stop_temp,
        )
        await self._send_auxiliary(cmd)
        self._fan_start_temp = start_temp
        self._fan_stop_temp = stop_temp

    async def set_temp_protect(self, enabled: bool) -> None:
        """Toggle the VIVID3 temperature protection.

        Matches the vendor app's ``Vivid3Info::tempProtect()`` frame. The device
        sends no acknowledgement, so the new state is tracked optimistically.
        """
        if (
            not isinstance(self.model.spec, LedSpec)
            or LedFeature.TEMPERATURE_PROTECTION not in self.model.spec.features
        ):
            raise ValueError(f"Model does not support temperature protection: {self.model.name}")
        cmd = commands.create_vivid3_temp_protect_command(self.get_next_msg_id(), enabled)
        await self._send_auxiliary(cmd)
        self._temp_protect = enabled

    async def set_bluetooth_led(self, enabled: bool) -> None:
        """Toggle the VIVID3 indicator LED.

        Matches the vendor app's ``Vivid3Info::setLed()`` frame. The device
        sends no acknowledgement, so the new state is tracked optimistically.
        """
        if not isinstance(self.model.spec, LedSpec) or LedFeature.INDICATOR_LED not in self.model.spec.features:
            raise ValueError(f"Model does not support the indicator LED switch: {self.model.name}")
        cmd = commands.create_vivid3_bluetooth_led_command(self.get_next_msg_id(), enabled)
        await self._send_auxiliary(cmd)
        self._bluetooth_led = enabled

    @property
    def temp_protect(self) -> bool:
        """Return the optimistically tracked temperature-protection state."""
        return self._temp_protect

    @property
    def bluetooth_led(self) -> bool:
        """Return the optimistically tracked indicator-LED state."""
        return self._bluetooth_led

    @property
    def fan_auto(self) -> bool:
        """Return whether the fan is in temperature-controlled auto mode."""
        return self._fan_auto

    @property
    def fan_start_temp(self) -> int | None:
        """Return the last fan start temperature in whole degrees Celsius."""
        return self._fan_start_temp

    @property
    def fan_stop_temp(self) -> int | None:
        """Return the last fan stop temperature in whole degrees Celsius."""
        return self._fan_stop_temp

    async def add_setting(
        self,
        sunrise: datetime,
        sunset: datetime,
        max_brightness: int | Sequence[int] | Mapping[str | int, int] = 100,
        ramp_up_in_minutes: int = 0,
        weekdays: list[WeekdaySelect] | None = None,
    ) -> None:
        """Add a scene in raw model units without claiming full schedule authority."""
        self._validate_scene_support()
        async with self._schedule_lock:
            brightness = self._brightness_parameter_values(max_brightness)
            cmd = commands.create_add_auto_setting_command(
                self.get_next_msg_id(),
                sunrise.time(),
                sunset.time(),
                brightness,
                ramp_up_in_minutes,
                self._scene_weekdays(weekdays),
            )
            await self._send_schedule_edit(cmd, LedControllerMode.SCENE)

    async def replace_settings(self, settings: Sequence[LedSchedule]) -> None:
        """Replace all scenes in one paced transaction and retain replay authority."""
        self._validate_scene_support()
        async with self._schedule_lock:
            head = [
                commands.create_set_time_command(self.get_next_msg_id(), self._device_time()),
                *self._schedule_setup(LedControllerMode.SCENE),
            ]
            entries = [
                commands.create_add_auto_setting_command(
                    self.get_next_msg_id(),
                    setting.sunrise.time(),
                    setting.sunset.time(),
                    self._brightness_parameter_values(setting.max_brightness),
                    setting.ramp_up_in_minutes,
                    self._scene_weekdays(setting.weekdays),
                )
                for setting in settings
            ]
            batch = [*head, *entries]
            await self._send_schedule_replacement(batch, LedControllerMode.SCENE, reset_index=1)
            self._owned_schedule = tuple(bytes(entry[6:-1]) for entry in entries)
            self._auto_mode = True

    async def remove_setting(
        self,
        sunrise: datetime,
        sunset: datetime,
        ramp_up_in_minutes: int = 0,
        weekdays: list[WeekdaySelect] | None = None,
    ) -> None:
        """Remove a scene and relinquish authority over the remaining periods."""
        self._validate_scene_support()
        cmd = commands.create_delete_auto_setting_command(
            self.get_next_msg_id(),
            sunrise.time(),
            sunset.time(),
            ramp_up_in_minutes,
            self._scene_weekdays(weekdays),
            brightness_channels=self._channel_count(),
        )
        async with self._schedule_lock:
            await self._send_schedule_edit(cmd, LedControllerMode.SCENE)

    async def reset_settings(self, *, controller_mode: LedControllerMode | None = None) -> None:
        """Clear scenes or custom curves without conflating their reset commands."""
        async with self._schedule_lock:
            mode = self._controller_mode if controller_mode is None else controller_mode
            if mode is LedControllerMode.SCENE:
                self._validate_scene_support()
            await self._send_schedule_edit(self._schedule_reset(mode), mode)

    async def reset_auto_curve(self) -> None:
        """Clear custom points without changing or revoking an owned scene program."""
        async with self._schedule_lock:
            if self._controller_mode is LedControllerMode.CUSTOM_CURVE:
                await self._send_schedule_edit(
                    self._schedule_reset(LedControllerMode.CUSTOM_CURVE), self._controller_mode
                )
            else:

                def mark_submitted() -> None:
                    self._schedule_revision += 1

                boundary = self._schedule_boundary(0, mark_submitted)
                await self._send_command(self._schedule_reset(LedControllerMode.CUSTOM_CURVE), 3, boundary=boundary)

    async def set_auto_point(self, channel: int, minutes: int, level: int) -> None:
        """Write one auto-curve point (``0x5A, 6``) in raw model units.

        Time encoding follows the model family (see ``create_auto_point_command``);
        prefer :meth:`set_auto_curve` when writing more than one point.
        """
        self._validate_auto_point(channel, minutes, level)
        if self._power_profile is not None:
            raise ValueError("Power-limited lights require a complete curve via set_auto_curve")
        cmd = commands.create_auto_point_command(
            self.get_next_msg_id(),
            channel,
            minutes,
            self.model.spec.to_wire_level(channel, level),
            protocol=self.model.spec.protocol,
        )
        async with self._schedule_lock:
            await self._send_schedule_edit(cmd, LedControllerMode.CUSTOM_CURVE)

    async def set_auto_curve(self, points: Sequence[tuple[int, int, int]]) -> None:
        """Replace raw model-unit points using reset, custom mode and paced writes."""
        if not points:
            raise ValueError("Auto curve must contain at least one point")
        channel_counts: dict[int, int] = {}
        for channel, minutes, level in points:
            self._validate_auto_point(channel, minutes, level)
            channel_counts[channel] = channel_counts.get(channel, 0) + 1
            if channel_counts[channel] > 1440:
                raise ValueError(f"Auto curve channel {channel} supports at most 1440 points")
        async with self._schedule_lock:
            if self._power_profile is not None:
                points = self._power_profile.safe_curve_upload(points)
            commands_to_send = [
                *self._schedule_setup(LedControllerMode.CUSTOM_CURVE),
                *(
                    bytes(
                        commands.create_auto_point_command(
                            self.get_next_msg_id(),
                            channel,
                            minutes,
                            self.model.spec.to_wire_level(channel, level),
                            protocol=self.model.spec.protocol,
                        )
                    )
                    for channel, minutes, level in points
                ),
            ]
            await self._send_schedule_replacement(commands_to_send, LedControllerMode.CUSTOM_CURVE, reset_index=0)
            self._owned_schedule = tuple(bytes(frame[6:-1]) for frame in commands_to_send[2:])
            self._auto_mode = True

    def _validate_auto_point(self, channel: int, minutes: int, level: int) -> None:
        """Validate one auto-curve point against this model."""
        if not self.model.color_channels:
            raise ValueError(f"Model does not support auto curve points: {self.model.name}")
        if channel not in self.model.color_channels.values():
            raise ValueError(f"Channel must be between 0 and {self._channel_count() - 1}")
        if not 0 <= minutes <= commands.AUTO_POINT_MAX_MINUTES:
            raise ValueError(f"Minutes must be between 0 and {commands.AUTO_POINT_MAX_MINUTES}")
        self.model.spec.validate_level(channel, level)

    async def enable_auto_mode(
        self,
        timestamp: datetime | None = None,
        *,
        controller_mode: LedControllerMode | None = None,
    ) -> None:
        """Sync time and enable scenes or explicitly selected custom curves."""
        async with self._schedule_lock:
            with self._observe_mode_write() as mark_submitted:

                def before_write() -> None:
                    mark_submitted()
                    self._channel_levels.clear()

                await self._enable_auto_mode_locked(timestamp, controller_mode or self._controller_mode, before_write)
            self._auto_mode = True

    async def _enable_auto_mode_locked(
        self, timestamp: datetime | None, mode: LedControllerMode, mark_submitted: Callable[[], None]
    ) -> None:
        """Enable the requested controller without changing replay state during setup."""
        if mode is LedControllerMode.SCENE:
            self._validate_scene_support()
            switch = commands.create_switch_to_scene_mode_command
        else:
            switch = commands.create_switch_to_auto_mode_command
        time_cmd = commands.create_set_time_command(self.get_next_msg_id(), timestamp or self._device_time())
        if mode is not self._controller_mode:

            def before_switch() -> None:
                mark_submitted()
                self._start_schedule_edit(mode)

            boundary = self._schedule_boundary(1, before_switch)
            await self._send_command([time_cmd, switch(self.get_next_msg_id())], 3, boundary=boundary)
        elif self._should_replay_owned_schedule():
            # Replaying our own schedule never invalidates it, even on a failed write.
            frames = [time_cmd, *self._schedule_setup(), *self._replay_schedule()]
            started = False

            def before_reset() -> None:
                nonlocal started
                started = True
                mark_submitted()

            try:
                await self._send_command(frames, 3, boundary=self._schedule_boundary(1, before_reset))
            except (Exception, asyncio.CancelledError) as ex:
                if not started:
                    raise
                await self._finish_schedule_cleanup(ex)
                raise
        else:
            mode_cmd = switch(self.get_next_msg_id())
            boundary = (
                WriteBoundary(1, mark_submitted, self._connection_prelude)
                if self._power_profile is not None
                else self._mode_write_boundary(mark_submitted, index=1)
            )
            await self._send_command([time_cmd, mode_cmd], 3, boundary=boundary)
            self._channel_levels.clear()

    def _should_replay_owned_schedule(self) -> bool:
        """Return whether Lite initialization can replay an authoritative schedule."""
        return self._owned_schedule is not None and (
            self.model.replay_auto_on_reconnect or replay_auto_on_reconnect(self.name)
        )

    async def set_manual_mode(self) -> None:
        """Switch to manual mode without changing brightness."""
        async with self._schedule_lock:
            cmd = commands.create_switch_to_manual_mode_command(self.get_next_msg_id())
            with self._observe_mode_write() as mark_submitted:
                await self._send_command(cmd, 3, boundary=self._manual_write_boundary(mark_submitted))
            self._auto_mode = False


__all__ = ["ChihirosDevice", "LedSchedule"]
