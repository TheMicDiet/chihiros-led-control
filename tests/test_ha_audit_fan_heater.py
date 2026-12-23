"""Fan and heater regressions at Home Assistant's public boundaries."""

from __future__ import annotations

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM  # noqa: E402
from test_ha_boundary import (  # noqa: E402
    DOMAIN,
    FAN,
    HEATER,
    STANDALONE_FAN,
    _add_device,
    _call,
    _entity,
    _payloads,
)
from test_ha_boundary import ha as ha
from test_ha_boundary import proxy as proxy

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_vivid_manual_turn_on_uses_requested_speed(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Manual turn-on honors speed and exposes temperature device classes."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    fan = _entity(ha, entry, "fan", "fan")
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    assert ha.states.get(start).attributes["device_class"] == "temperature"
    assert ha.states.get(stop).attributes["device_class"] == "temperature"
    await _call(ha, "fan", "turn_on", entity_id=fan, preset_mode="Manual", percentage=53)
    assert ha.states.get(fan).attributes["percentage"] == 53
    assert _payloads(ble, 15)[-1] == "35"


async def test_vivid_fahrenheit_restore_preserves_pair_after_write_failure(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Restore both displayed Fahrenheit values as Celsius even if the startup write fails."""
    ha.config.units = US_CUSTOMARY_SYSTEM
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    await _call(ha, "number", "set_value", entity_id=start, value=104)
    await _call(ha, "number", "set_value", entity_id=stop, value=95)
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (104, 95)

    ble.expect(90, 45, [40, 35], fail=True)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (104, 95)

    await _call(ha, "number", "set_value", entity_id=start, value=113)
    assert _payloads(ble, 45)[-1] == "2d 23"
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (113, 95)


async def test_vivid_controls_follow_bluetooth_availability(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """VIVID controls become unavailable when the advertisement expires."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    start = _entity(ha, entry, "number", "fan_start_temp")
    protection = _entity(ha, entry, "switch", "temp_protect")
    proxy.expire(FAN, "DYVVD3-test")
    await ha.async_block_till_done()
    assert ha.states.is_state(start, "unavailable")
    assert ha.states.is_state(protection, "unavailable")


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
        assert state.state == "unknown"
        assert state.attributes["assumed_state"] is True
    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_fan_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "23:59", "end": "00:00", "speed": 50}],
        )


async def test_heater_draft_updates_save_state_without_ble(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Draft changes update the save entity without a BLE write."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    save = _entity(ha, entry, "button", "heater_schedule_save")
    start = _entity(ha, entry, "time", "heater_scene_1_start")
    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=start, time="08:00:00")
    assert ha.states.get(start).state == "08:00:00"
    assert ha.states.get(save).attributes["schedule_dirty"] is True
    assert not ble.writes


async def test_heater_pre_reset_failure_preserves_saved_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed status query preserves the last program across reload."""
    saved = [{"start": "08:00", "end": "20:00", "temperature_c": 26.0}]
    key = f"chihiros_heater_schedule_{HEATER.lower().replace(':', '_')}"
    await Store(ha, 1, key).async_save({"saved_scenes": saved})
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    save = _entity(ha, entry, "button", "heater_schedule_save")
    ble.expect(90, 4, [1], fail=True)
    with pytest.raises(HomeAssistantError, match="Could not write"):
        await _call(ha, "button", "press", entity_id=save)
    assert ha.states.get(save).attributes["saved_heater_schedule"] == saved
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(save).attributes["saved_heater_schedule"] == saved
