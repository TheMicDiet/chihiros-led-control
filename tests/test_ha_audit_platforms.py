"""Regression journeys for platform availability and device-specific sensors."""

from __future__ import annotations

import pytest

pytest.importorskip("homeassistant")

from ha_harness import (  # noqa: E402
    DOMAIN,
    PUMP,
    STIRRER,
    _add_device,
    _entity,
    _pump,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_pump_button_availability_and_stirrer_legacy_sensor_cleanup(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Manual-dose buttons track availability and stirrers remove legacy LED sensors without status queries."""
    ble = _pump(proxy)
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    button = _entity(ha, pump_entry, "button", "dosing_pump_1_dose")
    assert not ha.states.is_state(button, "unavailable")

    proxy.expire(PUMP, "DYDOSE-test")
    await ha.async_block_till_done()
    assert ha.states.is_state(button, "unavailable")

    proxy.advertise(PUMP, "DYDOSE-test", ble)
    await ha.async_block_till_done()
    assert not ha.states.is_state(button, "unavailable")

    stirrer_ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer_ble)
    stirrer_entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    registry = er.async_get(ha)
    for suffix in ("firmware_version", "schedule_points"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{STIRRER}_{suffix}") is None
        registry.async_get_or_create("sensor", DOMAIN, f"{STIRRER}_{suffix}", config_entry=stirrer_entry)

    stirrer_ble.writes.clear()
    assert await ha.config_entries.async_reload(stirrer_entry.entry_id)
    await ha.async_block_till_done()
    for suffix in ("firmware_version", "schedule_points"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{STIRRER}_{suffix}") is None
    assert not any(frame[5] == 4 for frame in stirrer_ble.writes)
