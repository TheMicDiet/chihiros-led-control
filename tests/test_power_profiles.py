"""Offline power estimates, slider limits and CLI previews."""

import math

import pytest

from chihiros_led_control.power import ChannelPowerCurve
from chihiros_led_control.power_profiles import POWER_PROFILES, get_power_profile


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
    """Forward power and display wattage match the app; available levels remain safe."""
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

    # The linear inverse can be more restrictive than the forward curve.
    avail = pro30.available_levels({0: 140, 2: 140, 3: 100})
    assert avail[1] == 22
    assert not pro30.estimate_power({0: 140, 1: 23, 2: 140, 3: 100}).exceeds_limit


@pytest.mark.unit
def test_slider_inverse_rounds_half_levels_up() -> None:
    """The first level has a hard minimum; both inverse segments use Dart rounding."""
    curve = ChannelPowerCurve(1, 1, 1, 100, 140, 140)
    for budget, level in ((0.99, 0), (1.0, 1), (1.5, 2), (100.5, 101), (139.5, 140)):
        assert curve.max_level_for_budget(budget) == level


@pytest.mark.unit
def test_nonlinear_curve_capped_at_100_has_no_high_segment() -> None:
    """A non-linear channel capped at 100 avoids dividing by zero in minimum_watts."""
    curve = ChannelPowerCurve(1, 1, 1, 100, 100, 100)
    assert len(curve.minimum_watts) == 101
    assert curve.max_level_for_budget(150.0) == 100


@pytest.mark.unit
@pytest.mark.parametrize(
    ("blend", "watts"),
    [
        ((100, 100, 100, 100), 138),
        ((68, 120, 100, 100), 138),
        ((140, 137, 2, 0), 140),
        ((58, 140, 140, 11), None),
        ((47, 100, 100, 140), None),
        ((100, 0, 0, 0), 45),
        ((0, 100, 0, 0), 60),
        ((0, 0, 100, 0), 31),
        ((100, 0, 0, 100), 67),
        ((50, 50, 50, 50), 67),
    ],
)
def test_wrgb_pro_120_reported_blends(blend: tuple[int, ...], watts: int | None) -> None:
    """Match the accepted blends and recorded wattages from issue #177."""
    estimate = POWER_PROFILES["DYWPR120"].estimate_power(dict(enumerate(blend)))
    assert not estimate.exceeds_limit
    if watts is not None:
        assert estimate.display_watts == watts


@pytest.mark.unit
def test_vivid3_linear_power_and_fan_display() -> None:
    """Fan detection changes only the display scale, never the available channels."""
    vivid = POWER_PROFILES["DYVVD3"]
    assert vivid.available_levels({}) == {0: 130, 1: 130, 2: 145, 3: 250}
    levels = {0: 130, 1: 100, 2: 100, 3: 0}
    assert vivid.available_levels(levels)[3] == 50
    assert not vivid.estimate_power({**levels, 3: 50}).exceeds_limit
    assert vivid.estimate_power({**levels, 3: 51}).exceeds_limit
    normal = vivid.estimate_power(levels, fan_present=True)
    lower = vivid.estimate_power(levels, fan_present=False)
    assert vivid.estimate_power(levels) == lower
    assert normal.raw_watts == lower.raw_watts == pytest.approx(138.8256)
    assert normal.used_watts == lower.used_watts == 140
    assert (normal.display_watts, normal.max_show_power) == (166, 180)
    assert (lower.display_watts, lower.max_show_power) == (102, 110)
    assert not normal.exceeds_limit and not lower.exceeds_limit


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

    args = ["power-status", "DYVVD3", "100", "100", "100", "0"]
    for flags, display in (([], "94 / 110 W"), (["--fan-present"], "152 / 180 W")):
        vvd3 = runner.invoke(app, args + flags)
        assert vvd3.exit_code == 0, vvd3.output
        assert f"display_watts: {display}" in vvd3.output
        assert "exceeds_limit: False" in vvd3.output

    unsupported = runner.invoke(app, ["power-status", "DYWRGB", "100", "100", "100"])
    assert unsupported.exit_code != 0
