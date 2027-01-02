"""Heater controls and telemetry for Home Assistant.

Measured temperature/power, configured power and runtime are reported by the
device. The last commanded mode, shared target temperature and write-only
settings are restored as assumptions without re-sending commands.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberDeviceClass, NumberExtraStoredData, NumberMode, RestoreNumber
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_OFF, STATE_ON, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util.file import WriteError
from homeassistant.util.unit_conversion import TemperatureConverter

from .coordinator import (
    ATTR_HEATER_ALARM_BITS,
    ATTR_HEATER_ALARMS,
    MODE_AUTO,
    MODE_MANUAL,
    MODES,
)
from .entity import ChihirosCoordinatorEntity
from .heater_schedule import (
    HEATER_SETTINGS_UNKNOWN_MESSAGE,
    SCENE_MAX_TEMPERATURE_C,
    SCENE_MIN_TEMPERATURE_C,
    max_heater_target_temperature,
    min_heater_protector_temperature,
    validate_heater_target_against_protector,
)
from .lib.chihiros_led_control.devices.heater import HeaterSettingsUnknownError
from .lib.chihiros_led_control.protocol.heater import (
    HEATER_MAX_POWER_WATTS,
    HEATER_MAX_TEMPERATURE_C,
    HEATER_PROTECTOR_GAP_C,
    HEATER_PROTECTOR_MAX_TEMPERATURE_C,
)
from .lib.chihiros_led_control.protocol.notifications import (
    HeaterPowerNotification,
    HeaterStatusNotification,
)
from .models import HeaterChihirosData

# The wire carries power as watts ÷ 10, so 10 W is the finest settable step.
HEATER_POWER_STEP_WATTS = 10
# Temperatures use [whole, hundredths] on the wire and tenths internally.
HEATER_TEMPERATURE_STEP_C = 0.1


class ChihirosHeaterEntity(ChihirosCoordinatorEntity):
    """Shared availability and naming for heater entities."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        data: HeaterChihirosData,
        unique_id_suffix: str,
        translation_key: str,
    ) -> None:
        """Initialize the heater entity."""
        super().__init__(data, unique_id_suffix)
        self._client = data.device
        self._attr_translation_key = translation_key


@dataclass
class HeaterNumberStoredData(NumberExtraStoredData):
    """Native number data with provenance preserved while unavailable."""

    heater_setting_known: bool
    protection_confirmed: bool = False


class ChihirosHeaterNumber(ChihirosHeaterEntity, RestoreNumber):
    """Base for setpoints restored without re-sending commands.

    Write-only values remain optimistic. Configured power can additionally be
    superseded by a real device notification.
    """

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = HEATER_MAX_TEMPERATURE_C
    _attr_native_step = HEATER_TEMPERATURE_STEP_C

    def __init__(
        self,
        data: HeaterChihirosData,
        unique_id_suffix: str,
        translation_key: str,
    ) -> None:
        """Initialize the heater number."""
        super().__init__(data, unique_id_suffix, translation_key)
        self._restored_value: float | None = None
        self._write_lock = asyncio.Lock()

    async def async_added_to_hass(self) -> None:
        """Restore the last value written through Home Assistant, without re-sending it."""
        await super().async_added_to_hass()
        if isinstance(self, (ChihirosHeaterTemperatureNumber, ChihirosHeaterPowerNumber)):
            extra = await self.async_get_last_extra_data()
            stored = extra.as_dict() if extra is not None else {}
            if "heater_setting_known" in stored:
                if stored["heater_setting_known"] is not True:
                    return
            else:
                state = await self.async_get_last_state()
                if state is None or state.attributes.get("heater_setting_known") is not True:
                    return
        value = await self._async_restore_native_value()
        if value is None or not self.native_min_value <= value <= self.native_max_value:
            return
        try:
            self._restore_client_value(value)
        except ValueError:
            return
        self._restored_value = value

    @property
    def extra_restore_state_data(self) -> HeaterNumberStoredData:
        """Store provenance with native data, even when the HA state is unavailable."""
        value = self.native_value
        return HeaterNumberStoredData(
            self.native_max_value,
            self.native_min_value,
            self.native_step,
            self.native_unit_of_measurement,
            value,
            value is not None,
            protection_confirmed=isinstance(self, ChihirosHeaterProtectorNumber) and value is not None,
        )

    async def _async_restore_native_value(self) -> float | None:
        """Prefer native number data; older versions only saved the displayed state."""
        if (data := await self.async_get_last_number_data()) is not None:
            return data.native_value
        if (state := await self.async_get_last_state()) is None:
            return None
        try:
            return self._legacy_native_value(float(state.state), state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
        except (ValueError, HomeAssistantError):
            return None

    def _legacy_native_value(self, value: float, stored_unit: str | None) -> float:
        """Convert a legacy temperature using its saved unit, not the current configuration."""
        if self.device_class == NumberDeviceClass.TEMPERATURE and stored_unit is not None:
            return TemperatureConverter.convert(value, stored_unit, UnitOfTemperature.CELSIUS)
        return value

    @property
    def native_value(self) -> float | None:
        """Return the last successful write or the device state."""
        return self._fallback_value()

    def _fallback_value(self) -> float | None:
        """Return the value to show when Home Assistant has not written one."""
        return self._restored_value

    def _restore_client_value(self, value: float) -> None:
        """Restore a paired client value without writing to the device."""

    async def async_set_native_value(self, value: float) -> None:
        """Serialize writes and commit locally only after successful completion."""
        async with self._write_lock:
            try:
                await self._async_write_value(value)
            except HeaterSettingsUnknownError as ex:
                raise ServiceValidationError(HEATER_SETTINGS_UNKNOWN_MESSAGE) from ex
            except (ServiceValidationError, HomeAssistantError):
                raise
            except Exception as ex:
                raise HomeAssistantError(f"Failed to set {self.name}") from ex
            self._restored_value = value
            self.async_write_ha_state()

    async def _async_write_value(self, value: float) -> None:
        """Send one value to the device."""
        raise NotImplementedError


class ChihirosHeaterTemperatureNumber(ChihirosHeaterNumber):
    """Shared target temperature; writing it selects manual mode."""

    _attr_native_min_value = SCENE_MIN_TEMPERATURE_C
    _attr_native_max_value = SCENE_MAX_TEMPERATURE_C
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = NumberDeviceClass.TEMPERATURE

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the target temperature number."""
        super().__init__(data, "heater_temperature", "heater_temperature")

    @property
    def native_max_value(self) -> float:
        """Follow the vendor app ceiling (protector temperature minus 2 °C)."""
        return max_heater_target_temperature(self._client.protector_temperature_celsius)

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        """Mark values recorded after paired-setting provenance was introduced."""
        return {"heater_setting_known": self._client.setting_temperature_celsius is not None}

    def _fallback_value(self) -> float | None:
        """Return the client's tracked target temperature, never a measurement."""
        return self._client.setting_temperature_celsius

    def _restore_client_value(self, value: float) -> None:
        """Restore the shared target temperature only when no live value exists."""
        if self._client.setting_temperature_celsius is None:
            self._client.restore_setting_temperature(value)
            self.coordinator.async_update_listeners()

    async def _async_write_value(self, value: float) -> None:
        """Set the target temperature (the client switches to manual mode)."""
        async with self.coordinator.async_mode_command(MODE_MANUAL):
            validate_heater_target_against_protector(self._client.protector_temperature_celsius, value)
            await self._client.set_temperature(value)
        self.coordinator.async_update_listeners()


class ChihirosHeaterPowerNumber(ChihirosHeaterNumber):
    """Configured heating power; writing it selects manual mode."""

    _attr_native_min_value = 0
    _attr_native_max_value = HEATER_MAX_POWER_WATTS
    _attr_native_step = HEATER_POWER_STEP_WATTS
    _attr_native_unit_of_measurement = "W"
    _notification_types = (HeaterPowerNotification,)

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the power number."""
        super().__init__(data, "heater_power", "heater_power")
        self._last_written_state: tuple[bool, int | None] | None = None

    @callback
    def async_write_ha_state(self) -> None:
        """Track the last published power state across local writes and readbacks."""
        self._last_written_state = (self.available, self._client.power_watts)
        super().async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Skip state writes for repeated identical heater power notifications."""
        notification = self.coordinator.active_notification
        if notification is not None:
            if not isinstance(notification, HeaterPowerNotification):
                return
            if (self.available, self._client.power_watts) == self._last_written_state:
                return
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        """Mark values recorded after paired-setting provenance was introduced."""
        return {"heater_setting_known": self._client.power_watts is not None}

    def _fallback_value(self) -> float | None:
        """Return the client's ordered write/readback state, not an old coordinator snapshot."""
        power = self._client.power_watts
        return float(power) if power is not None else None

    def _restore_client_value(self, value: float) -> None:
        """Restore shared power only if no live value or readback exists."""
        if self._client.power_watts is None and self._client.last_heater_power_notification is None:
            self._client.restore_power(int(value))

    async def _async_write_value(self, value: float) -> None:
        """Set the manual power (the client switches to manual mode)."""
        async with self.coordinator.async_mode_command(MODE_MANUAL):
            await self._client.set_power(int(value))


class ChihirosHeaterProtectorNumber(ChihirosHeaterNumber):
    """Overheat protection temperature."""

    _attr_assumed_state = True
    _attr_native_min_value = SCENE_MIN_TEMPERATURE_C + HEATER_PROTECTOR_GAP_C
    _attr_native_max_value = HEATER_PROTECTOR_MAX_TEMPERATURE_C
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the protection temperature number."""
        super().__init__(data, "heater_protector_temperature", "heater_protection_temperature")
        self._schedule = data.heater_schedule

    async def async_added_to_hass(self) -> None:
        """Track saved scenes so the dynamic minimum stays in sync."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._schedule.signal, self.async_write_ha_state))

    @property
    def native_min_value(self) -> float:
        """Follow the vendor app floor (highest target/scene temperature plus 2 °C)."""
        return min_heater_protector_temperature(self._client.setting_temperature_celsius, self._schedule.saved_scenes)

    async def _async_restore_native_value(self) -> float | None:
        """Older snapshots marked the invented 37 °C default as known."""
        extra = await self.async_get_last_extra_data()
        if extra is None or extra.as_dict().get("protection_confirmed") is not True:
            return None
        return await super()._async_restore_native_value()

    def _restore_client_value(self, value: float) -> None:
        """Restore the tracked protection temperature without writing to the device."""
        if self._client.protector_temperature_celsius is None:
            self._client.restore_protector_temperature(value)
            self.coordinator.async_update_listeners()

    def _fallback_value(self) -> float | None:
        """Return the latest confirmed protection temperature."""
        return self._client.protector_temperature_celsius

    async def _async_write_value(self, value: float) -> None:
        """Set the overheat protection temperature."""
        wrote = False
        try:
            async with self.coordinator.async_device_command():
                minimum = min_heater_protector_temperature(
                    self._client.setting_temperature_celsius, self._schedule.saved_scenes
                )
                if value < minimum:
                    raise ServiceValidationError(f"Heater protection temperature must be at least {minimum:.1f} °C")
                await self._client.set_protector_temperature(value)
                wrote = True
                self._schedule.protector_temperature = self._client.protector_temperature_celsius
                self._schedule.async_save()
                try:
                    await self._schedule.async_flush()
                except WriteError as ex:
                    raise HomeAssistantError(
                        f"Heater protection temperature set to {value:.1f} °C, but saving failed: {ex}"
                    ) from ex
        finally:
            if wrote:
                self.coordinator.async_update_listeners()


class ChihirosHeaterCalibrationNumber(ChihirosHeaterNumber):
    """Reference temperature used to calibrate the heater's sensor.

    Writing a value tells the device that its sensor should currently read
    exactly that temperature; the value is therefore a record of the last
    calibration, not a device state that is read back.
    """

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:thermometer-check"

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the calibration number."""
        super().__init__(data, "heater_calibration_temperature", "heater_calibration_temperature")

    async def _async_write_value(self, value: float) -> None:
        """Calibrate the sensor against the measured reference temperature."""
        async with self.coordinator.async_device_command():
            await self._client.calibrate(value)


class ChihirosHeaterOptimisticSwitch(ChihirosHeaterEntity, SwitchEntity, RestoreEntity):
    """Base for the heater's write-only switches.

    Restore the last command or display an off toggle without writing a default.
    """

    _unique_id_suffix = ""
    _translation_key = ""

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the heater switch."""
        super().__init__(data, self._unique_id_suffix, self._translation_key)
        self._tracked_state = False

    async def async_added_to_hass(self) -> None:
        """Restore the last known state."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) and last_state.state in (STATE_ON, STATE_OFF):
            self._tracked_state = last_state.state == STATE_ON

    @property
    def is_on(self) -> bool | None:
        """Return the locally tracked switch state."""
        return self._tracked_state

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the setting on the device."""
        await self._async_apply(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the setting on the device."""
        await self._async_apply(False)

    async def _async_apply(self, enabled: bool) -> None:
        """Send the switch state and update the optimistic state."""
        try:
            async with self.coordinator.async_device_command():
                await self._async_write(enabled)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set {self.name}") from ex
        self._tracked_state = enabled
        self.async_write_ha_state()

    async def _async_write(self, enabled: bool) -> None:
        """Send one switch state to the device."""
        raise NotImplementedError


class ChihirosHeaterAutomaticPowerSwitch(ChihirosHeaterOptimisticSwitch):
    """Enable automatic power escalation, independently of the selected mode."""

    _unique_id_suffix = "heater_auto_heating"
    _translation_key = "heater_automatic_power"
    _attr_entity_category = EntityCategory.CONFIG

    async def _async_write(self, enabled: bool) -> None:
        """Enable or disable automatic power escalation."""
        await self._client.set_automatic_power(enabled)


class ChihirosHeaterBacklightSwitch(ChihirosHeaterOptimisticSwitch):
    """Switch the heater's display backlight on or off."""

    _unique_id_suffix = "heater_backlight"
    _translation_key = "heater_backlight"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the backlight switch with its schedule store."""
        super().__init__(data)
        self._schedule = data.heater_schedule

    async def async_added_to_hass(self) -> None:
        """Restore the saved backlight schedule or last on/off state without BLE writes."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._schedule.signal, self.async_write_ha_state))
        if self._schedule.backlight_schedule is not None:
            self._client.restore_backlight_schedule(self._schedule.backlight_schedule)

    @property
    def is_on(self) -> bool | None:
        """Return unknown while a backlight schedule controls the display."""
        if self._client.backlight is None:
            return None
        return super().is_on

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the persisted backlight schedule, if any."""
        return {"backlight_schedule": self._schedule.saved_backlight_schedule()}

    async def _async_write(self, enabled: bool) -> None:
        """Turn the display backlight on or off and clear any active schedule."""
        await self._client.set_backlight(enabled)
        self._tracked_state = enabled
        self.async_write_ha_state()
        if self._schedule.backlight_schedule is not None:
            self._schedule.backlight_schedule = None
            self._schedule.async_save()
            await self._schedule.async_flush()


class ChihirosHeaterModeSelect(ChihirosHeaterEntity, SelectEntity):
    """Select manual mode or the stored automatic schedule without changing it."""

    _attr_assumed_state = True
    _attr_options = list(MODES)

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the mode select."""
        super().__init__(data, "heater_mode", "heater_mode")
        self._schedule = data.heater_schedule

    async def async_added_to_hass(self) -> None:
        """Track saved heater schedule updates published on this entity."""
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, self._schedule.signal, self.async_write_ha_state))

    @property
    def current_option(self) -> str | None:
        """Return the last commanded mode."""
        return self.coordinator.commanded_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the last daily program sent by Home Assistant."""
        return {"saved_heater_schedule": self._schedule.saved_program()}

    async def async_select_option(self, option: str) -> None:
        """Select a mode without rewriting scenes or shared setpoints."""
        try:
            async with self.coordinator.async_mode_command(option):
                if option == MODE_AUTO:
                    await self._client.set_auto_mode()
                else:
                    await self._client.set_manual_mode()
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set {self.name}") from ex


class ChihirosHeaterTemperatureUnitSelect(ChihirosHeaterEntity, SelectEntity, RestoreEntity):
    """Unit the heater's own display shows.

    Home Assistant converts temperatures to the unit system configured for the
    instance, so this setting only changes what the device itself displays.
    """

    _attr_assumed_state = True
    _attr_options = [UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT]
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the temperature unit select."""
        super().__init__(data, "heater_temperature_unit", "heater_temperature_unit")

    async def async_added_to_hass(self) -> None:
        """Restore the last known display unit."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) and last_state.state in self._attr_options:
            self._attr_current_option = last_state.state

    async def async_select_option(self, option: str) -> None:
        """Set the display unit."""
        try:
            async with self.coordinator.async_device_command():
                await self._client.set_temperature_unit(celsius=option == UnitOfTemperature.CELSIUS)
        except Exception as ex:
            raise HomeAssistantError(f"Failed to set {self.name}") from ex
        self._attr_current_option = option
        self.async_write_ha_state()


class ChihirosHeaterResetWorkTimeButton(ChihirosHeaterEntity, ButtonEntity):
    """Zero the heater's runtime counter after the heating tube is cleaned."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the runtime reset button."""
        super().__init__(data, "heater_reset_work_time", "heater_reset_runtime")

    async def async_press(self) -> None:
        """Reset the runtime counter."""
        try:
            async with self.coordinator.async_device_command():
                await self._client.reset_work_time()
        except Exception as ex:
            raise HomeAssistantError(f"Failed to reset {self.name}") from ex


class ChihirosHeaterAlarmSensor(ChihirosHeaterEntity, SensorEntity):
    """Active alarms reported by the heater's status frame.

    The state lists the active alarm names; the raw bitfield and its labels
    are exposed as attributes so automations can react to individual bits.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:alert-outline"
    _notification_types = (HeaterStatusNotification,)

    def __init__(self, data: HeaterChihirosData) -> None:
        """Initialize the alarm sensor."""
        super().__init__(data, "heater_alarms", "heater_alarms")
        self._last_alarm_state: tuple[bool, Any] | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Skip state writes when alarm state is unchanged."""
        notification = self.coordinator.active_notification
        if notification is not None and not isinstance(notification, HeaterStatusNotification):
            return
        state = (self.available, self.coordinator.data.get(ATTR_HEATER_ALARM_BITS))
        if state == self._last_alarm_state:
            return
        self._last_alarm_state = state
        self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        """Return the active alarm names, or ``ok`` when the device reported none."""
        alarms = self.coordinator.data.get(ATTR_HEATER_ALARMS)
        if alarms is None:
            return None
        return ", ".join(alarms) if alarms else "ok"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the raw alarm bitfield and the bit labels."""
        alarm_bits = self.coordinator.data.get(ATTR_HEATER_ALARM_BITS)
        if alarm_bits is None:
            return None
        return {"alarm_bits": alarm_bits, "alarms": list(self.coordinator.data.get(ATTR_HEATER_ALARMS, ()))}
