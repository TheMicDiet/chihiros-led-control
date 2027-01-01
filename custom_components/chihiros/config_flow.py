"""Config flow for chihiros integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector

from .co2_linking import (
    async_set_co2_master,
    co2_linked_card_state,
    find_light_data_by_address,
)
from .const import (
    CONF_CO2_DELAY_MINUTES,
    CONF_CO2_MASTER_ADDRESS,
    CONF_MASTER_ADDRESS,
    CONF_PERIODIC_SYNC,
    CONF_PERIODIC_SYNC_DAILY,
    CONF_PERIODIC_SYNC_MIN_OUTAGE_MINUTES,
    CONF_PERIODIC_SYNC_ON_OUTAGE,
    CONF_PERIODIC_SYNC_ON_STARTUP,
    CONF_PERIODIC_SYNC_TIME,
    DOMAIN,
    PERIODIC_SYNC_FLASH_OPTIONS,
    PERIODIC_SYNC_MIN_OUTAGE_RANGE,
    PERIODIC_SYNC_VOLATILE_OPTIONS,
)
from .discovery import ChihirosDiscovery
from .dosing import CONF_PUMP_COUNT, PUMP_COUNT, is_dosing_capable, normalize_pump_count, pump_count_options
from .fake import FakeChihirosDeviceInfo, iter_enabled_fake_devices
from .lib.chihiros_led_control import create_device, needs_device_type
from .lib.chihiros_led_control.factory import is_known_unsupported_device
from .master_slave_services import async_mirror_pump_to_stirrer, async_restore_standalone_stirrer
from .models import (
    Co2ChihirosData,
    DosingChihirosData,
    FanChihirosData,
    HeaterChihirosData,
    LedChihirosData,
    StirrerChihirosData,
)
from .periodic_sync import (
    PeriodicSyncConfig,
    entry_periodic_sync_config,
    normalize_periodic_sync,
    parse_min_outage_minutes,
    parse_periodic_sync_options,
    parse_sync_time,
    supports_reconnect_sync,
)
from .runtime import ChihirosClient
from .stirrer import (
    CONF_STIRRER_CHANNEL_COUNT,
    STIRRER_CHANNEL_COUNT_OPTIONS,
    STIRRER_CHANNEL_MAX,
    async_stop_retiring_channel,
    entry_stirrer_channel_count,
    is_stirrer_capable,
    normalize_stirrer_channel_count,
    set_stirrer_pre_run_entities_enabled,
)

_LOGGER = logging.getLogger(__name__)

# Sentinel select value for "no master pump linked" (addresses never look like this).
UNLINKED_MASTER = "none"


class ChihirosConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for chihiros."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> ChihirosOptionsFlow:
        """Return the options flow that changes the exposed channel count."""
        return ChihirosOptionsFlow()

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_device: ChihirosClient | FakeChihirosDeviceInfo | None = None
        self._discovered_devices: dict[str, ChihirosDiscovery] = {}
        self._entry_title: str | None = None
        self._entry_address: str | None = None

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        """Handle the bluetooth discovery step."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if is_known_unsupported_device(discovery_info.name):
            return self.async_abort(reason="not_supported")
        device = create_device(discovery_info.device)
        self._discovery_info = discovery_info
        self._discovered_device = device
        self._entry_title = device.name or discovery_info.name
        self._entry_address = discovery_info.address
        self.context["title_placeholders"] = {"name": self._entry_title}
        _LOGGER.debug("async_step_bluetooth - discovered device %r", discovery_info.name)
        if needs_device_type(discovery_info.name):
            return await self.async_step_fallback_config()
        if is_dosing_capable(device):
            return await self.async_step_dosing_config()
        if is_stirrer_capable(device):
            return await self.async_step_stirrer_config()

        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm discovery."""
        assert self._entry_title is not None
        assert self._entry_address is not None
        if user_input is not None:
            return self.async_create_entry(title=self._entry_title, data={CONF_ADDRESS: self._entry_address})

        self._set_confirm_only()
        return self.async_show_form(step_id="bluetooth_confirm", description_placeholders={"name": self._entry_title})

    async def async_step_dosing_config(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask user how many channels a dosing pump has."""
        assert self._entry_title is not None
        assert self._entry_address is not None
        options = pump_count_options(self._discovered_device)

        if user_input is not None:
            return self.async_create_entry(
                title=self._entry_title,
                data={
                    CONF_ADDRESS: self._entry_address,
                    CONF_PUMP_COUNT: normalize_pump_count(user_input[CONF_PUMP_COUNT], options),
                },
            )

        data_schema = vol.Schema(
            {vol.Required(CONF_PUMP_COUNT, default=PUMP_COUNT): vol.All(vol.Coerce(int), vol.In(options))}
        )
        return self.async_show_form(step_id="dosing_config", data_schema=data_schema, errors={})

    async def async_step_stirrer_config(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask user how many stir channels the magnetic stirrer should expose."""
        assert self._entry_title is not None
        assert self._entry_address is not None

        if user_input is not None:
            return self.async_create_entry(
                title=self._entry_title,
                data={
                    CONF_ADDRESS: self._entry_address,
                    CONF_STIRRER_CHANNEL_COUNT: normalize_stirrer_channel_count(user_input[CONF_STIRRER_CHANNEL_COUNT]),
                },
            )

        data_schema = vol.Schema(
            {
                vol.Required(CONF_STIRRER_CHANNEL_COUNT, default=STIRRER_CHANNEL_MAX): vol.All(
                    vol.Coerce(int), vol.In(STIRRER_CHANNEL_COUNT_OPTIONS)
                )
            }
        )
        return self.async_show_form(step_id="stirrer_config", data_schema=data_schema, errors={})

    async def async_step_fallback_config(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask user for device details when fallback device is detected."""
        assert self._discovered_device is not None
        assert self._discovery_info is not None
        discovery_info = self._discovery_info

        errors: dict[str, str] = {}
        if user_input is not None:
            # Create config entry including the address, chosen name and device type
            title = user_input.get(CONF_NAME) or self._discovered_device.name or discovery_info.name
            data = {
                CONF_ADDRESS: discovery_info.address,
                CONF_NAME: user_input.get(CONF_NAME, title),
                "device_type": user_input["device_type"],
            }
            return self.async_create_entry(title=title, data=data)

        # Default name to discovered name
        default_name = self._discovered_device.name or discovery_info.name
        data_schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=default_name): str,
                vol.Required("device_type", default="white"): vol.In(["white", "rgb", "wrgb"]),
            }
        )
        return self.async_show_form(step_id="fallback_config", data_schema=data_schema, errors=errors)

    async def _async_handle_fake_submission(self, discovery: ChihirosDiscovery) -> ConfigFlowResult:
        """Register a discovered fake device and continue its flow."""
        await self.async_set_unique_id(discovery.address, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        self._entry_title = discovery.name
        self._entry_address = discovery.address
        self._discovered_device = discovery.fake_info
        if discovery.fake_info and is_dosing_capable(discovery.fake_info.model):
            return await self.async_step_dosing_config()
        if discovery.fake_info and is_stirrer_capable(discovery.fake_info.model):
            return await self.async_step_stirrer_config()
        return self.async_create_entry(title=discovery.name, data=discovery.entry_data())

    async def _async_handle_bluetooth_submission(self, discovery: ChihirosDiscovery) -> ConfigFlowResult:
        """Register a discovered Bluetooth device and continue its flow."""
        discovery_info = discovery.bluetooth_info
        assert discovery_info is not None
        await self.async_set_unique_id(discovery_info.address, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        device = create_device(discovery_info.device)

        self._discovery_info = discovery_info
        self._discovered_device = device
        if needs_device_type(discovery_info.name):
            return await self.async_step_fallback_config()

        title = device.name or discovery.name
        self._entry_title = title
        self._entry_address = discovery_info.address
        if is_dosing_capable(device):
            return await self.async_step_dosing_config()
        if is_stirrer_capable(device):
            return await self.async_step_stirrer_config()
        return self.async_create_entry(title=title, data={CONF_ADDRESS: discovery_info.address})

    async def _async_handle_user_submission(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Continue the flow for the device the user picked."""
        address = user_input[CONF_ADDRESS]
        discovery = self._discovered_devices[address]
        if discovery.is_fake:
            return await self._async_handle_fake_submission(discovery)
        return await self._async_handle_bluetooth_submission(discovery)

    def _is_new_discovery(self, discovery: BluetoothServiceInfoBleak | None, current_addresses: set[str]) -> bool:
        """Return whether a Bluetooth service info should be offered in the picker."""
        return (
            discovery is not None
            and discovery.address not in current_addresses
            and discovery.address not in self._discovered_devices
            and not is_known_unsupported_device(discovery.name)
        )

    def _async_gather_bluetooth_discoveries(self) -> None:
        """Populate the picker from the active discovery info or the scanner cache."""
        if discovery := self._discovery_info:
            self._discovered_devices[discovery.address] = ChihirosDiscovery.from_bluetooth(discovery)
            return
        current_addresses = self._async_current_ids()
        for discovery in async_discovered_service_info(self.hass):
            if self._is_new_discovery(discovery, current_addresses):
                self._discovered_devices[discovery.address] = ChihirosDiscovery.from_bluetooth(discovery)

    def _async_gather_fake_discoveries(self) -> None:
        """Add enabled fake devices to the picker without overwriting entries."""
        current_addresses = self._async_current_ids()
        for fake_device in iter_enabled_fake_devices(current_addresses):
            fake_discovery = ChihirosDiscovery.from_fake(fake_device)
            self._discovered_devices.setdefault(fake_discovery.address, fake_discovery)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the user step to pick discovered device."""
        if user_input is not None:
            return await self._async_handle_user_submission(user_input)

        self._async_gather_bluetooth_discoveries()
        self._async_gather_fake_discoveries()

        if not self._discovered_devices:
            return self.async_abort(reason="no_devices_found")

        errors: dict[str, str] = {}
        data_schema = vol.Schema(
            {
                vol.Required(CONF_ADDRESS): vol.In(
                    {device.address: device.display_name() for device in self._discovered_devices.values()}
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=data_schema, errors=errors)


PERIODIC_SYNC_SECTION = "periodic_sync_settings"
CONF_PERIODIC_SYNC_TRIGGERS = "periodic_sync_triggers"
PERIODIC_SYNC_TRIGGER_DAILY = "daily"
PERIODIC_SYNC_TRIGGER_STARTUP = "startup"
PERIODIC_SYNC_TRIGGER_OUTAGE = "outage"
PERIODIC_SYNC_TRIGGER_OPTIONS = (
    PERIODIC_SYNC_TRIGGER_DAILY,
    PERIODIC_SYNC_TRIGGER_STARTUP,
    PERIODIC_SYNC_TRIGGER_OUTAGE,
)


def _triggers_from_config(config: PeriodicSyncConfig) -> list[str]:
    triggers: list[str] = []
    if config.daily:
        triggers.append(PERIODIC_SYNC_TRIGGER_DAILY)
    if config.on_startup:
        triggers.append(PERIODIC_SYNC_TRIGGER_STARTUP)
    if config.on_outage:
        triggers.append(PERIODIC_SYNC_TRIGGER_OUTAGE)
    return triggers


def _expand_sync_input(values: dict[str, Any]) -> dict[str, Any]:
    if CONF_PERIODIC_SYNC_TRIGGERS not in values:
        return values
    selected = set(values.get(CONF_PERIODIC_SYNC_TRIGGERS) or ())
    return {
        **values,
        CONF_PERIODIC_SYNC_DAILY: PERIODIC_SYNC_TRIGGER_DAILY in selected,
        CONF_PERIODIC_SYNC_ON_STARTUP: PERIODIC_SYNC_TRIGGER_STARTUP in selected,
        CONF_PERIODIC_SYNC_ON_OUTAGE: PERIODIC_SYNC_TRIGGER_OUTAGE in selected,
    }


def _periodic_sync_fields(config: PeriodicSyncConfig, *, allow_reconnect: bool) -> dict[Any, Any]:
    """Return compact schema fields for periodic sync mode, triggers, and timing."""
    options = PERIODIC_SYNC_VOLATILE_OPTIONS if allow_reconnect else PERIODIC_SYNC_FLASH_OPTIONS
    return {
        vol.Required(CONF_PERIODIC_SYNC, default=config.mode): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(options),
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key="periodic_sync",
            )
        ),
        vol.Optional(CONF_PERIODIC_SYNC_TRIGGERS, default=_triggers_from_config(config)): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=list(PERIODIC_SYNC_TRIGGER_OPTIONS),
                multiple=True,
                mode=selector.SelectSelectorMode.DROPDOWN,
                translation_key="periodic_sync_triggers",
            )
        ),
        vol.Optional(CONF_PERIODIC_SYNC_TIME, default=config.time_str): selector.TimeSelector(),
        vol.Optional(CONF_PERIODIC_SYNC_MIN_OUTAGE_MINUTES, default=config.min_outage_minutes): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=PERIODIC_SYNC_MIN_OUTAGE_RANGE[0],
                max=PERIODIC_SYNC_MIN_OUTAGE_RANGE[1],
                step=1,
                mode=selector.NumberSelectorMode.BOX,
                unit_of_measurement="min",
            )
        ),
    }


def _periodic_sync_section(config: PeriodicSyncConfig) -> Any:
    """Wrap clock-only periodic sync fields in a collapsed options section."""
    return section(vol.Schema(_periodic_sync_fields(config, allow_reconnect=False)), {"collapsed": True})


def _parse_sync_input(
    values: dict[str, Any], *, current: PeriodicSyncConfig, allow_reconnect: bool
) -> tuple[PeriodicSyncConfig | None, str | None]:
    """Parse periodic sync form values, returning either a config or an error key."""
    try:
        return (
            parse_periodic_sync_options(_expand_sync_input(values), current=current, allow_reconnect=allow_reconnect),
            None,
        )
    except ValueError as err:
        return None, str(err)


def _preview_sync_config(
    values: dict[str, Any], *, current: PeriodicSyncConfig, allow_reconnect: bool
) -> PeriodicSyncConfig:
    """Keep valid submitted sync fields when re-displaying a form with a validation error."""
    expanded = _expand_sync_input(values)
    try:
        sync_time = parse_sync_time(expanded.get(CONF_PERIODIC_SYNC_TIME, current.time_str))
    except ValueError:
        sync_time = current.time
    try:
        min_outage = parse_min_outage_minutes(
            expanded.get(CONF_PERIODIC_SYNC_MIN_OUTAGE_MINUTES, current.min_outage_minutes)
        )
    except ValueError:
        min_outage = current.min_outage_minutes
    return PeriodicSyncConfig(
        mode=normalize_periodic_sync(expanded.get(CONF_PERIODIC_SYNC, current.mode), allow_reconnect=allow_reconnect),
        daily=bool(expanded.get(CONF_PERIODIC_SYNC_DAILY, current.daily)),
        time=sync_time,
        on_startup=bool(expanded.get(CONF_PERIODIC_SYNC_ON_STARTUP, current.on_startup)),
        on_outage=bool(expanded.get(CONF_PERIODIC_SYNC_ON_OUTAGE, current.on_outage)),
        min_outage_minutes=min_outage,
    )


class ChihirosOptionsFlow(OptionsFlowWithReload):
    """Configure optional periodic sync, channel counts, and stirrer master link.

    The master link is stored on the stirrer's config entry data (the same
    ``master_address`` the ``chihiros.set_stirrer_master`` service writes), so
    both surfaces share one source of truth. Selecting a master here replays
    the pump's recorded programming immediately, best-effort.
    """

    @property
    def automatic_reload(self) -> bool:
        """Let LED entries reload via their update listener (avoids HA ValueError)."""
        return not self.config_entry.update_listeners

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the options for the configured device type."""
        data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if data is None:
            return self.async_abort(reason="not_loaded")
        if isinstance(data, Co2ChihirosData):
            if data.device.supports_linked_co2:
                return await self.async_step_co2_linked(user_input)
            return await self.async_step_periodic_sync(user_input)
        if isinstance(data, DosingChihirosData):
            return self._pump_count_step(data, user_input)
        if isinstance(data, StirrerChihirosData):
            return await self._async_stirrer_step(data, user_input)
        if isinstance(data, (LedChihirosData, HeaterChihirosData, FanChihirosData)):
            return await self.async_step_periodic_sync(user_input)
        return self.async_abort(reason="no_options")

    async def async_step_periodic_sync_clock(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure clock-only periodic sync for flash-backed devices."""
        return await self.async_step_periodic_sync(user_input)

    async def async_step_periodic_sync_clock_heater(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure clock-only periodic sync and status refresh for heaters."""
        return await self.async_step_periodic_sync(user_input)

    async def async_step_dosing(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure dosing pump channel count and clock-only periodic sync."""
        data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if not isinstance(data, DosingChihirosData):
            return self.async_abort(reason="not_loaded")
        return self._pump_count_step(data, user_input)

    async def async_step_stirrer(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure magnetic stirrer channel count, master link, and clock-only periodic sync."""
        data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if not isinstance(data, StirrerChihirosData):
            return self.async_abort(reason="not_loaded")
        return await self._async_stirrer_step(data, user_input)

    async def async_step_periodic_sync(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure optional periodic sync mode, triggers, and timing."""
        data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        allow_reconnect = data is not None and supports_reconnect_sync(data)
        current = entry_periodic_sync_config(self.config_entry, allow_reconnect=allow_reconnect)
        errors: dict[str, str] = {}
        if user_input is not None:
            parsed, error_key = _parse_sync_input(user_input, current=current, allow_reconnect=allow_reconnect)
            if parsed is not None:
                return self.async_create_entry(title="", data={**self.config_entry.options, **parsed.to_options()})
            assert error_key is not None
            errors = {"base": error_key}
            current = _preview_sync_config(user_input, current=current, allow_reconnect=allow_reconnect)
        if allow_reconnect:
            step_id = "periodic_sync"
        elif isinstance(data, HeaterChihirosData):
            step_id = "periodic_sync_clock_heater"
        else:
            step_id = "periodic_sync_clock"
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(_periodic_sync_fields(current, allow_reconnect=allow_reconnect)),
            errors=errors,
        )

    async def async_step_co2_linked(
        self,
        user_input: dict[str, Any] | None = None,
        *,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
        sync_config: PeriodicSyncConfig | None = None,
    ) -> ConfigFlowResult:
        """Configure master-light linking, delay offset, and clock-only sync for DYNCO2 / DYNSCO2."""
        data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if not isinstance(data, Co2ChihirosData):
            return self.async_abort(reason="not_loaded")
        if user_input is not None:
            return await self._async_save_co2_linked(data, user_input)
        choices = {UNLINKED_MASTER: "None (unlinked)"}
        for item in co2_linked_card_state(self.hass, self.config_entry, data)["available_lights"]:
            choices[item["address"]] = item["name"]
        current_master = str(self.config_entry.data.get(CONF_CO2_MASTER_ADDRESS) or UNLINKED_MASTER)
        if current_master != UNLINKED_MASTER and current_master not in choices:
            choices[current_master] = current_master
        current_delay = int(self.config_entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0)
        current_sync = sync_config or entry_periodic_sync_config(self.config_entry, allow_reconnect=False)
        return self.async_show_form(
            step_id="co2_linked",
            data_schema=vol.Schema(
                {
                    vol.Required("master_address", default=current_master): vol.In(choices),
                    vol.Required("delay_minutes", default=current_delay): vol.All(
                        vol.Coerce(int), vol.Range(min=-720, max=720)
                    ),
                    vol.Optional(PERIODIC_SYNC_SECTION): _periodic_sync_section(current_sync),
                }
            ),
            errors=errors or {},
            description_placeholders=description_placeholders,
        )

    async def _async_save_co2_linked(self, data: Co2ChihirosData, user_input: dict[str, Any]) -> ConfigFlowResult:
        current_sync = entry_periodic_sync_config(self.config_entry, allow_reconnect=False)
        sync_input = user_input.get(PERIODIC_SYNC_SECTION) or {}
        parsed_sync, error_key = _parse_sync_input(sync_input, current=current_sync, allow_reconnect=False)
        if parsed_sync is None:
            assert error_key is not None
            return await self.async_step_co2_linked(
                errors={"base": error_key},
                sync_config=_preview_sync_config(sync_input, current=current_sync, allow_reconnect=False),
            )
        master = str(user_input["master_address"])
        delay = int(user_input["delay_minutes"])
        current_master = str(self.config_entry.data.get(CONF_CO2_MASTER_ADDRESS) or UNLINKED_MASTER)
        current_delay = int(self.config_entry.data.get(CONF_CO2_DELAY_MINUTES, 0) or 0)
        link_changed = master.upper() != current_master.upper() or (
            master != UNLINKED_MASTER and delay != current_delay
        )
        needs_unlink_recovery = master == UNLINKED_MASTER and (
            data.co2_schedule.recoverable_scenes or data.co2_schedule.synced_manual_on
        )
        if link_changed or needs_unlink_recovery:
            try:
                if master == UNLINKED_MASTER:
                    await async_set_co2_master(self.hass, self.config_entry, data, None, delay=0)
                elif (light := find_light_data_by_address(self.hass, master)) is not None:
                    await async_set_co2_master(self.hass, self.config_entry, data, light, delay=delay, sync_now=True)
                else:
                    raise HomeAssistantError("Master light is not loaded")
            except HomeAssistantError as err:
                return await self.async_step_co2_linked(
                    errors={"base": "schedule_error"},
                    description_placeholders={"error": str(err)},
                    sync_config=parsed_sync,
                )
        options = {**self.config_entry.options, **parsed_sync.to_options()}
        return self.async_create_entry(title="", data=options)

    def _pump_count_step(self, data: DosingChihirosData, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        """Handle the dosing-pump channel-count and clock-only periodic sync form.

        The frontend reliably preselects the current value only for string options.
        """
        current_sync = entry_periodic_sync_config(self.config_entry, allow_reconnect=False)
        errors: dict[str, str] = {}
        if user_input is not None:
            sync_input = user_input.get(PERIODIC_SYNC_SECTION) or {}
            parsed_sync, error_key = _parse_sync_input(sync_input, current=current_sync, allow_reconnect=False)
            if parsed_sync is not None:
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_PUMP_COUNT: int(user_input[CONF_PUMP_COUNT]),
                        **parsed_sync.to_options(),
                    },
                )
            assert error_key is not None
            errors = {"base": error_key}
            current_sync = _preview_sync_config(sync_input, current=current_sync, allow_reconnect=False)
        options = pump_count_options(data.device)
        data_schema = vol.Schema(
            {
                vol.Required(CONF_PUMP_COUNT, default=str(data.dosing_totals.pump_count)): vol.All(
                    vol.Coerce(str), vol.In({str(option): str(option) for option in options})
                ),
                vol.Optional(PERIODIC_SYNC_SECTION): _periodic_sync_section(current_sync),
            }
        )
        return self.async_show_form(step_id="dosing", data_schema=data_schema, errors=errors)

    async def _async_stirrer_step(
        self, data: StirrerChihirosData, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Handle the stirrer channel-count + master-pump + clock-only sync form."""
        if user_input is not None:
            return await self._async_apply_stirrer_options(user_input, data)
        return self._async_stirrer_form()

    async def _async_apply_stirrer_options(
        self, user_input: dict[str, Any], data: StirrerChihirosData
    ) -> ConfigFlowResult:
        """Persist the selected master link and mirror the pump programming.

        An omitted ``master_address`` field leaves the persisted link untouched
        instead of unlinking it (the select normally submits its default, but a
        partial/automation-driven submission must not drop the link).
        """
        current_sync = entry_periodic_sync_config(self.config_entry, allow_reconnect=False)
        sync_input = user_input.get(PERIODIC_SYNC_SECTION) or {}
        parsed_sync, error_key = _parse_sync_input(sync_input, current=current_sync, allow_reconnect=False)
        if parsed_sync is None:
            assert error_key is not None
            return self._async_stirrer_form(
                error_key=error_key,
                sync_config=_preview_sync_config(sync_input, current=current_sync, allow_reconnect=False),
            )
        selected = user_input.get(CONF_MASTER_ADDRESS, self.config_entry.data.get(CONF_MASTER_ADDRESS))
        master = None if selected in (None, "", UNLINKED_MASTER) else selected
        selected_channel_count = int(user_input[CONF_STIRRER_CHANNEL_COUNT])
        async with data.dosing_programming.channel_lock(-1):
            old_count = data.mirror_channel_count
            if old_count is None:
                old_count = len(data.stirrer_states)
            old_master = self.config_entry.data.get(CONF_MASTER_ADDRESS)
            master_changed = (master or "").upper() != str(old_master or "").upper()
            count_changed = selected_channel_count != old_count
            if master_changed or count_changed:
                if selected_channel_count < old_count:
                    data.retiring_channel_count = selected_channel_count
                try:
                    if master is not None:
                        await self._async_mirror_new_master(
                            master, data, channel_count=selected_channel_count, clear_count=old_count
                        )
                    elif old_master:
                        await async_restore_standalone_stirrer(
                            data, selected_channel_count, self._find_master(str(old_master))
                        )
                    elif selected_channel_count < old_count:
                        await self._async_clear_retired_stirrer_channels(data, selected_channel_count, old_count)
                except BaseException as err:
                    data.retiring_channel_count = None
                    if not isinstance(err, Exception):
                        raise
                    return self._async_stirrer_form(error=str(err), sync_config=parsed_sync)
                self._update_master_link(master)
                data.mirror_channel_count = selected_channel_count
                data.coordinator.async_update_listeners()
                set_stirrer_pre_run_entities_enabled(
                    self.hass, data.device.address, selected_channel_count, enabled=True
                )
        options = {
            **self.config_entry.options,
            CONF_STIRRER_CHANNEL_COUNT: selected_channel_count,
            **parsed_sync.to_options(),
        }
        return self.async_create_entry(title="", data=options)

    def _async_stirrer_form(
        self,
        *,
        error: str | None = None,
        error_key: str | None = None,
        sync_config: PeriodicSyncConfig | None = None,
    ) -> ConfigFlowResult:
        """Render the stirrer options form (channel count + master pump + periodic sync)."""
        entry = self.config_entry
        current_count = entry_stirrer_channel_count(entry)
        current_master = str(entry.data.get(CONF_MASTER_ADDRESS, "")) or UNLINKED_MASTER
        current_sync = sync_config or entry_periodic_sync_config(entry, allow_reconnect=False)
        data_schema = vol.Schema(
            {
                vol.Required(CONF_STIRRER_CHANNEL_COUNT, default=str(current_count)): vol.All(
                    vol.Coerce(str), vol.In({str(option): str(option) for option in STIRRER_CHANNEL_COUNT_OPTIONS})
                ),
                vol.Optional(CONF_MASTER_ADDRESS, default=current_master): vol.In(
                    self._master_select_options(current_master)
                ),
                vol.Optional(PERIODIC_SYNC_SECTION): _periodic_sync_section(current_sync),
            }
        )
        if error_key is not None:
            errors = {"base": error_key}
        elif error is not None:
            errors = {"base": "schedule_error"}
        else:
            errors = {}
        return self.async_show_form(
            step_id="stirrer",
            data_schema=data_schema,
            errors=errors,
            description_placeholders={"error": error} if error else None,
        )

    def _master_select_options(self, current_master: str) -> dict[str, str]:
        """Return the selectable master pumps as ``{address: label}`` plus unlink."""
        options = {UNLINKED_MASTER: "None (unlinked)"}
        for entry_id, candidate in self.hass.data.get(DOMAIN, {}).items():
            if entry_id == self.config_entry.entry_id or not isinstance(candidate, DosingChihirosData):
                continue
            options[candidate.device.address] = f"{candidate.title} ({candidate.device.address})"
        if current_master != UNLINKED_MASTER and current_master not in options:
            options[current_master] = f"{current_master} (not loaded)"
        return options

    def _update_master_link(self, master: str | None) -> None:
        """Write or clear the persisted master address on the stirrer entry."""
        entry = self.config_entry
        if master is None:
            new_data = {key: value for key, value in entry.data.items() if key != CONF_MASTER_ADDRESS}
        else:
            new_data = {**entry.data, CONF_MASTER_ADDRESS: master}
        self.hass.config_entries.async_update_entry(entry, data=new_data)

    async def _async_mirror_new_master(
        self,
        master_address: str,
        stirrer_data: StirrerChihirosData,
        *,
        channel_count: int,
        clear_count: int,
    ) -> None:
        """Never hide retired channels before the stirrer has cleared their timers."""
        shrinking = channel_count < clear_count
        master_data = self._find_master(master_address)
        if master_data is None:
            if shrinking:
                raise HomeAssistantError(f"Cannot clear retired stirrer channels: pump {master_address} is not loaded")
            return
        try:
            await async_mirror_pump_to_stirrer(
                master_data, stirrer_data, channel_count=channel_count, clear_count=clear_count, allow_empty=True
            )
        except Exception as ex:  # noqa: BLE001 — linking without a reduction remains best effort
            if shrinking:
                raise
            _LOGGER.warning(
                "Linking %r to %r, but replaying the pump programming failed: %s",
                stirrer_data.device.name,
                master_data.device.name,
                ex,
            )

    async def _async_clear_retired_stirrer_channels(
        self, stirrer_data: StirrerChihirosData, new_count: int, old_count: int
    ) -> None:
        """Stop and reset standalone stirrer channels before removing their controls."""
        for channel in range(new_count, old_count):
            async with stirrer_data.dosing_programming.channel_lock(channel):
                await async_stop_retiring_channel(stirrer_data, channel)
                await stirrer_data.device.reset_channel(channel)
                await stirrer_data.dosing_programming.async_clear_channel(channel)

    def _find_master(self, master_address: str) -> DosingChihirosData | None:
        """Return the loaded device data for a master address, if any."""
        target = master_address.upper()
        for candidate in self.hass.data.get(DOMAIN, {}).values():
            if isinstance(candidate, DosingChihirosData) and candidate.device.address.upper() == target:
                return candidate
        return None
