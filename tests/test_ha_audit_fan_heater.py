"""Fan and heater regressions at Home Assistant's public boundaries."""

from __future__ import annotations

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from ha_harness import (  # noqa: E402
    DOMAIN,
    FAN,
    HEATER,
    STANDALONE_FAN,
    _add_device,
    _call,
    _entity,
    _payloads,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_vivid_fan_speed_fahrenheit_restore_and_availability(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """VIVID honors speed, preserves Fahrenheit hysteresis on failed reload, and follows availability."""
    ha.config.units = US_CUSTOMARY_SYSTEM
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    fan = _entity(ha, entry, "fan", "fan")
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    protection = _entity(ha, entry, "switch", "temp_protect")
    assert ha.states.get(start).attributes["device_class"] == "temperature"
    assert ha.states.get(stop).attributes["device_class"] == "temperature"

    await _call(ha, "fan", "turn_on", entity_id=fan, preset_mode="Manual", percentage=53)
    assert ha.states.get(fan).attributes["percentage"] == 53
    assert _payloads(ble, 15)[-1] == "35"

    await _call(ha, DOMAIN, "set_vivid_fan_thresholds", entry_id=entry.entry_id, start_c=40, stop_c=35)
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (104, 95)

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (104, 95)
    assert not _payloads(ble, 45)

    await _call(ha, "number", "set_value", entity_id=start, value=113)
    assert _payloads(ble, 45)[-1] == "2d 23"
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (113, 95)

    proxy.expire(FAN, "DYVVD3-test")
    await ha.async_block_till_done()
    assert ha.states.is_state(start, "unavailable") and ha.states.is_state(protection, "unavailable")


async def test_standalone_unknown_settings_and_invalid_timed_restore(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Write-only settings start unknown and invalid timed periods are rejected."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    key = f"{DOMAIN}.fan_schedule.{STANDALONE_FAN.lower().replace(':', '_')}"
    await Store(ha, 1, key).async_save({"mode": "Timed", "periods": [{"start": "bad"}]})
    entry = await _add_device(ha, STANDALONE_FAN)
    fan = _entity(ha, entry, "fan", "fan")
    assert ha.states.get(fan).attributes["preset_mode"] == "Manual"
    for domain, suffix in (
        ("number", "fan_alert_temp"),
        ("number", "fan_calibrate_temp"),
        ("switch", "fan_eco_mode"),
    ):
        state = ha.states.get(_entity(ha, entry, domain, suffix))
        assert state.state == "unknown" and state.attributes["assumed_state"] is True
    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_fan_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "23:59", "end": "00:00", "speed": 50}],
        )


async def test_heater_pre_reset_failure_recovery(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed pre-reset status query preserves the last saved heater schedule across reload."""
    saved = [{"start": "08:00", "end": "20:00", "temperature_c": 26.0}]
    key = f"chihiros_heater_schedule_{HEATER.lower().replace(':', '_')}"
    await Store(ha, 1, key).async_save({"saved_scenes": saved})
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    mode = _entity(ha, entry, "select", "heater_mode")
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)

    ble.expect(90, 4, [1], fail=True)
    with pytest.raises(HomeAssistantError, match="Could not write"):
        await _call(
            ha,
            DOMAIN,
            "set_heater_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "09:00", "end": "21:00", "temperature_c": 25.0}],
        )
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == saved
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == saved


async def test_heater_bounds_fan_overlap_clear_and_ble_refresh(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Heater rejects unsafe boiling targets, fan rejects overlaps while allowing legacy clears, and BLE refreshes."""
    from custom_components.chihiros.standalone_fan import fan_schedule_store

    heater_ble, fan_ble = ScriptedResponder(), ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", heater_ble)
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", fan_ble)
    heater_entry = await _add_device(ha, HEATER)
    fan_entry = await _add_device(ha, STANDALONE_FAN)
    heater_ble.writes.clear()
    fan_ble.writes.clear()

    temp = _entity(ha, heater_entry, "number", "heater_temperature")
    with pytest.raises(ServiceValidationError):
        await _call(ha, "number", "set_value", entity_id=temp, value=78.0)
    assert not heater_ble.writes

    overlapping = [
        {"start": "09:00", "end": "21:00", "speed": 60, "temperature_c": 25, "weekdays": 127},
        {"start": "12:00", "end": "18:00", "speed": 80, "temperature_c": 25, "weekdays": 127},
    ]
    with pytest.raises(vol.Invalid, match="overlap"):
        await _call(ha, DOMAIN, "set_fan_schedule", entry_id=fan_entry.entry_id, periods=overlapping)
    assert not fan_ble.writes

    # Pre-existing overlapping periods in storage can still be cleared via expected=[...], periods=[].
    await fan_schedule_store(ha, STANDALONE_FAN).async_save({"mode": "Timed", "periods": overlapping})
    assert await ha.config_entries.async_reload(fan_entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_fan_schedule", entry_id=fan_entry.entry_id, expected=overlapping, periods=[])
    assert ha.states.get(_entity(ha, fan_entry, "fan", "fan")).attributes["saved_fan_schedule"] == []

    # Initial and post-outage advertisements refresh BLEDevice and RSSI on the runtime driver.
    assert ha.data[DOMAIN][heater_entry.entry_id].device.rssi == -50
    proxy.expire(HEATER, "DYHET-test")
    await ha.async_block_till_done()
    proxy.advertise(HEATER, "DYHET-test", heater_ble, rssi=-42)
    await ha.async_block_till_done()
    assert ha.data[DOMAIN][heater_entry.entry_id].device.rssi == -42
