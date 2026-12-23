"""Regressions for dosing and stirrer service boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from bleak.exc import BleakError  # noqa: E402
from homeassistant.components.repairs import repairs_flow_manager  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from test_ha_boundary import (  # noqa: E402
    DOMAIN,
    PUMP,
    STIRRER,
    _add_device,
    _call,
    _entity,
    _payloads,
    _pump,
)
from test_ha_boundary import ha as ha  # noqa: E402
from test_ha_boundary import proxy as proxy  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402
from custom_components.chihiros.calibration_flow import _measure_schema  # noqa: E402
from custom_components.chihiros.dosing_services import DOSE_ML_SCHEMA  # noqa: E402
from custom_components.chihiros.master_slave_services import SET_DOSING_SCHEDULE_SCHEMA  # noqa: E402
from custom_components.chihiros.stirrer_services import STIR_SCHEDULE_SCHEMA  # noqa: E402

pytestmark = pytest.mark.homeassistant


@pytest.mark.component
@pytest.mark.parametrize("value", [None, True, float("nan"), float("inf")])
def test_calibration_rejects_nonfinite_and_non_numeric_values(value: object) -> None:
    """Invalid measurement values produce a schema error."""
    with pytest.raises(vol.Invalid):
        _measure_schema()({"volume_ml": value})


@pytest.mark.component
@pytest.mark.parametrize("channel", [True, 1.9])
def test_manual_dose_rejects_noninteger_channel(channel: object) -> None:
    """Channel selectors cannot truncate numbers or accept booleans."""
    with pytest.raises(vol.Invalid):
        DOSE_ML_SCHEMA({"pump": channel, "ml": 1})


@pytest.mark.component
def test_schedule_schemas_reject_empty_weekdays() -> None:
    """An empty day selection is not interpreted as every day."""
    with pytest.raises(vol.Invalid):
        SET_DOSING_SCHEDULE_SCHEMA(
            {"channel": 1, "mode": "timer", "points": [{"start": "08:00", "ml": 1}], "weekdays": []}
        )
    with pytest.raises(vol.Invalid):
        STIR_SCHEDULE_SCHEMA({"channel": 1, "points": [{"start": "08:00", "minutes": 1}], "weekdays": []})


@pytest.mark.integration
async def test_failed_mirror_does_not_link_stirrer(ha, proxy) -> None:
    """An invalid pump program cannot commit or send a link."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    stirrer_entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    tracker = ha.data[DOMAIN][pump_entry.entry_id].dosing_programming
    await tracker.async_record(0, {"active": True, "mode": "timer", "frequency": 127, "points": []})
    before = list(stirrer.writes)
    with pytest.raises(HomeAssistantError, match="weekday"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert "master_address" not in stirrer_entry.data
    assert stirrer.writes == before


@pytest.mark.integration
async def test_ble_mirror_failure_does_not_link_stirrer(ha, proxy) -> None:
    """A real write failure during replay must not commit master ownership."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    stirrer.expect(165, 5, [25], fail=True)
    with pytest.raises((HomeAssistantError, BleakError)):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert _payloads(stirrer, 5)
    assert "master_address" not in entry.data


@pytest.mark.integration
async def test_dose_storage_failure_reports_success_and_broadcasts(ha, proxy) -> None:
    """A completed dose remains published and broadcast when its accounting write fails."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    storage = Path(ha.config.path(".storage", f"chihiros_dosing_daily_totals_{PUMP.lower().replace(':', '_')}"))
    storage.unlink(missing_ok=True)
    storage.mkdir()
    try:
        with pytest.raises(HomeAssistantError, match="Dose succeeded.*local totals"):
            await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=1, ml=2)
        await ha.async_block_till_done()
        assert _payloads(pump, 27) == _payloads(stirrer, 27) == ["00 00 02 00 14"]
        assert ha.states.is_state(_entity(ha, entry, "sensor", "dosing_pump_1_dosed_today"), "2.0")
    finally:
        storage.rmdir()


@pytest.mark.integration
async def test_calibration_dose_storage_failure_is_not_ambiguous(ha, proxy) -> None:
    """A confirmed test dose advances without offering a potentially dangerous retry."""
    pump = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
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
        result = await manager.async_configure(flow_id, {})
        assert result["step_id"] == "calibrate_accuracy"
        assert _payloads(pump, 27) == ["00 00 00 00 28"]
    finally:
        storage.rmdir()


@pytest.mark.integration
async def test_oversized_inactive_restore_does_not_touch_stirrer(ha, proxy) -> None:
    """An oversized inactive saved program is rejected before any slot is cleared."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    tracker = ha.data[DOMAIN][entry.entry_id].dosing_programming
    points = [{"start_hour": i // 60, "start_minute": i % 60, "volume_ml": 0} for i in range(49)]
    await tracker.async_record(0, {"active": False, "mode": "timer", "frequency": 127, "points": points})
    before = list(stirrer.writes)
    with pytest.raises(HomeAssistantError, match="Corrupt standalone"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert entry.data["master_address"] == PUMP
    assert stirrer.writes == before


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

    def reply(_frame: bytes) -> list[bytes]:
        if failing:
            raise BleakError("stirrer unavailable")
        return []

    stirrer.expect(165, 32, [0], respond=reply)
    with pytest.raises(HomeAssistantError, match="linked stirrers"):
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            address=PUMP,
            channel=1,
            mode="timer",
            points=[{"start": "08:30", "ml": 2.5}],
            daily_ml=2.5,
        )
    failing = False
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True)
    assert _payloads(stirrer, 21)[-1] == "00 03 08 1e 00 19"


@pytest.mark.integration
async def test_corrupt_standalone_schedule_does_not_clear_stirrer(ha, proxy) -> None:
    """Invalid saved standalone programming cannot clear linked hardware."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    tracker = ha.data[DOMAIN][entry.entry_id].dosing_programming
    await tracker.async_record(0, {"active": False, "mode": "timer", "points": []})
    before = list(stirrer.writes)
    with pytest.raises(HomeAssistantError, match="Corrupt standalone"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert entry.data["master_address"] == PUMP
    assert stirrer.writes == before
