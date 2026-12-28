"""Dynamic power-limit math, overdrive ranges, and Option A enforcement tests."""

from __future__ import annotations

import math
from datetime import datetime

import pytest

from chihiros_led_control.devices import ChihirosDevice
from chihiros_led_control.devices.led import LedSchedule
from chihiros_led_control.power import POWER_PROFILES, get_power_profile
from chihiros_led_control.registry import detect_model
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


@pytest.mark.unit
def test_power_profile_resolution_and_cloud_overrides() -> None:
    """Profiles resolve by longest prefix and use cloud calibration for DYNCRGP/DYNXSP."""
    assert get_power_profile("DYWPRO30-ABC") is POWER_PROFILES["DYWPRO30"]
    assert get_power_profile("DYWPR120-XYZ") is POWER_PROFILES["DYWPR120"]
    assert get_power_profile("DYWRGB-123") is None

    # Cloud values override stale offline DeviceInfo.powerArg entries.
    ncrgp = POWER_PROFILES["DYNCRGP"]
    assert (ncrgp.max_power, ncrgp.max_show_power) == (17, 20)

    nxsp = POWER_PROFILES["DYNXSP"]
    assert (nxsp.max_power, nxsp.max_show_power, nxsp.power_constant, nxsp.power_loss) == (75, 75, 0.23, 0.92)


@pytest.mark.unit
def test_used_power_calc_matches_app_formula() -> None:
    """Forward power, ceil rounding, display wattage, and linear inverse match Chihiros app."""
    pro30 = POWER_PROFILES["DYWPRO30"]
    # Zero levels produce zero used and display wattage.
    zero = pro30.estimate_power({0: 0, 1: 0, 2: 0, 3: 0})
    assert (zero.raw_watts, zero.used_watts, zero.display_watts) == (0.0, 0, 0)
    assert not zero.exceeds_limit

    # Single channel overdrive (level 140 on red: 21.46 * 0.585 = 12.5541 W)
    est = pro30.estimate_power({0: 140, 1: 0, 2: 0, 3: 0})
    expected_raw = 21.46 * 0.585
    expected_used = math.ceil((expected_raw + 2.0) * 1.09)
    expected_display = math.ceil(expected_used / 36 * 37)
    assert est.raw_watts == pytest.approx(expected_raw)
    assert est.used_watts == expected_used
    assert est.display_watts == expected_display
    assert not est.exceeds_limit

    avail = pro30.available_levels({0: 140, 2: 140, 3: 100})
    assert 0 < avail[1] < 140

    # Linear inverse matches exact app formula for channel 1 given remaining budget.
    est_partial = pro30.estimate_power({0: 140, 2: 140, 3: 100})
    ch1 = pro30.channels[1]
    p1 = ch1.v1 * (ch1.i100 / 100.0)
    p100 = ch1.v100 * ch1.i100
    p_max = ch1.v_max * ch1.i_max
    budget = est_partial.remaining_raw_watts
    if budget >= p100:
        expected_ch1 = min(140, 100 + round((budget - p100) / ((p_max - p100) / 40.0)))
    else:
        expected_ch1 = 1 + round((budget - p1) / ((p100 - p1) / 99.0))
    assert avail[1] == expected_ch1


@pytest.mark.unit
def test_vivid3_dual_budget_and_curve_key_separation() -> None:
    """DYVVD3 uses curve_max_level=140 for ch 0-2 while clamping maxima to 130/130/145/250."""
    vvd3 = POWER_PROFILES["DYVVD3"]
    assert vvd3.supports_lower_power_mode
    assert [vvd3.channels[i].max_level for i in range(4)] == [130, 130, 145, 250]
    assert [vvd3.channels[i]._effective_curve_max for i in range(4)] == [140, 140, 140, 250]

    normal = vvd3.estimate_power({0: 130, 1: 100, 2: 100, 3: 0}, lower_power_mode=False)
    lower = vvd3.estimate_power({0: 130, 1: 100, 2: 100, 3: 0}, lower_power_mode=True)
    assert (normal.max_power, normal.max_show_power) == (152, 180)
    assert (lower.max_power, lower.max_show_power) == (92, 110)
    assert not normal.exceeds_limit
    assert lower.exceeds_limit


@pytest.mark.component
async def test_device_option_a_enforcement_and_overdrive() -> None:
    """Option A rejects over-budget writes before BLE transmission and allows safe overdrive."""
    transport = ScriptedTransport(realtime=False, name="DYWPRO30-test")
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address),
        detect_model(transport.name),
        transport=transport,
    )
    assert device.model.spec.max_level(0) == 140

    # Safe single-channel overdrive succeeds and tracks power_estimate.
    await device.set_brightness({"red": 140})
    assert device.power_estimate is not None
    assert device.power_estimate.used_watts == math.ceil((21.46 * 0.585 + 2.0) * 1.09)

    writes_before = len(transport.writes)
    with pytest.raises(ValueError, match="exceed power limit"):
        await device.set_brightness([140, 140, 140, 140])
    assert len(transport.writes) == writes_before

    # Schedule entries also reject over-budget combinations.
    now = datetime(2026, 1, 1, 8, 0)
    end = datetime(2026, 1, 1, 16, 0)
    with pytest.raises(ValueError, match="exceed power limit"):
        await device.replace_settings([LedSchedule(now, end, max_brightness=[140, 140, 140, 140])])
    assert len(transport.writes) == writes_before

    # Non-dual-budget models reject set_lower_power_mode.
    with pytest.raises(ValueError, match="lower power mode"):
        device.set_lower_power_mode(True)

    await device.disconnect()


@pytest.mark.unit
def test_cli_power_status() -> None:
    """CLI power-status prints exact app wattage and dynamic available levels."""
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from chihiros_led_control.cli import app

    runner = CliRunner()
    result = runner.invoke(app, ["power-status", "DYWPR120", "100", "100", "100", "100"])
    assert result.exit_code == 0, result.output
    assert "display_watts: 138 / 138 W" in result.output
    assert "used_watts: 127 / 127 W" in result.output
    assert "exceeds_limit: False" in result.output

    vvd3 = runner.invoke(app, ["power-status", "DYVVD3", "100", "100", "100", "0", "--lower-power"])
    assert vvd3.exit_code == 0, vvd3.output
    assert "110 W" in vvd3.output
    assert "exceeds_limit: True" in vvd3.output

    unsupported = runner.invoke(app, ["power-status", "DYWRGB", "100", "100", "100"])
    assert unsupported.exit_code != 0


@pytest.mark.component
@pytest.mark.parametrize(
    "name",
    ["DYWPRO30-t", "DYWPRO45-t", "DYWPRO60-t", "DYWPRO80-t", "DYWPRO90-t", "DYWPR120-t", "DYSL60-t", "DYVVD3-t"],
)
async def test_turn_on_stays_within_power_limit(name: str) -> None:
    """turn_on() selects the highest safe uniform level <= 100 on all power-limited models."""
    transport = ScriptedTransport(realtime=False, name=name)
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address),
        detect_model(name),
        transport=transport,
    )
    await device.turn_on()
    assert device.power_estimate is not None
    assert not device.power_estimate.exceeds_limit
    await device.disconnect()
