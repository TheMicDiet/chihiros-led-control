"""Dynamic power math, vendor slider limits and overdrive range tests."""

from __future__ import annotations

import asyncio
import math
from datetime import datetime

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices import ChihirosDevice
from chihiros_led_control.devices.led import LedSchedule
from chihiros_led_control.power import POWER_PROFILES, ChannelPowerCurve, get_power_profile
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
    assert curve.max_level_for_budget(0.99) == 0
    assert curve.max_level_for_budget(1.0) == 1
    assert curve.max_level_for_budget(1.5) == 2
    assert curve.max_level_for_budget(100.5) == 101
    assert curve.max_level_for_budget(139.5) == 140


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


@pytest.mark.component
async def test_device_enforcement_and_overdrive() -> None:
    """Reject over-budget writes before BLE transmission and allow safe overdrive."""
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

    await device.disconnect()


@pytest.mark.component
async def test_rounded_slider_blend_and_scene_without_redistribution() -> None:
    """Accept an app-reachable final step, but not the next step or arbitrary overdrive."""
    ble = ScriptedTransport(realtime=False, name="DYWPR120-test")
    lamp = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model(ble.name), transport=ble)
    await lamp.set_brightness([140, 137, 0, 0])
    assert lamp.available_levels[2] == 2
    await lamp.set_brightness({"blue": 2})
    assert lamp.channel_levels == {"red": 140, "green": 137, "blue": 2, "white": 0}
    assert lamp.power_estimate.display_watts == 140
    start, end = datetime(2026, 1, 1, 8), datetime(2026, 1, 1, 16)
    await lamp.replace_settings([LedSchedule(start, end, max_brightness=[140, 137, 2, 0])])
    assert any(frame[5] == 25 and frame[12:16] == bytes([140, 137, 2, 0]) for frame in ble.writes)
    ble.writes.clear()
    with pytest.raises(ValueError, match="exceed power limit"):
        await lamp.set_brightness([140, 137, 3, 0])
    with pytest.raises(ValueError, match="exceed power limit"):
        await lamp.replace_settings([LedSchedule(start, end, max_brightness=[140, 137, 3, 0])])
    assert not ble.writes
    await lamp.disconnect()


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


@pytest.mark.component
async def test_partial_writes_share_one_budget() -> None:
    """Queued partial updates must include the preceding write in their budget."""
    ble = ScriptedTransport(realtime=False, name="DYWPR120-test")
    lamp = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model(ble.name), transport=ble)
    hold = ble.pause("write", mode=7)
    first = asyncio.create_task(lamp.set_brightness({"red": 140}))
    await hold.wait()
    second = asyncio.create_task(lamp.set_brightness({"green": 140}))
    hold.release.set()
    await first
    with pytest.raises(ValueError, match="exceed power limit"):
        await second
    assert lamp.channel_levels == {"red": 140, "green": 0, "blue": 0, "white": 0}
    writes = [frame[6:-1] for frame in ble.writes if frame[5] == 7]
    assert sorted(writes[:-1]) == [b"\x01\x00", b"\x02\x00", b"\x03\x00"]
    assert writes[-1] == b"\x00\x8c"
    await lamp.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("transition", ["unknown", "reconnect", "retry"])
async def test_manual_transition_limits_every_frame(transition: str) -> None:
    """A retained overdrive blend must stay safe even if a write stops after any channel."""
    ble = ScriptedTransport(realtime=False, name="DYWPR120-test")
    lamp = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model(ble.name), transport=ble)
    profile = POWER_PROFILES["DYWPR120"]
    retained = dict(enumerate([68, 120, 100, 100]))
    levels = dict.fromkeys(retained, 0)
    if transition != "unknown":
        await lamp.turn_off()
    if transition == "reconnect":
        await lamp.disconnect()
    if transition != "retry":
        levels.update(retained)

    def apply(frame: bytes) -> list[bytes]:
        channel, level = frame[6:-1]
        levels[channel] = level
        profile.validate_levels(levels)
        if transition == "retry" and ble.connections == 1 and level:
            # Another client changed the lamp before the next connection.
            levels.update(retained)
            raise BleakError("connection lost")
        return []

    ble.expect(90, 7, respond=apply)
    await lamp.set_brightness([100] * 4)
    assert levels == dict.fromkeys(retained, 100)
    await lamp.disconnect()


@pytest.mark.component
async def test_manual_estimate_requires_known_levels() -> None:
    """A submitted but interrupted write, reconnect or automatic program loses the estimate."""
    ble = ScriptedTransport(realtime=False, name="DYWPR120-test")
    lamp = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model(ble.name), transport=ble)
    await lamp.turn_on()
    hold = ble.pause("write", mode=7)
    pending = asyncio.create_task(lamp.turn_off())
    await hold.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert lamp.power_estimate is None
    await lamp.turn_off()
    assert lamp.power_estimate.display_watts == 0
    await lamp.disconnect()
    await lamp.query_status()
    assert lamp.power_estimate is None
    await lamp.turn_on()
    await lamp.enable_auto_mode()
    assert lamp.power_estimate is None
    assert lamp.available_levels is None
    await lamp.disconnect()


@pytest.mark.component
async def test_unverified_overdrive_and_incomplete_curve_rejected() -> None:
    """Neither an unprofiled alias nor an incremental point can bypass validation."""
    for name in ("DYNCRGB-test", "DYWPR120-test"):
        ble = ScriptedTransport(realtime=False, name=name)
        lamp = ChihirosDevice(ScriptedBLEDevice(name, ble.address), detect_model(name), transport=ble)
        if name.startswith("DYNCRGB"):
            with pytest.raises(ValueError, match="100"):
                await lamp.set_brightness({"red": 101})
        else:
            with pytest.raises(ValueError, match="complete curve"):
                await lamp.set_auto_point(0, 480, 140)
        assert not ble.writes
        await lamp.disconnect()
