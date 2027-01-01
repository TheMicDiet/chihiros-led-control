"""Opt-in per-device periodic sync tests (default off across all families)."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("homeassistant")

from bleak.exc import BleakError  # noqa: E402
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
from custom_components.chihiros.const import PERIODIC_SYNC_RECONNECT_MIN_OUTAGE  # noqa: E402
from custom_components.chihiros.periodic_sync import normalize_periodic_sync  # noqa: E402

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


def _option_values(form: dict, key: str) -> list[str]:
    for field, value in form["data_schema"].schema.items():
        if str(field) == key:
            return list(value.config["options"])
    raise AssertionError(f"Option {key!r} not found in form schema")


async def test_reconnect_options_only_offered_for_volatile_devices(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Only DYPCO2/DYAPRCO2 and Lite LEDs expose on_reconnect/both; others offer off/nightly."""
    proxy.advertise(CO2, "DYPCO2-test", ScriptedResponder())
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise("AA:BB:CC:00:00:22", "DYCO2-test", ScriptedResponder())
    proxy.advertise("AA:BB:CC:00:00:23", "DYRGBV-test", ScriptedResponder())
    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ScriptedResponder())
    proxy.advertise(STIRRER, "DYMIXR-test", ScriptedResponder())

    volatile_entries = [await _add_device(ha, CO2), await _add_device(ha, LIGHT)]
    for entry in volatile_entries:
        form = await ha.config_entries.options.async_init(entry.entry_id)
        assert _option_values(form, "periodic_sync") == ["off", "nightly", "on_reconnect", "both"]

    flash_entries = [
        await _add_device(ha, "AA:BB:CC:00:00:22"),
        await _add_device(ha, "AA:BB:CC:00:00:23"),
        await _add_device(ha, HEATER),
        await _add_device(ha, STANDALONE_FAN),
        await _add_device(ha, STIRRER, stirrer_channel_count=2),
    ]
    for entry in flash_entries:
        form = await ha.config_entries.options.async_init(entry.entry_id)
        assert _option_values(form, "periodic_sync") == ["off", "nightly"]

    assert normalize_periodic_sync("on_reconnect", allow_reconnect=False) == "off"
    assert normalize_periodic_sync("both", allow_reconnect=False) == "nightly"


async def test_led_periodic_sync_opt_in_replays_saved_scene(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Lite LEDs stay silent by default, ignore short blips, and replay after a real outage."""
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

    # Short Bluetooth blip (< 2 min) does not trigger a rewrite.
    ble.writes.clear()
    proxy.expire(LIGHT, "DYNA2-test")
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []

    # Outage >= 2 min triggers replay.
    proxy.expire(LIGHT, "DYNA2-test")
    scheduler = ha.data[DOMAIN][entry.entry_id].periodic_sync
    scheduler._unavailable_since = dt_util.utcnow() - PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(_payloads(ble, 25)) == 1


async def test_heater_fan_stirrer_opt_in_nightly(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Confirmed heater, standalone fan, and stirrer settings sync nightly only when opted in."""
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

    # Opt in for heater, fan, and stirrer (nightly).
    await _set_periodic_sync(ha, heater.entry_id, "nightly")
    await _set_periodic_sync(ha, fan.entry_id, "nightly")
    result = await ha.config_entries.options.async_init(stirrer.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await ha.config_entries.options.async_configure(
        result["flow_id"], {"stirrer_channel_count": "2", "periodic_sync": "nightly"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)

    for entry in (heater, fan, stirrer):
        ha.data[DOMAIN][entry.entry_id].periodic_sync._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)

    # Stirrer never sends a manual stir(True) (mode 20) during sync.
    assert _payloads(stir_ble, 20) == []
    assert _payloads(stir_ble, 42) == ["00 00 0a 0f"]
    assert _payloads(stir_ble, 21) == ["00 03 08 00 00 3c"]
    # Heater runs non-destructive clock/status sync without rewriting flash schedules.
    heater_writes = [(frame[0], frame[5]) for frame in heater_ble.writes]
    assert all(mode not in (25, 43, 47) for _cmd, mode in heater_writes)
    assert (0x5A, 9) in heater_writes
    assert (0x5A, 10) in heater_writes or (0x5A, 4) in heater_writes
    assert heater.options["periodic_sync"] == "nightly"
    assert fan.options["periodic_sync"] == "nightly"
    assert stirrer.options["periodic_sync"] == "nightly"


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
        {"stirrer_channel_count": "2", "master_address": PUMP, "periodic_sync": "nightly"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)

    stir_ble.writes.clear()
    ha.data[DOMAIN][stirrer.entry_id].periodic_sync._async_trigger()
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
    await _set_periodic_sync(ha, fan.entry_id, "nightly")
    ha.data[DOMAIN][fan.entry_id].periodic_sync._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.get(fan_entity).attributes["fan_schedule_uncertain"] is True


async def test_led_manual_mode_periodic_sync_without_saved_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Manual-only LEDs replay confirmed manual levels even when no auto schedule was ever saved."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, "light", "turn_on", entity_id=_entity(ha, entry, "light", "white"), brightness=102)
    assert ha.data[DOMAIN][entry.entry_id].light_schedule.saved_kind == "unknown"
    ble.writes.clear()

    await _set_periodic_sync(ha, entry.entry_id, "on_reconnect")
    assert _payloads(ble, 7) == ["00 28"]


async def test_lite_led_periodic_sync_journals_uncertainty_and_preserves_last_sent(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Mid-batch periodic sync failure marks Lite LED partial while retaining last_sent history."""
    light_ble = ScriptedResponder()
    heater_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", light_ble)
    proxy.advertise(HEATER, "DYHET-test", heater_ble)
    light = await _add_device(ha, LIGHT)
    heater = await _add_device(ha, HEATER)

    await _call(ha, DOMAIN, "set_schedule", entry_id=light.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=heater.entry_id, temperature_c=25.0, power_watts=400)
    await _call(
        ha,
        DOMAIN,
        "set_heater_schedule",
        entry_id=heater.entry_id,
        periods=[{"start": "08:00", "end": "20:00", "temperature_c": 26.0}],
    )
    light_ble.expect(0xA5, 25, fail=True)
    heater_ble.expect(0xA5, 25, fail=True)

    await _set_periodic_sync(ha, light.entry_id, "on_reconnect")
    await _set_periodic_sync(ha, heater.entry_id, "nightly")
    ha.data[DOMAIN][heater.entry_id].periodic_sync._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)

    store = ha.data[DOMAIN][light.entry_id].light_schedule
    assert store.saved_kind == "partial"
    assert store.managed_periods is None
    assert store.last_sent is not None
    assert store.last_sent.attributes["periods"][0]["start"] == "09:00"
    # Heater periodic sync is clock/status only, so it never triggers destructive scene replacement.
    assert ha.data[DOMAIN][heater.entry_id].heater_schedule.saved_scenes is not None


async def test_non_lite_led_periodic_sync_only_syncs_clock(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Flash-backed non-Lite LEDs only sync the clock during periodic sync."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    ble.writes.clear()

    await _set_periodic_sync(ha, entry.entry_id, "nightly")
    ha.data[DOMAIN][entry.entry_id].periodic_sync._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert _payloads(ble, 25) == []
    assert _payloads(ble, 5) == []
    assert _payloads(ble, 7) == []
    assert len(_payloads(ble, 9)) >= 1


async def test_co2_pending_clear_recovers_even_when_periodic_sync_is_off(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Interrupted explicit CO2 writes finish clearing on reconnect even with periodic_sync off."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    clear_available = False

    def clear_reply(_frame: bytes) -> list[bytes]:
        if not clear_available:
            raise BleakError("cleanup unavailable")
        return []

    ble.expect(90, 22, [17, 0, 0x00], fail=True)
    ble.expect(90, 22, [9, 0, 0x6F], respond=clear_reply)
    with pytest.raises(Exception):  # noqa: B017 — explicit write fails mid-batch
        await _call(ha, "switch", "turn_on", entity_id=switch)
    assert ha.states.get(switch).attributes["needs_recovery"] is True

    ble.writes.clear()
    clear_available = True
    proxy.expire(CO2, "DYPCO2-test")
    proxy.advertise(CO2, "DYPCO2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.get(switch).attributes["needs_recovery"] is False
    assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f"]


async def test_options_flow_periodic_sync_toggle_skips_unchanged_links(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Changing only periodic_sync must not trigger BLE sync/mirror writes on linked devices."""
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    co2_ble = ScriptedResponder()
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light = await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, delay_minutes=30)
    assert await ha.config_entries.async_unload(light.entry_id)
    co2_ble.writes.clear()

    result = await ha.config_entries.options.async_init(co2.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "co2_linked"
    result = await ha.config_entries.options.async_configure(
        result["flow_id"],
        {"master_address": LIGHT, "delay_minutes": 30, "periodic_sync": "nightly"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)
    assert co2.options["periodic_sync"] == "nightly"
    assert co2_ble.writes == []

    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    stir_ble = ScriptedResponder()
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
    await _call(ha, DOMAIN, "set_stirrer_master", entry_id=stirrer.entry_id, master_address=PUMP, mirror=False)
    stir_ble.writes.clear()

    result = await ha.config_entries.options.async_init(stirrer.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await ha.config_entries.options.async_configure(
        result["flow_id"],
        {"stirrer_channel_count": "2", "master_address": PUMP, "periodic_sync": "nightly"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)
    assert stirrer.options["periodic_sync"] == "nightly"
    assert stir_ble.writes == []


async def test_unload_cancels_in_flight_periodic_sync_before_disconnect(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unloading cancels an active periodic sync task before tearing down BLE and stores."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _set_periodic_sync(ha, entry.entry_id, "on_reconnect")
    ble.writes.clear()

    pause = proxy.pause_write(LIGHT, 25)
    proxy.expire(LIGHT, "DYNA2-test")
    ha.data[DOMAIN][entry.entry_id].periodic_sync._unavailable_since = (
        dt_util.utcnow() - PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
    )
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await pause.wait(timeout=2)

    assert await asyncio.wait_for(ha.config_entries.async_unload(entry.entry_id), timeout=5)
    writes_after_unload = len(ble.writes)
    pause.release.set()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(ble.writes) == writes_after_unload


async def test_retired_stirrer_channel_clears_running_state_on_reset_failure(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Shrinking a standalone stirrer records the stopped motor even if reset_channel fails."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "stir_channel_3"))
    assert ha.data[DOMAIN][entry.entry_id].stirrer_states[2].running is True
    ble.expect(0xA5, 5, [0x1B, 0xFF, 0xFF], fail=True)
    ble.writes.clear()

    result = await ha.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await ha.config_entries.options.async_configure(
        result["flow_id"],
        {"stirrer_channel_count": "2"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "schedule_error"}
    assert _payloads(ble, 20) == ["ff ff ff ff 00 ff ff ff ff ff"]
    assert ha.data[DOMAIN][entry.entry_id].stirrer_states[2].running is False
