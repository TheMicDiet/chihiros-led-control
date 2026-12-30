"""Regressions for dosing and stirrer service boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from bleak.exc import BleakError  # noqa: E402
from ha_harness import (  # noqa: E402
    DOMAIN,
    PUMP,
    STIRRER,
    _add_device,
    _call,
    _entity,
    _payloads,
    _pump,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from homeassistant.components.repairs import repairs_flow_manager  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402
from custom_components.chihiros.calibration_flow import _measure_schema  # noqa: E402
from custom_components.chihiros.dosing_services import DOSE_ML_SCHEMA  # noqa: E402
from custom_components.chihiros.master_slave_services import SET_DOSING_SCHEDULE_SCHEMA  # noqa: E402
from custom_components.chihiros.stirrer_services import STIR_SCHEDULE_SCHEMA  # noqa: E402

pytestmark = pytest.mark.homeassistant


@pytest.mark.component
def test_dosing_and_stirrer_schema_validation_guards() -> None:
    """Calibration volumes, non-integer channels, and empty weekdays fail schema validation."""
    for value in (None, True, float("nan"), float("inf")):
        with pytest.raises(vol.Invalid):
            _measure_schema()({"volume_ml": value})
    for channel in (True, 1.9):
        with pytest.raises(vol.Invalid):
            DOSE_ML_SCHEMA({"pump": channel, "ml": 1})
    with pytest.raises(vol.Invalid):
        SET_DOSING_SCHEDULE_SCHEMA(
            {"channel": 1, "mode": "timer", "points": [{"start": "08:00", "ml": 1}], "weekdays": []}
        )
    with pytest.raises(vol.Invalid):
        STIR_SCHEDULE_SCHEMA({"channel": 1, "points": [{"start": "08:00", "seconds": 1}], "weekdays": []})


@pytest.mark.integration
async def test_stirrer_link_and_unlink_reject_invalid_and_failed_writes(ha, proxy) -> None:
    """Invalid programs, BLE replay failures, and corrupt standalone restores do not alter links or hardware."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)

    failing = True
    stirrer.expect(
        165, 5, [25], respond=lambda _f: (_ for _ in ()).throw(BleakError("write failed")) if failing else []
    )
    with pytest.raises((HomeAssistantError, BleakError)):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert _payloads(stirrer, 5) and "master_address" not in entry.data

    failing = False
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, speed=12, pre_seconds=0)
    stirrer_tracker = ha.data[DOMAIN][entry.entry_id].dosing_programming
    oversized = [{"start_hour": i // 60, "start_minute": i % 60, "volume_ml": 0} for i in range(49)]
    for bad_record in (
        {"active": False, "mode": "timer", "frequency": 127, "points": oversized},
        {"active": False, "mode": "timer", "points": []},
    ):
        await stirrer_tracker.async_record(0, bad_record)
        before = list(stirrer.writes)
        with pytest.raises(HomeAssistantError, match="Corrupt standalone"):
            await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
        assert entry.data["master_address"] == PUMP and stirrer.writes == before

    await stirrer_tracker.async_record(
        0,
        {
            "active": False,
            "mode": "timer",
            "frequency": 127,
            "points": [{"start_hour": 8, "start_minute": 0, "volume_ml": 1}],
        },
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    pump_tracker = ha.data[DOMAIN][pump_entry.entry_id].dosing_programming
    await pump_tracker.async_record(0, {"active": True, "mode": "timer", "frequency": 127, "points": []})
    before = list(stirrer.writes)
    with pytest.raises(HomeAssistantError, match="weekday"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert "master_address" not in entry.data and stirrer.writes == before


@pytest.mark.integration
async def test_dose_and_calibration_storage_failures_preserve_completed_writes(ha, proxy) -> None:
    """Confirmed doses publish/broadcast and confirmed calibration doses advance despite storage failures."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)

    assert await async_setup_component(ha, "repairs", {})
    manager = repairs_flow_manager(ha)
    assert manager is not None
    await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_calibrate"))
    result = await manager.async_init(DOMAIN, data={"issue_id": f"chihiros_calibrate_{entry.entry_id}"})
    flow_id = result["flow_id"]
    await manager.async_configure(flow_id, {"pump": "1"})
    await manager.async_configure(flow_id, {})
    await manager.async_configure(flow_id, {"volume_ml": 4})

    storage = Path(ha.config.path(".storage", f"chihiros_dosing_daily_totals_{PUMP.lower().replace(':', '_')}"))
    storage.unlink(missing_ok=True)
    storage.mkdir()
    try:
        with pytest.raises(HomeAssistantError, match="Dose succeeded.*local totals"):
            await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=1, ml=2)
        await ha.async_block_till_done()
        assert _payloads(pump, 27) == _payloads(stirrer, 27) == ["00 00 02 00 14"]
        assert ha.states.is_state(_entity(ha, entry, "sensor", "dosing_pump_1_dosed_today"), "2.0")

        result = await manager.async_configure(flow_id, {})
        assert result["step_id"] == "calibrate_accuracy"
        assert _payloads(pump, 27)[-1] == "00 00 00 00 28"
    finally:
        storage.rmdir()


@pytest.mark.integration
async def test_partial_write_preserves_failed_mirror_schedule(ha, proxy) -> None:
    """An active-only update preserves a schedule whose mirroring failed."""
    pump, stirrer = ScriptedResponder(), ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", pump)
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    failing = True
    stirrer.expect(
        165, 32, [0], respond=lambda _f: (_ for _ in ()).throw(BleakError("stirrer unavailable")) if failing else []
    )
    with pytest.raises(HomeAssistantError, match="linked stirrers"):
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            active=True,
            compensate=False,
            address=PUMP,
            channel=1,
            mode="timer",
            points=[{"start": "08:30", "ml": 2.5}],
            daily_ml=2.5,
        )
    failing = False
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True)
    assert _payloads(stirrer, 21)[-1] == "00 03 08 1e 00 19"
