"""Opt-in per-device periodic sync and ``chihiros.sync_device`` tests."""

from __future__ import annotations

import asyncio
from datetime import timedelta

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
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER  # noqa: E402
from homeassistant.core import Context, HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402
from custom_components.chihiros.const import PERIODIC_SYNC_RECONNECT_MIN_OUTAGE  # noqa: E402
from custom_components.chihiros.periodic_sync import (  # noqa: E402
    entry_periodic_sync_config,
    normalize_periodic_sync,
    parse_min_outage_minutes,
    parse_sync_time,
)

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def _set_periodic_sync(
    ha: HomeAssistant,
    entry_id: str,
    mode: str,
    *,
    expected_step: str = "periodic_sync",
    **triggers: object,
) -> None:
    result = await ha.config_entries.options.async_init(entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == expected_step
    result = await ha.config_entries.options.async_configure(result["flow_id"], {"periodic_sync": mode, **triggers})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)


def _option_values(form: dict, key: str) -> list[str]:
    for field, value in form["data_schema"].schema.items():
        if str(field) == key:
            return list(value.config["options"])
    raise AssertionError(f"Option {key!r} not found in form schema")


def _section_option_values(form: dict, section_key: str, key: str) -> list[str]:
    for field, value in form["data_schema"].schema.items():
        if str(field) == section_key:
            for inner_field, inner_value in value.schema.schema.items():
                if str(inner_field) == key:
                    return list(inner_value.config["options"])
    raise AssertionError(f"Option {section_key}.{key!r} not found in form schema")


async def test_dosing_pump_options_allow_clock_only_periodic_sync(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Dosing pumps expose opt-in clock-only periodic sync and never replay dosing schedules."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYDOSE-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    form = await ha.config_entries.options.async_init(entry.entry_id)
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == "dosing"
    assert _section_option_values(form, "periodic_sync_settings", "periodic_sync") == ["off", "clock"]

    saved = await ha.config_entries.options.async_configure(
        form["flow_id"],
        {
            "pump_count": "2",
            "periodic_sync_settings": {
                "periodic_sync": "clock",
                "periodic_sync_triggers": ["daily", "reconnect"],
                "periodic_sync_time": "04:30",
                "periodic_sync_min_outage_minutes": 5,
            },
        },
    )
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)
    assert entry.options["periodic_sync"] == "clock"
    assert entry.options["periodic_sync_time"] == "04:30"
    assert entry.options["periodic_sync_on_startup"] is True
    assert entry.options["periodic_sync_on_outage"] is True
    assert entry.options["periodic_sync_min_outage_minutes"] == 5

    ble.writes.clear()
    ha.data[DOMAIN][entry.entry_id].periodic_sync._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(_payloads(ble, 9)) == 1
    assert _payloads(ble, 20) == []
    assert _payloads(ble, 21) == []
    assert _payloads(ble, 27) == []

    # Even if an entry manually stores "full", dosing pumps normalize strictly to clock-only.
    ha.config_entries.async_update_entry(entry, options={**entry.options, "periodic_sync": "full"})
    assert entry_periodic_sync_config(entry, allow_reconnect=False).mode == "clock"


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


async def test_options_match_flash_vs_volatile_devices(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Volatile devices offer off/clock/full; flash-backed devices offer only off/clock."""
    proxy.advertise(CO2, "DYPCO2-test", ScriptedResponder())
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise("AA:BB:CC:00:00:22", "DYCO2-test", ScriptedResponder())
    proxy.advertise("AA:BB:CC:00:00:23", "DYRGBV-test", ScriptedResponder())
    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ScriptedResponder())
    proxy.advertise(STIRRER, "DYMIXR-test", ScriptedResponder())
    proxy.advertise(PUMP, "DYDOSE-test", ScriptedResponder())

    for entry in (await _add_device(ha, CO2), await _add_device(ha, LIGHT)):
        form = await ha.config_entries.options.async_init(entry.entry_id)
        assert form["step_id"] == "periodic_sync"
        assert _option_values(form, "periodic_sync") == ["off", "clock", "full"]

    for entry, expected_step in (
        (await _add_device(ha, "AA:BB:CC:00:00:22"), "periodic_sync_clock"),
        (await _add_device(ha, "AA:BB:CC:00:00:23"), "periodic_sync_clock"),
        (await _add_device(ha, HEATER), "periodic_sync_clock_heater"),
        (await _add_device(ha, STANDALONE_FAN), "periodic_sync_clock"),
    ):
        form = await ha.config_entries.options.async_init(entry.entry_id)
        assert form["step_id"] == expected_step
        assert _option_values(form, "periodic_sync") == ["off", "clock"]

    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    stir_form = await ha.config_entries.options.async_init(stirrer.entry_id)
    assert stir_form["step_id"] == "stirrer"
    assert _section_option_values(stir_form, "periodic_sync_settings", "periodic_sync") == ["off", "clock"]

    pump = await _add_device(ha, PUMP, pump_count=2)
    pump_form = await ha.config_entries.options.async_init(pump.entry_id)
    assert pump_form["step_id"] == "dosing"
    assert _section_option_values(pump_form, "periodic_sync_settings", "periodic_sync") == ["off", "clock"]

    # Legacy values normalize cleanly.
    assert normalize_periodic_sync("on_reconnect", allow_reconnect=True) == "full"
    assert normalize_periodic_sync("on_reconnect", allow_reconnect=False) == "clock"
    assert normalize_periodic_sync("nightly", allow_reconnect=True) == "full"
    assert normalize_periodic_sync("nightly", allow_reconnect=False) == "clock"
    assert normalize_periodic_sync("both", allow_reconnect=True) == "full"
    assert normalize_periodic_sync("both", allow_reconnect=False) == "clock"

    # Legacy "nightly" migrates with startup/outage triggers disabled.
    ha.config_entries.async_update_entry(pump, options={"periodic_sync": "nightly"})
    migrated_flash = entry_periodic_sync_config(pump, allow_reconnect=False)
    assert (migrated_flash.mode, migrated_flash.daily, migrated_flash.on_startup, migrated_flash.on_outage) == (
        "clock",
        True,
        False,
        False,
    )
    migrated_volatile = entry_periodic_sync_config(pump, allow_reconnect=True)
    assert (
        migrated_volatile.mode,
        migrated_volatile.daily,
        migrated_volatile.on_startup,
        migrated_volatile.on_outage,
    ) == ("full", True, False, False)


async def test_led_periodic_sync_ignores_reload_and_blips_then_replays_after_outage(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Options reload does not write; blips <2m are ignored; outages >=2m replay Lite LEDs."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    ble.writes.clear()

    proxy.expire(LIGHT, "DYNA2-test")
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []

    # Enabling periodic_sync reloads the entry without firing a schedule write (status read on setup is allowed).
    await _set_periodic_sync(ha, entry.entry_id, "full")
    assert _payloads(ble, 25) == [] and _payloads(ble, 5) == []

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


async def test_clock_mode_only_syncs_clock_on_flash_devices(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Clock mode sends 0x5A/0x09 (plus status poll on heaters) without rewriting flash schedules."""
    co2_ble = ScriptedResponder()
    led_ble = ScriptedResponder()
    heater_ble = ScriptedResponder()
    fan_ble = ScriptedResponder()
    stir_ble = ScriptedResponder()
    proxy.advertise(CO2, "DYCO2-test", co2_ble)
    proxy.advertise(LIGHT, "DYRGBV-test", led_ble)
    proxy.advertise(HEATER, "DYHET-test", heater_ble)
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", fan_ble)
    proxy.advertise(STIRRER, "DYMIXR-test", stir_ble)

    co2 = await _add_device(ha, CO2)
    led = await _add_device(ha, LIGHT)
    heater = await _add_device(ha, HEATER)
    fan = await _add_device(ha, STANDALONE_FAN)
    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)

    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, co2, "switch", "co2_schedule"))
    await _call(ha, DOMAIN, "set_schedule", entry_id=led.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=fan.entry_id, stop_c=24, start_c=27)
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=stirrer.entry_id, channel=1, pre_seconds=10, speed=15)

    for entry in (co2, led, fan):
        await _set_periodic_sync(ha, entry.entry_id, "clock", expected_step="periodic_sync_clock")
    await _set_periodic_sync(ha, heater.entry_id, "clock", expected_step="periodic_sync_clock_heater")
    result = await ha.config_entries.options.async_init(stirrer.entry_id)
    result = await ha.config_entries.options.async_configure(
        result["flow_id"],
        {"stirrer_channel_count": "2", "periodic_sync_settings": {"periodic_sync": "clock"}},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)

    for ble in (co2_ble, led_ble, heater_ble, fan_ble, stir_ble):
        ble.writes.clear()

    for entry in (co2, led, heater, fan, stirrer):
        ha.data[DOMAIN][entry.entry_id].periodic_sync._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)

    # Every device receives an explicit RTC clock sync (0x5A/0x09).
    for ble in (co2_ble, led_ble, heater_ble, fan_ble, stir_ble):
        assert len(_payloads(ble, 9)) >= 1
    # No flash schedules or stirrer commands are rewritten.
    assert _payloads(co2_ble, 22) == []
    assert _payloads(led_ble, 25) == []
    assert _payloads(led_ble, 5) == []
    assert _payloads(fan_ble, 25) == []
    assert _payloads(stir_ble, 42) == []
    assert _payloads(stir_ble, 21) == []
    assert _payloads(stir_ble, 20) == []

    for entry, ble in ((led, led_ble), (heater, heater_ble), (fan, fan_ble)):
        ble.writes.clear()
        await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
        assert _payloads(ble, 9)
    assert not _payloads(led_ble, 25)
    assert not _payloads(heater_ble, 25)
    assert _payloads(fan_ble, 33) == ["18 1b ff"]


async def test_sync_device_service_full_and_clock_and_auth(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """chihiros.sync_device supports clock everywhere, full on non-pumps, and enforces POLICY_CONTROL."""
    pump_ble = ScriptedResponder()
    fan_ble = ScriptedResponder()
    heater_ble = ScriptedResponder()
    stir_ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYDOSE-test", pump_ble)
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", fan_ble)
    proxy.advertise(HEATER, "DYHET-test", heater_ble)
    proxy.advertise(STIRRER, "DYMIXR-test", stir_ble)

    pump = await _add_device(ha, PUMP, pump_count=2)
    fan = await _add_device(ha, STANDALONE_FAN)
    heater = await _add_device(ha, HEATER)
    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)

    await _call(
        ha,
        DOMAIN,
        "set_fan_schedule",
        entry_id=fan.entry_id,
        periods=[{"start": "08:00", "end": "18:00", "speed": 60, "temperature_c": 26, "weekdays": 127}],
    )
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=stirrer.entry_id, channel=1, pre_seconds=10, speed=15)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=stirrer.entry_id,
        channel=1,
        points=[{"start": "08:00", "seconds": 10}],
    )

    for ble in (pump_ble, fan_ble, heater_ble, stir_ble):
        ble.writes.clear()

    # Dosing pump accepts clock only, rejects full.
    await _call(ha, DOMAIN, "sync_device", entry_id=pump.entry_id, scope="clock")
    assert len(_payloads(pump_ble, 9)) >= 1
    with pytest.raises(ServiceValidationError):
        await _call(ha, DOMAIN, "sync_device", entry_id=pump.entry_id, scope="full")

    # Heater receives clock sync even if connection is warm.
    await _call(ha, DOMAIN, "sync_device", entry_id=heater.entry_id, scope="clock")
    assert len(_payloads(heater_ble, 9)) >= 1

    # Fan and stirrer replay confirmed settings on explicit full sync without starting motors.
    await _call(ha, DOMAIN, "sync_device", entry_id=fan.entry_id, scope="full")
    assert _payloads(fan_ble, 9)
    assert len(_payloads(fan_ble, 25)) == 1
    await _call(ha, DOMAIN, "sync_device", entry_id=stirrer.entry_id, scope="full")
    assert _payloads(stir_ble, 9)
    assert _payloads(stir_ble, 20) == []
    assert _payloads(stir_ble, 42) == ["00 00 0a 0f"]
    assert _payloads(stir_ble, 21) == ["00 03 08 00 00 3c"]

    # Non-admin without POLICY_CONTROL is rejected.
    await ha.auth.async_create_user("owner")
    reader = await ha.auth.async_create_user("viewer", group_ids=[GROUP_ID_READ_ONLY])
    with pytest.raises(Unauthorized):
        await ha.services.async_call(
            DOMAIN,
            "sync_device",
            {"entry_id": fan.entry_id, "scope": "clock"},
            blocking=True,
            context=Context(user_id=reader.id),
        )


async def test_linked_co2_full_sync_skips_unknown_or_curve_master(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Full sync on a linked CO2 controller never cancels synced scenes when master state is not scene/cleared."""
    light_ble = ScriptedResponder()
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", light_ble)
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light = await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)

    await _call(ha, DOMAIN, "set_schedule", entry_id=light.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, delay_minutes=0)
    assert len(ha.data[DOMAIN][co2.entry_id].co2_schedule.synced_scenes) == 1

    store = ha.data[DOMAIN][light.entry_id].light_schedule
    schedule = ha.data[DOMAIN][co2.entry_id].co2_schedule
    co2_ble.writes.clear()
    async with schedule.linking_lock:
        sync = asyncio.create_task(_call(ha, DOMAIN, "sync_device", entry_id=co2.entry_id, scope="full"))
        await asyncio.sleep(0)
        assert not sync.done()
        light_ble.expect(0xA5, 25, fail=True)
        with pytest.raises(HomeAssistantError, match="Failed to replace the schedule"):
            await _call(
                ha, DOMAIN, "set_schedule", entry_id=light.entry_id, periods=[{"start": "08:00", "end": "16:00"}]
            )
        assert store.saved_kind == "partial"
    await sync
    assert _payloads(co2_ble, 9)
    assert not _payloads(co2_ble, 38)
    assert len(schedule.synced_scenes) == 1

    # Simulate unknown/partial/curve master light state.
    for bad_kind in ("unknown", "partial", "writing", "curve"):
        store.saved_kind = bad_kind
        store.managed_periods = None
        co2_ble.writes.clear()
        await _call(ha, DOMAIN, "sync_device", entry_id=co2.entry_id, scope="full")
        assert _payloads(co2_ble, 9)
        assert _payloads(co2_ble, 38) == []
        assert len(ha.data[DOMAIN][co2.entry_id].co2_schedule.synced_scenes) == 1


@pytest.mark.parametrize("manual_off", [False, True])
async def test_lite_led_mid_batch_failure_stays_partial_and_recovers_on_retry(
    ha: HomeAssistant, proxy: PeripheralProxy, manual_off: bool
) -> None:
    """A mid-batch failure marks the Lite LED partial while bounded retry recovers when BLE clears."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _set_periodic_sync(ha, entry.entry_id, "full")

    should_fail = True

    def maybe_fail(_frame: bytes) -> list[bytes]:
        if should_fail:
            raise BleakError("mid-batch drop")
        return []

    ble.expect(0xA5, 25, respond=maybe_fail)
    scheduler = ha.data[DOMAIN][entry.entry_id].periodic_sync
    scheduler._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)

    store = ha.data[DOMAIN][entry.entry_id].light_schedule
    assert store.saved_kind == "partial"
    assert store.managed_periods is None
    assert store.last_sent is not None
    assert scheduler._pending_retry_scope == "full"

    should_fail = False
    if manual_off:
        await _call(ha, "light", "turn_off", entity_id=_entity(ha, entry, "light", "white"))
        assert _payloads(ble, 7)[-1] == "00 00"
    ble.writes.clear()
    proxy.expire(LIGHT, "DYNA2-test")
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    if manual_off:
        assert ble.writes == []
        assert store.saved_kind == "partial"
        return
    assert len(_payloads(ble, 25)) == 1
    assert store.saved_kind == "scene"
    assert store.managed_periods is not None
    assert scheduler._pending_retry_scope is None


async def test_led_scaled_curve_full_sync_uses_model_units(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Full sync scales HA percentages into model units for custom-curve lamps like A2 Max."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNCM-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={0: [[480, 100]]})
    assert _payloads(ble, 6) == ["00 08 00 64"]

    ble.writes.clear()
    await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
    assert _payloads(ble, 9)
    assert _payloads(ble, 6) == ["00 08 00 64"]


async def test_led_manual_mode_full_sync_without_saved_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Manual-only Lite LEDs replay confirmed manual levels even when no auto schedule was ever saved."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, "light", "turn_on", entity_id=_entity(ha, entry, "light", "white"), brightness=102)
    assert ha.data[DOMAIN][entry.entry_id].light_schedule.saved_kind == "unknown"
    ble.writes.clear()

    await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
    assert _payloads(ble, 9)
    assert _payloads(ble, 7) == ["00 28"]


async def test_stirrer_full_sync_isolates_invalid_channel(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An invalid schedule on channel 1 must not stop channel 2 from syncing."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=entry.entry_id, channel=1, pre_seconds=10, speed=15)
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=entry.entry_id, channel=2, pre_seconds=10, speed=20)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=entry.entry_id,
        channel=2,
        points=[{"start": "08:00", "seconds": 10}],
    )
    # Inject a corrupted record on channel 0.
    ha.data[DOMAIN][entry.entry_id].dosing_programming.history.update(
        0, {"points": [{"start": "08:00", "seconds": 9999}]}
    )
    ble.writes.clear()

    await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
    assert _payloads(ble, 21) == ["01 03 08 00 00 3c"]


async def test_linked_stirrer_full_sync_mirrors_master_without_running_motors(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Linked stirrer full sync replays the loaded master pump schedule without manual stir frames."""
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
    await ha.auth.async_create_user("owner")
    operator = await ha.auth.async_create_user("operator", group_ids=[GROUP_ID_USER])
    context = Context(user_id=operator.id)
    target = {"entry_id": stirrer.entry_id}
    stir_ble.writes.clear()
    await ha.services.async_call(DOMAIN, "sync_device", target, blocking=True, context=context)
    assert _payloads(stir_ble, 9)
    stir_ble.writes.clear()
    with pytest.raises(Unauthorized):
        await ha.services.async_call(DOMAIN, "sync_device", {**target, "scope": "full"}, blocking=True, context=context)
    assert stir_ble.writes == []

    await _call(ha, DOMAIN, "sync_device", entry_id=stirrer.entry_id, scope="full")
    assert _payloads(stir_ble, 20) == []
    assert _payloads(stir_ble, 21) == ["00 03 08 00 00 14"]
    assert _payloads(stir_ble, 31) == ["01"]

    # A full sync queued during unlink must see standalone ownership, not replay the old pump.
    stir_ble.writes.clear()
    pause = proxy.pause_write(STIRRER, 32)
    unlink = asyncio.create_task(ha.services.async_call(DOMAIN, "set_stirrer_master", target, blocking=True))
    try:
        await pause.wait(timeout=2)
        sync = asyncio.create_task(
            ha.services.async_call(DOMAIN, "sync_device", {**target, "scope": "full"}, blocking=True)
        )
        await asyncio.sleep(0)
        assert not sync.done()
    finally:
        pause.release.set()
    await asyncio.gather(unlink, sync)
    assert _payloads(stir_ble, 21) == []
    assert _payloads(stir_ble, 31) == []


async def test_fan_full_sync_journals_uncertainty_on_failed_schedule_write(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A mid-batch failure during standalone fan full sync marks the schedule uncertain."""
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
    with pytest.raises(Exception):  # noqa: B017
        await _call(ha, DOMAIN, "sync_device", entry_id=fan.entry_id, scope="full")
    assert ha.states.get(fan_entity).attributes["fan_schedule_uncertain"] is True

    fan_ble.writes.clear()
    await _call(ha, DOMAIN, "sync_device", entry_id=fan.entry_id, scope="full")
    # The failed batch disconnected: expect only connection setup and the explicit RTC write.
    assert [frame[5] for frame in fan_ble.writes] == [4, 9, 9]
    assert ha.states.get(fan_entity).attributes["fan_schedule_uncertain"] is True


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
        {
            "master_address": LIGHT,
            "delay_minutes": 30,
            "periodic_sync_settings": {"periodic_sync": "clock"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)
    assert co2.options["periodic_sync"] == "clock"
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
        {
            "stirrer_channel_count": "2",
            "master_address": PUMP,
            "periodic_sync_settings": {"periodic_sync": "clock"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)
    assert stirrer.options["periodic_sync"] == "clock"
    assert stir_ble.writes == []


async def test_unload_cancels_in_flight_periodic_sync_before_disconnect(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unloading cancels an active periodic sync task before tearing down BLE and stores."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _set_periodic_sync(ha, entry.entry_id, "full")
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


@pytest.mark.parametrize("on_outage", [True, False])
async def test_retry_waits_for_availability_when_offline(
    ha: HomeAssistant, proxy: PeripheralProxy, on_outage: bool
) -> None:
    """A missed run waits for availability, without enabling ordinary reconnect replay."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _set_periodic_sync(
        ha,
        entry.entry_id,
        "full",
        periodic_sync_triggers=["daily", "reconnect"] if on_outage else ["daily"],
    )

    proxy.expire(LIGHT, "DYNA2-test")
    await ha.data[DOMAIN][entry.entry_id].device.disconnect()
    ble.writes.clear()
    scheduler = ha.data[DOMAIN][entry.entry_id].periodic_sync
    scheduler._async_trigger()
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []
    assert scheduler._pending_retry_scope == "full"
    assert scheduler._cancel_retry is None

    # Returning availability fires the pending retry even without waiting for min outage.
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(_payloads(ble, 25)) == 1
    assert scheduler._pending_retry_scope is None
    if not on_outage:
        ble.writes.clear()
        proxy.expire(LIGHT, "DYNA2-test")
        scheduler._unavailable_since = dt_util.utcnow() - PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
        proxy.advertise(LIGHT, "DYNA2-test", ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ble.writes == []


async def test_periodic_sync_custom_outage_threshold_and_validation(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Outage duration is configurable and enabling sync without any trigger is rejected."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])

    # Reject enabling sync with all triggers turned off while preserving edited values.
    form = await ha.config_entries.options.async_init(entry.entry_id)
    invalid = await ha.config_entries.options.async_configure(
        form["flow_id"],
        {
            "periodic_sync": "full",
            "periodic_sync_triggers": [],
            "periodic_sync_time": "04:45",
            "periodic_sync_min_outage_minutes": 10,
        },
    )
    assert invalid["type"] is FlowResultType.FORM
    assert invalid["errors"] == {"base": "periodic_sync_no_trigger"}
    assert invalid["data_schema"]({})["periodic_sync_time"] == "04:45"
    assert invalid["data_schema"]({})["periodic_sync_min_outage_minutes"] == 10

    # Save startup/reconnect-only sync with a 10-minute minimum outage.
    saved = await ha.config_entries.options.async_configure(
        invalid["flow_id"],
        {
            "periodic_sync": "full",
            "periodic_sync_triggers": ["reconnect"],
            "periodic_sync_time": "04:45",
            "periodic_sync_min_outage_minutes": 10,
        },
    )
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)

    scheduler = ha.data[DOMAIN][entry.entry_id].periodic_sync
    assert scheduler.config.daily is False
    assert scheduler.config.on_startup is True
    assert scheduler.config.on_outage is True
    assert scheduler.config.min_outage == timedelta(minutes=10)

    # A 5-minute outage is ignored; a 10-minute outage triggers replay.
    ble.writes.clear()
    proxy.expire(LIGHT, "DYNA2-test")
    scheduler._unavailable_since = dt_util.utcnow() - timedelta(minutes=5)
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert _payloads(ble, 25) == []

    proxy.expire(LIGHT, "DYNA2-test")
    scheduler._unavailable_since = dt_util.utcnow() - timedelta(minutes=10)
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(_payloads(ble, 25)) == 1

    # Helper validation rejects malformed time and outage values.
    assert parse_sync_time("04:45:30").strftime("%H:%M") == "04:45"
    for bad_time in ("25:00", "4:45", "bad"):
        with pytest.raises(ValueError, match="periodic_sync_invalid_time"):
            parse_sync_time(bad_time)
    for bad_minutes in (True, 0, 1441, 2.5, "abc"):
        with pytest.raises(ValueError, match="periodic_sync_invalid_outage"):
            parse_min_outage_minutes(bad_minutes)


async def test_co2_linked_validation_rejects_before_ble_write(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Invalid periodic sync settings on linked CO2 reject before modifying master light links."""
    light_ble = ScriptedResponder()
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", light_ble)
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    co2_ble.writes.clear()

    form = await ha.config_entries.options.async_init(co2.entry_id)
    assert form["step_id"] == "co2_linked"
    invalid = await ha.config_entries.options.async_configure(
        form["flow_id"],
        {
            "master_address": LIGHT,
            "delay_minutes": 15,
            "periodic_sync_settings": {
                "periodic_sync": "clock",
                "periodic_sync_triggers": [],
            },
        },
    )
    assert invalid["type"] is FlowResultType.FORM
    assert invalid["errors"] == {"base": "periodic_sync_no_trigger"}
    assert co2_ble.writes == []
    assert not co2.data.get("co2_master_address")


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


async def test_scheduler_offline_daily_retry_marks_device_seen_for_later_outage(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A pending daily sync fulfilled on first connect still arms subsequent outage recovery."""
    from homeassistant.util import dt as dt_util

    from custom_components.chihiros.periodic_sync import PeriodicSyncConfig, PeriodicSyncScheduler

    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYCO2-test", ble)
    entry = await _add_device(ha, CO2)
    data = ha.data[DOMAIN][entry.entry_id]
    calls: list[tuple[str, bool]] = []

    async def _record(scope: str, is_retry: bool) -> None:
        calls.append((scope, is_retry))

    proxy.expire(CO2, "DYCO2-test")
    scheduler = PeriodicSyncScheduler(
        ha,
        data.coordinator,
        PeriodicSyncConfig(mode="clock", daily=True, on_startup=False, on_outage=True, min_outage_minutes=2),
        _record,
        label=CO2,
    )
    try:
        scheduler.async_start()
        scheduler._async_nightly_trigger(dt_util.utcnow())
        proxy.advertise(CO2, "DYCO2-test", ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert calls == [("clock", True)]

        proxy.expire(CO2, "DYCO2-test")
        scheduler._unavailable_since = dt_util.utcnow() - timedelta(minutes=5)
        proxy.advertise(CO2, "DYCO2-test", ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert calls == [("clock", True), ("clock", False)]
    finally:
        await scheduler.async_close()
