"""Home Assistant dosing service."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import entity_registry as er
from homeassistant.util.file import WriteError

from .const import DOMAIN
from .entity import chihiros_unique_id
from .lib.chihiros_led_control.protocol.dosing import (
    DOSING_CHANNEL_MAX,
    MANUAL_DOSE_VOLUME_MAX_ML,
    MANUAL_DOSE_VOLUME_MIN_ML,
)
from .models import DosingChihirosData
from .service_utils import DEVICE_SELECTOR_SCHEMA, finite_float, pump_channel, resolve_service_device

_LOGGER = logging.getLogger(__name__)

SERVICE_DOSE_ML = "dose_ml"
ATTR_ML = "ml"
ATTR_PUMP = "pump"


class DosePersistenceError(HomeAssistantError):
    """The physical dose succeeded but its local accounting could not be saved."""


DOSE_ML_SCHEMA = vol.Schema(
    {
        **DEVICE_SELECTOR_SCHEMA,
        vol.Required(ATTR_PUMP): vol.All(pump_channel, vol.Range(min=1, max=DOSING_CHANNEL_MAX)),
        vol.Required(ATTR_ML): vol.All(
            finite_float, vol.Range(min=MANUAL_DOSE_VOLUME_MIN_ML, max=MANUAL_DOSE_VOLUME_MAX_ML)
        ),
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


async def async_require_pump_channel_control(
    call: ServiceCall, data: DosingChihirosData, channel: int, *, platform: str, part: str
) -> None:
    """Apply the corresponding entity's control permission to a direct pump action."""
    if (user_id := call.context.user_id) is None:
        return
    user = await call.hass.auth.async_get_user(user_id)
    if user is None:
        raise UnknownUser(context=call.context, permission=POLICY_CONTROL, user_id=user_id)
    if user.is_admin:
        return
    unique_id = chihiros_unique_id(data.coordinator.address, f"dosing_pump_{channel + 1}_{part}")
    entity_id = er.async_get(call.hass).async_get_entity_id(platform, DOMAIN, unique_id)
    if entity_id is None or not user.permissions.check_entity(entity_id, POLICY_CONTROL):
        raise Unauthorized(context=call.context, permission=POLICY_CONTROL, user_id=user_id)


def async_register_dosing_service(hass: HomeAssistant) -> None:
    """Register the manual dosing service for configured pumps."""
    if hass.services.has_service(DOMAIN, SERVICE_DOSE_ML):
        return

    async def async_dose_ml(call: ServiceCall) -> None:
        data, pump_idx = _dosing_target(hass, call)
        await async_require_pump_channel_control(call, data, pump_idx, platform="button", part="dose")
        await async_trigger_dose_ml(hass, data, pump_idx, float(call.data[ATTR_ML]))

    hass.services.async_register(DOMAIN, SERVICE_DOSE_ML, async_dose_ml, schema=DOSE_ML_SCHEMA)


def async_remove_dosing_service(hass: HomeAssistant) -> None:
    """Remove the dosing service if registered."""
    if hass.services.has_service(DOMAIN, SERVICE_DOSE_ML):
        hass.services.async_remove(DOMAIN, SERVICE_DOSE_ML)


async def async_trigger_dose_ml(
    hass: HomeAssistant,
    chihiros_data: DosingChihirosData,
    pump_idx: int,
    volume_ml: float,
    *,
    extra: bool = False,
) -> None:
    """Trigger a manual dose, then update local totals and broadcast to slaves."""
    manual_dose_frame = await chihiros_data.device.dose_ml(pump_idx, volume_ml, extra=extra)
    volume_ml = ((manual_dose_frame[-3] << 8) | manual_dose_frame[-2]) / 10
    storage_error: WriteError | None = None
    try:
        await chihiros_data.dosing_totals.async_add_dose(pump_idx, volume_ml)
    except Exception as ex:  # noqa: BLE001 — the physical dose already succeeded
        if isinstance(ex, WriteError):
            storage_error = ex
        _LOGGER.error(
            "Dose of %.1f mL on %s succeeded, but recording its local totals failed: %s",
            volume_ml,
            chihiros_data.device.name,
            ex,
        )
    finally:
        chihiros_data.coordinator.async_update_listeners()

    from .master_slave_services import async_broadcast_frame_to_linked_stirrers

    try:
        await async_broadcast_frame_to_linked_stirrers(
            hass, chihiros_data, manual_dose_frame, "manual dose", channel=pump_idx
        )
    except Exception as ex:  # noqa: BLE001 — the physical dose already succeeded
        _LOGGER.warning(
            "Dose of %.1f mL on %s succeeded, but broadcasting to linked stirrers failed: %s",
            volume_ml,
            chihiros_data.device.name,
            ex,
        )
    if storage_error is not None:
        raise DosePersistenceError(
            f"Dose succeeded, but recording local totals failed: {storage_error}"
        ) from storage_error
