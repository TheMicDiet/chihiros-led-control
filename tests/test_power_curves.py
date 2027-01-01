"""Power safety for custom curves through the public LED device API."""

from __future__ import annotations

import pytest
from bleak.exc import BleakError

from chihiros_led_control.devices import ChihirosDevice
from chihiros_led_control.registry import detect_model
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


def _device(name: str) -> tuple[ChihirosDevice, ScriptedTransport]:
    transport = ScriptedTransport(realtime=False, name=name)
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address), detect_model(name), transport=transport
    )
    return device, transport


@pytest.mark.component
@pytest.mark.parametrize(
    "points",
    [
        [(channel, 480, 140) for channel in range(4)],
        [(0, 480, 140), (0, 720, 0), (1, 481, 140), (1, 721, 0), (2, 482, 140), (3, 483, 140)],
        [(0, 1430, 140), (0, 720, 0), (1, 10, 140), (1, 730, 0), (2, 20, 140), (3, 30, 140)],
    ],
    ids=["simultaneous", "staggered", "midnight"],
)
async def test_unsafe_curve_rejected_before_writes(points: list[tuple[int, int, int]]) -> None:
    """Reject simultaneous and interpolated peaks before resetting the lamp."""
    device, transport = _device("DYWPRO30-test")
    with pytest.raises(ValueError, match="exceed power limit"):
        await device.set_auto_curve(points)
    assert not transport.writes
    await device.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("minute", [480, 1920, 2880])
async def test_duplicate_daily_points_rejected_before_writes(minute: int) -> None:
    """Reject conflicting levels for the same minute of the daily cycle."""
    device, transport = _device("DYWPRO30-test")
    first = minute % 1440
    with pytest.raises(ValueError, match="Duplicate"):
        await device.set_auto_curve([(0, first, 20), (0, minute, 30)])
    assert not transport.writes
    await device.disconnect()


@pytest.mark.component
async def test_rounded_curve_across_midnight() -> None:
    """Fractional levels round to nearest, not up, and exact ties advance both channels."""
    device, transport = _device("DYWPR120-test")
    # Odd-length fades never reach 137 green and 3 blue together.
    points = [(0, 1439, 140), (1, 1439, 137), (1, 2, 136), (2, 1439, 2), (2, 2, 3)]
    await device.set_auto_curve(points)
    assert bytes([2, 0, 2, 3]) in [frame[6:-1] for frame in transport.writes if frame[5] == 6]
    transport.writes.clear()
    # With a two-minute fade, midnight is exactly halfway: 136.5 and 2.5.
    with pytest.raises(ValueError, match="exceed power limit"):
        await device.set_auto_curve([(ch, 1 if minute == 2 else minute, level) for ch, minute, level in points])
    assert not transport.writes
    await device.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("interrupt", [False, True])
async def test_vivid_curve_partial_upload_stays_within_budget(interrupt: bool) -> None:
    """A missing final zero must not leave the blue peak active alongside red and green."""
    device, transport = _device("DYVVD3-test")
    points = [(0, 480, 130), (0, 720, 0), (1, 480, 130), (1, 720, 0), (2, 720, 145), (2, 480, 0)]
    if interrupt:
        transport.expect(90, 6, [2, 12, 0, 145], fail=True)
        with pytest.raises(BleakError, match="scripted write failure"):
            await device.set_auto_curve(points)
    else:
        await device.set_auto_curve(points)
    await device.disconnect()

    installed = {}
    attempts = 0
    for frame in transport.writes:
        if frame[5:7] == bytes([5, 5]):
            installed.clear()
        elif frame[5] == 6:
            channel, hour, minute, level = frame[6:-1]
            installed[(channel, hour * 60 + minute)] = level
            device.power_profile.validate_curve([(ch, minute, value) for (ch, minute), value in installed.items()])
            if level == 145:
                attempts += 1
    assert attempts == (3 if interrupt else 1)
    assert installed == ({} if interrupt else {(ch, minute): level for ch, minute, level in points})


@pytest.mark.component
async def test_vivid_safe_curve_preserves_caller_order() -> None:
    """A safe, non-monotone upload keeps the caller's order even with staggered peaks."""
    device, transport = _device("DYVVD3-test")
    points = [(0, 480, 130), (0, 720, 0), (1, 480, 130), (1, 720, 0), (2, 480, 0), (2, 720, 145)]
    await device.set_auto_curve(points)
    assert [frame[6:-1] for frame in transport.writes if frame[5] == 6] == [
        bytes((channel, minute // 60, minute % 60, level)) for channel, minute, level in points
    ]
    await device.disconnect()


@pytest.mark.component
async def test_vivid_curve_uses_linear_budget() -> None:
    """Use the VIVID III linear envelope even before receiving a fan report."""
    device, transport = _device("DYVVD3-test")
    points = [(0, 480, 130), (1, 481, 100), (2, 482, 100)]
    with pytest.raises(ValueError, match="exceed power limit"):
        await device.set_auto_curve([*points, (3, 483, 51)])
    assert not transport.writes
    await device.set_auto_curve([*points, (3, 483, 50)])
    assert next(frame[6:-1] for frame in reversed(transport.writes) if frame[5] == 6) == bytes([3, 8, 3, 50])
    await device.disconnect()
