"""Regression journeys for platform availability and device-specific sensors."""

from __future__ import annotations

import pytest

pytest.importorskip("homeassistant")

from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from test_ha_boundary import (  # noqa: E402
    DOMAIN,
    PUMP,
    STIRRER,
    _add_device,
    _entity,
    _pump,
)
from test_ha_boundary import ha as ha
from test_ha_boundary import proxy as proxy

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_dose_button_follows_bluetooth_availability(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The manual-dose action goes unavailable and returns with the pump."""
    ble = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    button = _entity(ha, entry, "button", "dosing_pump_1_dose")
    assert not ha.states.is_state(button, "unavailable")

    proxy.expire(PUMP, "DYDOSE-test")
    await ha.async_block_till_done()
    assert ha.states.is_state(button, "unavailable")

    proxy.advertise(PUMP, "DYDOSE-test", ble)
    await ha.async_block_till_done()
    assert not ha.states.is_state(button, "unavailable")


async def test_stirrer_removes_legacy_led_sensors_without_status_query(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Stirrers do not request or retain LED firmware and schedule snapshots."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    registry = er.async_get(ha)
    for suffix in ("firmware_version", "schedule_points"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{STIRRER}_{suffix}") is None
        registry.async_get_or_create("sensor", DOMAIN, f"{STIRRER}_{suffix}", config_entry=entry)

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    for suffix in ("firmware_version", "schedule_points"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{STIRRER}_{suffix}") is None
    assert not any(frame[5] == 4 for frame in ble.writes)
