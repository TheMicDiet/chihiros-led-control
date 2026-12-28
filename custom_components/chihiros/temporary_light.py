"""Temporary all-channel lighting with a recoverable restore target."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .coordinator import MODE_AUTO, MODE_MANUAL
from .lib.chihiros_led_control.models import LedControllerMode, LedSpec
from .models import ha_led_level

if TYPE_CHECKING:
    from collections.abc import Callable

    from .models import LedChihirosData

_LOGGER = logging.getLogger(__name__)
_RETRY_SECONDS = 60


class TemporaryLight:
    """Remember and restore the state displaced by a temporary light level."""

    def __init__(self) -> None:
        """Initialize an inactive temporary session."""
        self._deadline: datetime | None = None
        self._target: dict[str, Any] | None = None
        self._brightness: int | None = None
        self._error: str | None = None
        self._cancel_timer: Callable[[], None] | None = None
        self._generation = 0
        self._closed = False

    @property
    def active(self) -> bool:
        """Return whether restoration remains outstanding."""
        return self._target is not None

    @property
    def attributes(self) -> dict[str, Any]:
        """Expose the deadline, restore destination and most recent failure."""
        return {
            "deadline": self._deadline.isoformat() if self._deadline else None,
            "restore_target": self._target.copy() if self._target else None,
            "brightness": self._brightness,
            "error": self._error,
        }

    def can_start(self, data: LedChihirosData) -> bool:
        """Return whether a temporary session can preserve a restore target."""
        if self.active:
            return True
        if data.coordinator.commanded_mode == MODE_AUTO:
            return data.light_schedule.auto_controller is not None
        return data.coordinator.commanded_mode == MODE_MANUAL and self._valid_levels(
            data, data.light_schedule.manual_levels
        )

    def load(self, saved: dict[str, Any]) -> None:
        """Load a previously persisted session without commanding the lamp."""
        snapshot = saved.get("temporary")
        if not isinstance(snapshot, dict):
            return
        raw_deadline = snapshot.get("deadline")
        if not isinstance(raw_deadline, str):
            return
        deadline = dt_util.parse_datetime(raw_deadline)
        target = snapshot.get("target")
        if deadline is None or deadline.tzinfo is None or not isinstance(target, dict):
            return
        if not self._valid_target_shape(target):
            return
        self._deadline = deadline
        self._target = target
        self._brightness = snapshot.get("brightness")
        self._error = snapshot.get("error")

    @staticmethod
    def _valid_target_shape(target: dict[str, Any]) -> bool:
        if target.get("mode") == MODE_MANUAL:
            return isinstance(target.get("levels"), dict)
        if target.get("mode") != MODE_AUTO:
            return False
        try:
            LedControllerMode(target.get("controller_mode"))
        except (TypeError, ValueError):
            return False
        return True

    def dump(self) -> dict[str, Any]:
        """Return the JSON-serializable session snapshot."""
        if not self.active:
            return {}
        return {
            "deadline": cast(datetime, self._deadline).isoformat(),
            "target": self._target,
            "brightness": self._brightness,
            "error": self._error,
        }

    def start(self, data: LedChihirosData) -> None:
        """Arm restoration after platforms have finished setup."""
        self._closed = False
        if self.active:
            self._arm(data)

    def close(self) -> None:
        """Cancel timers without changing the saved session."""
        self._closed = True
        self._cancel()

    def cancel(self) -> None:
        """Discard the session when a newer explicit command supersedes it."""
        self._cancel()
        self._deadline = None
        self._target = None
        self._brightness = None
        self._error = None

    @staticmethod
    def _validate_power(data: LedChihirosData, levels: dict[str, int], *, lower: bool) -> None:
        if (profile := data.device.power_profile) is not None:
            colors = data.device.colors
            profile.validate_levels({colors[name]: level for name, level in levels.items()}, lower_power_mode=lower)

    def validate_lower_power_restore(self, data: LedChihirosData) -> None:
        """Reject a budget change that would strand a temporary manual override."""
        if self._target and self._target["mode"] == MODE_MANUAL:
            self._validate_power(data, self._target["levels"], lower=True)

    async def async_turn_on(self, data: LedChihirosData) -> None:
        """Set all channels temporarily, preserving the original restore target."""
        async with data.coordinator.async_device_command():
            target = self._target if self.active else self._restore_target(data)
            draft = data.light_schedule.draft
            brightness = draft.temporary_brightness
            spec = cast(LedSpec, data.device.model.spec)
            levels = {
                color: ha_led_level(spec, channel, brightness, power_limited=data.device.power_profile is not None)
                for color, channel in data.device.colors.items()
            }
            try:
                self._validate_power(data, levels, lower=data.device.lower_power_mode)
            except ValueError as ex:
                raise HomeAssistantError(f"Cannot apply temporary light: {ex}") from ex
            deadline = dt_util.utcnow() + timedelta(minutes=draft.temporary_minutes)
            extending = self.active
            if not extending:
                # The first write may partly succeed. Keep its restore target even on failure.
                self._target = target
                self._deadline = deadline
                self._arm(data)
                self._changed(data)
            try:
                await data.device.set_brightness(levels)
            except asyncio.CancelledError as ex:
                self._brightness = None
                self._failed(data, "apply temporary light", ex)
                raise
            except Exception as ex:
                self._brightness = None
                self._failed(data, "apply temporary light", ex)
                raise HomeAssistantError(f"Failed to apply temporary light for {data.device.name}") from ex
            self._brightness = brightness
            if extending:
                self._deadline = deadline
                self._arm(data)
            self._error = None
            data.coordinator.async_record_mode(MODE_MANUAL)
            self._changed(data)

    async def async_turn_off(self, data: LedChihirosData) -> None:
        """Restore the displaced state; retain it if the write fails."""
        async with data.coordinator.async_device_command():
            if self.active:
                await self._restore(data)

    def _restore_target(self, data: LedChihirosData) -> dict[str, Any]:
        if data.coordinator.commanded_mode == MODE_AUTO and data.light_schedule.auto_controller is not None:
            return {"mode": MODE_AUTO, "controller_mode": data.light_schedule.auto_controller.value}
        if data.coordinator.commanded_mode == MODE_MANUAL:
            levels = data.light_schedule.manual_levels
            if self._valid_levels(data, levels):
                return {"mode": MODE_MANUAL, "levels": dict(levels)}
        raise HomeAssistantError("Cannot start temporary light without a known complete state to restore")

    @staticmethod
    def _valid_levels(data: LedChihirosData, levels: Any) -> bool:
        colors = data.device.colors
        if not isinstance(levels, dict) or not colors or set(levels) != set(colors):
            return False
        spec = cast(LedSpec, data.device.model.spec)
        return all(
            type(levels[color]) is int and 0 <= levels[color] <= spec.max_level(channel)
            for color, channel in colors.items()
        )

    async def _restore(self, data: LedChihirosData) -> None:
        target = cast(dict[str, Any], self._target)
        try:
            commanded_mode = await self._write_target(data, target)
        except ValueError as ex:
            self.cancel()
            self._changed(data)
            raise HomeAssistantError(f"Invalid temporary light restore target for {data.device.name}") from ex
        except asyncio.CancelledError as ex:
            self._brightness = None
            self._deadline = dt_util.utcnow() + timedelta(seconds=_RETRY_SECONDS)
            self._arm(data)
            self._failed(data, "restore temporary light", ex)
            raise
        except Exception as ex:
            self._brightness = None
            self._deadline = dt_util.utcnow() + timedelta(seconds=_RETRY_SECONDS)
            self._arm(data)
            self._failed(data, "restore temporary light", ex)
            raise HomeAssistantError(f"Failed to restore light for {data.device.name}") from ex
        self.cancel()
        data.coordinator.async_record_mode(commanded_mode)
        data.light_schedule.acclimation.resume(data)
        self._changed(data)

    async def _write_target(self, data: LedChihirosData, target: dict[str, Any]) -> str:
        if target.get("mode") == MODE_AUTO:
            mode = LedControllerMode(target["controller_mode"])
            await data.device.enable_auto_mode(dt_util.now(), controller_mode=mode)
            return MODE_AUTO
        if target.get("mode") == MODE_MANUAL and self._valid_levels(data, target.get("levels")):
            await data.device.set_brightness(target["levels"])
            return MODE_MANUAL
        raise ValueError("Invalid temporary light restore target")

    def _arm(self, data: LedChihirosData) -> None:
        self._cancel()
        if self._closed or self._deadline is None:
            return
        delay = max(0.0, (self._deadline - dt_util.utcnow()).total_seconds())
        generation = self._generation

        @callback
        def fire(_now: datetime) -> None:
            data.coordinator.hass.async_create_task(self._expire(data, generation))

        self._cancel_timer = async_call_later(data.coordinator.hass, delay, fire)

    async def _expire(self, data: LedChihirosData, generation: int) -> None:
        try:
            async with data.coordinator.async_device_command():
                if self.active and generation == self._generation and not self._closed:
                    await self._restore(data)
        except HomeAssistantError:
            # Restore failures are logged and retained for retry by _restore.
            return

    def _cancel(self) -> None:
        self._generation += 1
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    def _failed(self, data: LedChihirosData, operation: str, ex: Exception | asyncio.CancelledError) -> None:
        self._error = f"{operation}: {ex}"
        _LOGGER.warning("%s: Failed to %s: %s", data.coordinator.address, operation, ex)
        self._changed(data)

    @staticmethod
    def _changed(data: LedChihirosData) -> None:
        data.light_schedule.async_changed()
        data.coordinator.async_update_listeners()
