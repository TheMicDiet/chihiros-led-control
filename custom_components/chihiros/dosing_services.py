"""Home Assistant dosing service."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .container import CONTAINER_MAX_ML
from .models import DosingChihirosData
from .service_utils import DEVICE_SELECTOR_SCHEMA, resolve_service_device
from .vendor.chihiros_led_control.protocol.dosing import MANUAL_DOSE_VOLUME_MAX_ML, MANUAL_DOSE_VOLUME_MIN_ML

_LOGGER = logging.getLogger(__name__)

SERVICE_DOSE_ML = "dose_ml"
SERVICE_SET_CONTAINER_REMAINING = "set_container_remaining"
ATTR_ML = "ml"
ATTR_PUMP = "pump"

DOSE_ML_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_PUMP): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
        vol.Required(ATTR_ML): vol.All(
            vol.Coerce(float), vol.Range(min=MANUAL_DOSE_VOLUME_MIN_ML, max=MANUAL_DOSE_VOLUME_MAX_ML)
        ),
    }
)


def _whole_pump_number(value: float) -> int:
    """Reject fractional pump identifiers rather than truncating them."""
    if not value.is_integer():
        raise vol.Invalid("Pump number must be a whole number")
    return int(value)


SET_CONTAINER_REMAINING_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_PUMP): vol.All(vol.Coerce(float), vol.Range(min=1, max=8), _whole_pump_number),
        vol.Required(ATTR_ML): vol.All(vol.Coerce(float), vol.Range(min=0, max=CONTAINER_MAX_ML)),
    }
)


def _dosing_target(hass: HomeAssistant, call: ServiceCall) -> tuple[DosingChihirosData, int]:
    """Resolve the target pump entry and validate the one-based pump number."""
    data = resolve_service_device(hass, call.data)
    if not isinstance(data, DosingChihirosData):
        raise HomeAssistantError(f"{data.device.name} is not a dosing pump")
    pump_idx = int(call.data[ATTR_PUMP]) - 1
    if pump_idx >= data.dosing_totals.pump_count:
        raise HomeAssistantError(f"{data.device.name} has {data.dosing_totals.pump_count} pumps")
    return data, pump_idx


def async_register_dosing_service(hass: HomeAssistant) -> None:
    """Register the manual dosing service for configured pumps."""
    if hass.services.has_service(DOMAIN, SERVICE_DOSE_ML):
        return

    async def async_dose_ml(call: ServiceCall) -> None:
        data, pump_idx = _dosing_target(hass, call)
        await async_trigger_dose_ml(hass, data, pump_idx, float(call.data[ATTR_ML]))

    async def async_set_container_remaining(call: ServiceCall) -> None:
        data, pump_idx = _dosing_target(hass, call)
        if data.containers is None:
            raise HomeAssistantError(f"{data.device.name} does not track container levels")
        await data.containers.async_set_remaining(pump_idx, float(call.data[ATTR_ML]))
        data.coordinator.async_update_listeners()

    hass.services.async_register(DOMAIN, SERVICE_DOSE_ML, async_dose_ml, schema=DOSE_ML_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_CONTAINER_REMAINING,
        async_set_container_remaining,
        schema=SET_CONTAINER_REMAINING_SCHEMA,
    )


def async_remove_dosing_service(hass: HomeAssistant) -> None:
    """Remove the dosing service if registered."""
    for service in (SERVICE_DOSE_ML, SERVICE_SET_CONTAINER_REMAINING):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)


async def async_trigger_dose_ml(
    hass: HomeAssistant,
    chihiros_data: DosingChihirosData,
    pump_idx: int,
    volume_ml: float,
    *,
    extra: bool = True,
) -> None:
    """Trigger a manual dose, then update local totals and broadcast to slaves."""
    manual_dose_frame = await chihiros_data.device.dose_ml(pump_idx, volume_ml, extra=extra)
    try:
        containers = chihiros_data.containers
        estimate_container = containers is not None and containers.uses_estimate(pump_idx, dt_util.utcnow())
        await chihiros_data.dosing_totals.async_add_dose(pump_idx, volume_ml, estimate_container=estimate_container)
        if estimate_container:
            chihiros_data.coordinator.async_update_listeners()
    except Exception as ex:  # noqa: BLE001 — the physical dose already succeeded
        _LOGGER.error(
            "Dose of %.1f mL on %s succeeded, but recording its local totals failed: %s",
            volume_ml,
            chihiros_data.device.name,
            ex,
        )

    from .master_slave_services import async_broadcast_frame_to_linked_stirrers

    try:
        await async_broadcast_frame_to_linked_stirrers(
            hass, chihiros_data.device.address, manual_dose_frame, "manual dose"
        )
    except Exception as ex:  # noqa: BLE001 — the physical dose already succeeded
        _LOGGER.warning(
            "Dose of %.1f mL on %s succeeded, but broadcasting to linked stirrers failed: %s",
            volume_ml,
            chihiros_data.device.name,
            ex,
        )
