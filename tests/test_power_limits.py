"""Dynamic power limits and overdrive through the BLE driver."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices import ChihirosDevice
from chihiros_led_control.devices.led import LedSchedule
from chihiros_led_control.models import LedControllerMode
from chihiros_led_control.power import ChannelPowerCurve, LedPowerProfile
from chihiros_led_control.power_profiles import POWER_PROFILES
from chihiros_led_control.registry import FALLBACK, detect_model
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


def _device(name: str) -> tuple[ChihirosDevice, ScriptedTransport]:
    transport = ScriptedTransport(realtime=False, name=name)
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address), detect_model(name), transport=transport
    )
    return device, transport


@pytest.mark.unit
@pytest.mark.parametrize("code", POWER_PROFILES)
def test_overdrive_maxima_match_calibration(code: str) -> None:
    """Every advertised variant accepts its calibrated maxima and rejects the next level."""
    spec = detect_model(f"{code}-test").spec
    for channel, curve in POWER_PROFILES[code].channels.items():
        spec.validate_level(channel, curve.max_level)
        with pytest.raises(ValueError):
            spec.validate_level(channel, curve.max_level + 1)


@pytest.mark.component
@pytest.mark.parametrize("name", ["unknown", "DYNCRGB-test", "DYVVD3-test"])
async def test_explicit_calibrated_model_rejects_mismatched_names(name: str) -> None:
    """An explicit overdrive model cannot bypass its name-specific calibration."""
    ble = ScriptedTransport(realtime=False, name=name)
    with pytest.raises(ValueError, match="calibrated profile"):
        ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model("DYWPR120-test"), transport=ble)
    assert not ble.writes


@pytest.mark.component
async def test_calibrated_name_selects_only_supported_channels() -> None:
    """Autodetect a calibrated RGB lamp; an explicit generic WRGB model cannot override it."""
    ble = ScriptedTransport(realtime=False, name="DYNCRGP-test")
    peripheral = ScriptedBLEDevice(ble.name, ble.address)
    with pytest.raises(ValueError, match="calibrated profile"):
        ChihirosDevice(peripheral, FALLBACK, transport=ble)
    lamp = ChihirosDevice(peripheral, transport=ble)
    with pytest.raises(ValueError, match="Color not supported: white"):
        await lamp.set_brightness({"red": 10, "green": 20, "blue": 30, "white": 0})
    assert not ble.writes

    await lamp.set_brightness([10, 20, 30])
    assert sorted(frame[6:8] for frame in ble.writes if frame[5] == 7) == [
        b"\x00\x0a",
        b"\x01\x14",
        b"\x02\x1e",
    ]
    await lamp.disconnect()


@pytest.mark.component
async def test_explicit_calibrated_model_accepts_other_calibrated_variant() -> None:
    """Models shared by several calibrated advertised codes use the actual variant."""
    ble = ScriptedTransport(realtime=False, name="DYWPRO30-test")
    lamp = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model("DYWPR120-test"), transport=ble)
    await lamp.set_brightness([140, 0, 0, 0])
    estimate = lamp.power_estimate
    assert (estimate.used_watts, estimate.display_watts) == (16, 17)
    await lamp.disconnect()


@pytest.mark.component
async def test_device_enforcement_and_overdrive() -> None:
    """Reject over-budget writes before BLE transmission and allow safe overdrive."""
    device, transport = _device("DYWPRO30-test")
    assert device.model.spec.max_level(0) == 140

    # Safe single-channel overdrive succeeds and tracks power_estimate.
    await device.set_brightness([140, 0, 0, 0])
    assert device.power_estimate is not None
    assert device.power_estimate.used_watts == 16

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
    lamp, ble = _device("DYWPR120-test")
    await lamp.set_brightness([140, 137, 0, 0])
    assert lamp.available_levels[2] == 2
    ble.writes.clear()
    await lamp.set_brightness({"blue": 2})
    assert [frame[6:8] for frame in ble.writes if frame[5] == 7] == [b"\x02\x02"]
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


@pytest.mark.component
@pytest.mark.parametrize(
    "name",
    ["DYWPRO30-t", "DYWPRO45-t", "DYWPRO60-t", "DYWPRO80-t", "DYWPRO90-t", "DYWPR120-t", "DYSL60-t", "DYVVD3-t"],
)
async def test_turn_on_stays_within_power_limit(name: str) -> None:
    """turn_on() selects the highest safe uniform level <= 100 on all power-limited models."""
    device, _ = _device(name)
    await device.turn_on()
    assert device.power_estimate is not None
    assert not device.power_estimate.exceeds_limit
    await device.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("baseline", ["cold", "auto", "reconnect", "cancelled"])
async def test_partial_write_rejects_unknown_blend_without_frames(baseline: str) -> None:
    """A partial edit cannot replace an unknown blend, even after losing its connection."""
    lamp, ble = _device("DYWPR120-test")
    if baseline != "cold":
        await lamp.set_brightness([20, 30, 40, 50])
        if baseline == "auto":
            await lamp.enable_auto_mode()
        elif baseline == "reconnect":
            await lamp.disconnect()
        else:
            hold = ble.pause("write", mode=7)
            pending = asyncio.create_task(lamp.set_brightness({"green": 0}))
            await hold.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
    ble.writes.clear()

    with pytest.raises(ValueError, match="provide all channel levels"):
        await lamp.set_brightness({"red": 0})
    assert not ble.writes
    assert lamp.channel_levels == {}
    await lamp.disconnect()


@pytest.mark.component
async def test_partial_writes_share_one_budget() -> None:
    """Queued partial updates must include the preceding write in their budget."""
    lamp, ble = _device("DYWPR120-test")
    hold = ble.pause("write", mode=7)
    first = asyncio.create_task(lamp.set_brightness([140, 0, 0, 0]))
    await hold.wait()
    second = asyncio.create_task(lamp.set_brightness({"green": 140}))
    hold.release.set()
    await first
    with pytest.raises(ValueError, match="exceed power limit"):
        await second
    assert lamp.channel_levels == {"red": 140, "green": 0, "blue": 0, "white": 0}
    writes = [frame[6:-1] for frame in ble.writes if frame[5] == 7]
    assert writes == [b"\x01\x00", b"\x02\x00", b"\x03\x00", b"\x00\x8c"]
    await lamp.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("transition", ["cold", "warm", "reconnect", "after_query", "retry"])
async def test_manual_writes_never_blank_channels(transition: str) -> None:
    """A daylight step sends only the requested levels and one mode switch per attempt."""
    lamp, ble = _device("DYU1500-test")
    if transition != "cold":
        await lamp.set_brightness([30, 30, 30, 30])
    if transition in ("reconnect", "after_query"):
        await lamp.disconnect()
        if transition == "after_query":
            await lamp.query_status()
    if transition == "retry":
        await lamp.disconnect()

        def fail_first_write(_frame: bytes) -> list[bytes]:
            if ble.connections == 2:
                raise BleakError("connection lost")
            return []

        ble.expect(90, 7, respond=fail_first_write)
    ble.writes.clear()

    await lamp.set_brightness([31, 31, 31, 31])
    writes = [frame[6:8] for frame in ble.writes if frame[5] == 7]
    if transition == "retry":
        assert writes[0] == writes[1]
        writes = writes[1:]
    assert sorted(writes) == [bytes([ch, 31]) for ch in range(4)]
    assert sum(frame[5:7] == bytes([5, 11]) for frame in ble.writes) == (2 if transition == "retry" else 1)
    assert lamp.channel_levels == {"red": 31, "green": 31, "blue": 31, "white": 31}
    await lamp.disconnect()


@pytest.mark.component
@pytest.mark.parametrize(
    ("name", "target"),
    [
        ("DYU1500-test", [40] * 4),
        ("DYU1500-test", [99] * 4),
        ("DYU1500-test", [140, 40, 35, 40]),
        ("DYWPR120-test", [100] * 4),
        ("DYWPR120-test", [140, 137, 2, 0]),
        ("DYVVD3-test", [20, 20, 20, 250]),
    ],
)
async def test_daylight_step_after_idle_timeout(name: str, target: list[int]) -> None:
    """Even at maximum output, an idle reconnect sends only final channel values."""
    ble = ScriptedTransport(realtime=False, name=name, idle_disconnect_delay=0.005)
    lamp = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
    hold = ble.pause("disconnect")
    try:
        await lamp.set_brightness([max(0, level - 1) for level in target])
        await asyncio.wait_for(hold.wait(), 5)
        ble.writes.clear()
        hold.release.set()
        await lamp.set_brightness(target)
        assert ble.connections == 2
        assert sum(frame[5:7] == bytes([5, 11]) for frame in ble.writes) == 1
        assert sorted(frame[6:8] for frame in ble.writes if frame[5] == 7) == [
            bytes([ch, level]) for ch, level in enumerate(target)
        ]
    finally:
        hold.release.set()
        await lamp.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("reconnect", ["schedule", "schedule_retry", "waiting_query"])
async def test_reconnect_invalidates_manual_baseline(reconnect: str) -> None:
    """A reconnecting schedule or query clears the cached manual blend."""
    lamp, ble = _device("DYWPR120-test")
    await lamp.turn_off()
    await lamp.disconnect()

    if reconnect == "waiting_query":
        hold = ble.pause("subscribe")
        query = asyncio.create_task(lamp.query_status())
        await hold.wait()
        pending = asyncio.create_task(lamp.set_brightness({"green": 10}))
        await asyncio.sleep(0)
        hold.release.set()
        await query
        with pytest.raises(ValueError, match="provide all channel levels"):
            await pending
        assert lamp.channel_levels == {}
    else:
        if reconnect == "schedule_retry":

            def fail_first_reset(_frame: bytes) -> list[bytes]:
                if ble.connections == 2:
                    raise BleakError("connection lost")
                return []

            ble.expect(90, 5, [5, 255, 255], respond=fail_first_reset)
        await lamp.reset_auto_curve()
        assert lamp.channel_levels == {}
    ble.writes.clear()
    await lamp.set_brightness([100] * 4)
    assert sorted(frame[6:8] for frame in ble.writes if frame[5] == 7) == [bytes([ch, 100]) for ch in range(4)]

    assert lamp.channel_levels == {"red": 100, "green": 100, "blue": 100, "white": 100}
    await lamp.disconnect()


@pytest.mark.component
@pytest.mark.parametrize(
    ("name", "old", "target"),
    [
        ("DYWPR120-test", [68, 120, 100, 100], [100] * 4),
        ("DYVVD3-test", [0, 130, 145, 0], [130, 0, 145, 0]),
        ("DYVVD3-test", [130, 130, 0, 0], [95] * 4),
    ],
)
@pytest.mark.parametrize("transition", ["cold", "warm", "reconnect", "retry"])
async def test_manual_frames_remain_power_safe(name: str, old: list[int], target: list[int], transition: str) -> None:
    """Every emitted channel update is safe, including after an interrupted attempt."""
    lamp, ble = _device(name)
    if transition != "cold":
        await lamp.set_brightness(old if transition == "warm" else [0] * 4)
    if transition == "reconnect":
        await lamp.disconnect()
    if transition == "retry":

        def fail_once(_frame: bytes) -> list[bytes]:
            if ble.connections == 1:
                raise BleakError("connection lost")
            return []

        ble.expect(90, 7, respond=fail_once)
    ble.writes.clear()
    await lamp.set_brightness(target)
    levels = dict(enumerate(old if transition != "retry" else [0] * 4))
    for frame in ble.writes:
        if frame[5] == 9 and transition == "retry":
            # A different controller changed the blend before the second connection.
            levels.update(enumerate(old))
        if frame[5] == 7:
            assert frame[7] == target[frame[6]]
            levels[frame[6]] = frame[7]
            lamp.power_profile.validate_levels(levels)
    assert levels == dict(enumerate(target))
    assert sum(frame[5] == 7 for frame in ble.writes) == (5 if transition == "retry" else 4)
    await lamp.disconnect()


@pytest.mark.component
async def test_clock_reconnect_invalidates_queued_partial_blend() -> None:
    """A partial update queued behind a reconnect cannot use a previous connection's levels."""
    lamp, ble = _device("DYWPR120-test")
    await lamp.turn_off()
    await lamp.disconnect()
    ble.writes.clear()
    hold = ble.pause("subscribe")
    clock = asyncio.create_task(lamp.sync_clock())
    await hold.wait()
    manual = asyncio.create_task(lamp.set_brightness({"red": 10}))
    await asyncio.sleep(0)
    hold.release.set()
    await clock
    with pytest.raises(ValueError, match="provide all channel levels"):
        await manual
    assert not any(frame[5] == 7 for frame in ble.writes)
    await lamp.disconnect()


@pytest.mark.component
async def test_manual_estimate_requires_known_levels() -> None:
    """A submitted but interrupted write, reconnect or automatic program loses the estimate."""
    lamp, ble = _device("DYWPR120-test")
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
@pytest.mark.parametrize("name", ["DYNCRGB-test", "DYWPR120-test"])
async def test_unverified_overdrive_and_incomplete_curve_rejected(name: str) -> None:
    """Neither an unprofiled alias nor an incremental point can bypass validation."""
    lamp, ble = _device(name)
    if name.startswith("DYNCRGB"):
        with pytest.raises(ValueError, match="100"):
            await lamp.set_brightness({"red": 101})
    else:
        with pytest.raises(ValueError, match="complete curve"):
            await lamp.set_auto_point(0, 480, 140)
    assert not ble.writes
    await lamp.disconnect()


@pytest.mark.component
async def test_enable_auto_mode_preserves_levels_before_submission() -> None:
    """Manual levels and power estimate remain until auto mode actually submits its switch frame."""
    lamp, ble = _device("DYWPR120-test")
    await lamp.set_brightness([140, 0, 0, 0])
    expected_levels = dict(lamp.channel_levels)
    expected_watts = lamp.power_estimate.display_watts

    # Runtime frame reporting firmware 19 (below scene_min_firmware=20).
    ble.notify(bytes([0x5B, 19, 0, 0, 0, 0x0A, 0, 0]))
    with pytest.raises(ValueError, match="firmware"):
        await lamp.enable_auto_mode(controller_mode=LedControllerMode.SCENE)
    assert lamp.channel_levels == expected_levels
    assert lamp.power_estimate.display_watts == expected_watts

    # Cancelling while frame 0 (set_time) is paused never reaches frame 1 (mode switch).
    ble.notify(bytes([0x5B, 27, 0, 0, 0, 0x0A, 0, 0]))
    hold = ble.pause("write", mode=9)
    pending = asyncio.create_task(lamp.enable_auto_mode(controller_mode=LedControllerMode.SCENE))
    await hold.wait()
    assert lamp.channel_levels == expected_levels
    assert lamp.power_estimate.display_watts == expected_watts
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert lamp.channel_levels == expected_levels
    assert lamp.power_estimate.display_watts == expected_watts
    await lamp.disconnect()


@pytest.mark.unit
def test_safe_curve_upload_incremental_matches_prefix_safety_and_is_fast() -> None:
    """Dense overdrive curves preserve safe caller order quickly and reorder unsafe prefixes."""
    import time

    from chihiros_led_control.power_profiles import get_power_profile

    profile = get_power_profile("DYWPR120-test")
    assert profile is not None
    # Valid dense overdrive curve: channel 0 fills every minute at 0 except minute 0 at 140;
    # channel 1 has 100 at minute 720, so simultaneous peaks exceed the budget while every prefix is safe.
    safe_points = [(0, m, 140 if m == 0 else 0) for m in range(1440)] + [(1, 720, 100)]
    start = time.monotonic()
    result = profile.safe_curve_upload(safe_points)
    elapsed = time.monotonic() - start
    assert result == safe_points
    assert elapsed < 0.5

    # Prefix [(0, 0, 140), (1, 720, 140), (2, 720, 140)] keeps all three channels high simultaneously.
    unsafe_points = [(0, 0, 140), (1, 720, 140), (2, 720, 140), (0, 720, 0), (1, 0, 0), (2, 0, 0)]
    assert not profile.exceeds_limit({0: 140, 1: 0, 2: 0})
    assert not profile.exceeds_limit({0: 0, 1: 140, 2: 140})
    assert profile.exceeds_limit({0: 140, 1: 140, 2: 140})
    assert profile.safe_curve_upload(unsafe_points) == sorted(unsafe_points, key=lambda point: point[2])


@pytest.mark.unit
def test_linear_budget_rounding_matches_estimate_for_blends_and_uploads() -> None:
    """A rounded-down running total must not admit an unsafe blend or upload prefix."""
    curve = ChannelPowerCurve(10, 10, 10, 1, 1, 100, linear=True)
    profile = LedPowerProfile(10, 10, 0, 0, dict.fromkeys(range(4), curve))
    levels = {0: 97, 1: 1, 2: 1, 3: 1}
    points = [(ch, 0 if ch == 0 else 720, level) for ch, level in levels.items()]
    assert profile.estimate_power(levels).exceeds_limit
    with pytest.raises(ValueError, match="exceed power limit"):
        profile.validate_levels(levels)
    with pytest.raises(ValueError, match="exceed power limit"):
        profile.validate_curve(points)
    staggered = [*points, (0, 720, 0), (1, 0, 0)]
    assert profile.safe_curve_upload(staggered) == sorted(staggered, key=lambda point: point[2])


@pytest.mark.unit
def test_power_profile_curve_methods_handle_out_of_range_levels() -> None:
    """Direct LedPowerProfile curve helpers validate high levels and treat negative levels as 0 W."""
    from chihiros_led_control.power_profiles import POWER_PROFILES

    profile = POWER_PROFILES["DYWPRO30"]
    with pytest.raises(ValueError, match="exceed power limit"):
        profile.validate_curve([(0, 0, 200), (1, 0, 100)])

    # Negative levels must compute 0 W (never wrap via pt[-1] to max watts) across seeded/lazy/eager paths.
    points = [(0, 0, 140), (0, 60, -1), (1, 0, 0), (1, 60, 140), (2, 0, 0), (2, 60, 140), (3, 0, 0), (3, 60, 0)]
    assert profile.exceeds_limit({0: 140, 1: 140, 2: 140})
    assert not profile.exceeds_limit({0: -1, 1: 140, 2: 140})
    assert profile.safe_curve_upload(points) == points
