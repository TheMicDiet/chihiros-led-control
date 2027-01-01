"""Opt-in per-device periodic sync tests (default off across all families)."""

from __future__ import annotations

import pytest

pytest.importorskip("homeassistant")

from ha_harness import (  # noqa: E402
    CO2,
    DOMAIN,
    HEATER,
    LIGHT,
    PUMP,
    STANDALONE_FAN,
    STIRRER,
    _add_device,
    _call,
    _entity,
    _payloads,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def _set_periodic_sync(ha: HomeAssistant, entry_id: str, mode: str) -> None:
    result = await ha.config_entries.options.async_init(entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "periodic_sync"
    result = await ha.config_entries.options.async_configure(result["flow_id"], {"periodic_sync": mode})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)


async def test_dosing_pump_options_exclude_periodic_sync(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Dosing pumps remain excluded from automatic schedule replay options."""
    proxy.advertise(PUMP, "DYDOSE-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    result = await ha.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert "periodic_sync" not in result["data_schema"]({})


async def test_co2_default_off_never_replays_on_reconnect(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """With periodic_sync off (default), DYPCO2 sends nothing on reload or return of availability."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    ble.writes.clear()

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []

    proxy.expire(CO2, "DYPCO2-test")
    proxy.advertise(CO2, "DYPCO2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []


async def test_led_periodic_sync_opt_in_replays_saved_scene(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """LEDs stay silent by default and replay confirmed scenes only when opted in."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    ble.writes.clear()

    proxy.expire(LIGHT, "DYNA2-test")
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []

    await _set_periodic_sync(ha, entry.entry_id, "on_reconnect")
    assert len(_payloads(ble, 25)) == 1

    ble.writes.clear()
    proxy.expire(LIGHT, "DYNA2-test")
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(_payloads(ble, 25)) == 1


async def test_heater_fan_stirrer_opt_in_on_reconnect(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Confirmed heater, standalone fan, and stirrer settings replay only when opted in."""
    heater_ble = ScriptedResponder()
    fan_ble = ScriptedResponder()
    stir_ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", heater_ble)
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", fan_ble)
    proxy.advertise(STIRRER, "DYMIXR-test", stir_ble)

    heater = await _add_device(ha, HEATER)
    fan = await _add_device(ha, STANDALONE_FAN)
    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)

    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=heater.entry_id, temperature_c=25.0, power_watts=400)
    await _call(ha, "select", "select_option", entity_id=_entity(ha, heater, "select", "heater_mode"), option="manual")
    await _call(
        ha, "number", "set_value", entity_id=_entity(ha, heater, "number", "heater_protector_temperature"), value=32.0
    )
    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=fan.entry_id, stop_c=24, start_c=27)
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=stirrer.entry_id, channel=1, pre_seconds=10, speed=15)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=stirrer.entry_id,
        channel=1,
        points=[{"start": "08:00", "seconds": 10}],
    )

    for ble in (heater_ble, fan_ble, stir_ble):
        ble.writes.clear()

    # Default off: returning availability writes nothing.
    for addr, name, ble in (
        (HEATER, "DYHET-test", heater_ble),
        (STANDALONE_FAN, "DYFAN-test", fan_ble),
        (STIRRER, "DYMIXR-test", stir_ble),
    ):
        proxy.expire(addr, name)
        proxy.advertise(addr, name, ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert heater_ble.writes == [] and fan_ble.writes == [] and stir_ble.writes == []

    # Opt in for heater, fan, and stirrer.
    await _set_periodic_sync(ha, heater.entry_id, "both")
    await _set_periodic_sync(ha, fan.entry_id, "nightly")
    result = await ha.config_entries.options.async_init(stirrer.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await ha.config_entries.options.async_configure(
        result["flow_id"], {"stirrer_channel_count": "2", "periodic_sync": "on_reconnect"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)

    # Stirrer never sends a manual stir(True) (mode 20) during sync.
    assert _payloads(stir_ble, 20) == []
    assert _payloads(stir_ble, 42) == ["00 00 0a 0f"]
    assert _payloads(stir_ble, 21) == ["00 03 08 00 00 3c"]
    # Heater writes protection temperature (mode 47) before manual state (mode 43).
    heater_modes = [frame[5] for frame in heater_ble.writes if frame[0] == 0x5A and frame[5] in (43, 47)]
    assert heater_modes == [47, 43]
    assert heater.options["periodic_sync"] == "both"
    assert fan.options["periodic_sync"] == "nightly"
    assert stirrer.options["periodic_sync"] == "on_reconnect"


async def test_led_scaled_curve_periodic_sync_uses_model_units(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Opt-in sync scales HA percentages into model units for custom-curve lamps like A2 Max."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNCM-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={0: [[480, 100]]})
    initial_points = _payloads(ble, 6)
    assert initial_points == ["00 08 00 64"]

    ble.writes.clear()
    await _set_periodic_sync(ha, entry.entry_id, "on_reconnect")
    assert _payloads(ble, 6) == ["00 08 00 64"]


async def test_co2_nightly_sync_replays_enabled_windows(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Opting into nightly sync replays enabled windows instead of sending only the clock."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    await _set_periodic_sync(ha, entry.entry_id, "nightly")
    ble.writes.clear()

    ha.data[DOMAIN][entry.entry_id].co2_schedule._async_nightly_resync(dt_util.utcnow())
    await ha.async_block_till_done(wait_background_tasks=True)
    assert _payloads(ble, 22) == ["09 00 64", "11 00 00"]


async def test_linked_stirrer_periodic_sync_mirrors_master_without_running_motors(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Linked stirrer periodic sync replays the loaded master pump schedule without manual stir frames."""
    pump_ble = ScriptedResponder()
    stir_ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", pump_ble)
    proxy.advertise(STIRRER, "DYMIXR-test", stir_ble)
    pump = await _add_device(ha, PUMP, pump_count=2)
    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)

    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        entry_id=pump.entry_id,
        channel=1,
        mode="timer",
        points=[{"start": "08:00", "ml": 2.0}],
        daily_ml=2.0,
        active=True,
        compensate=False,
    )
    await _call(ha, DOMAIN, "set_dose_delay", entry_id=pump.entry_id, enabled=True)
    await _call(ha, DOMAIN, "set_stirrer_master", entry_id=stirrer.entry_id, master_address=PUMP, mirror=False)
    stir_ble.writes.clear()

    result = await ha.config_entries.options.async_init(stirrer.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await ha.config_entries.options.async_configure(
        result["flow_id"],
        {"stirrer_channel_count": "2", "master_address": PUMP, "periodic_sync": "on_reconnect"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)

    stir_ble.writes.clear()
    proxy.expire(STIRRER, "DYMIXR-test")
    proxy.advertise(STIRRER, "DYMIXR-test", stir_ble)
    await ha.async_block_till_done(wait_background_tasks=True)

    assert _payloads(stir_ble, 20) == []
    assert _payloads(stir_ble, 21) == ["00 03 08 00 00 14"]
    assert _payloads(stir_ble, 31) == ["01"]


async def test_fan_periodic_sync_journals_uncertainty_on_failed_schedule_write(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A mid-batch failure during standalone fan periodic sync marks the schedule uncertain."""
    fan_ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", fan_ble)
    fan = await _add_device(ha, STANDALONE_FAN)
    await _call(
        ha,
        DOMAIN,
        "set_fan_schedule",
        entry_id=fan.entry_id,
        periods=[{"start": "08:00", "end": "18:00", "speed": 60, "temperature_c": 26, "weekdays": 127}],
    )
    fan_entity = _entity(ha, fan, "fan", "fan")
    assert ha.states.get(fan_entity).attributes["fan_schedule_uncertain"] is False

    fan_ble.expect(0xA5, 25, fail=True)
    await _set_periodic_sync(ha, fan.entry_id, "on_reconnect")
    assert ha.states.get(fan_entity).attributes["fan_schedule_uncertain"] is True
