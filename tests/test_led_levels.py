"""Model-unit LED ranges and scaling through the production BLE transport."""

from __future__ import annotations

import pytest

from chihiros_led_control.devices import ChihirosDevice
from chihiros_led_control.models import WHITE_CHANNELS, DeviceModel, LedLevelScale, LedSpec
from chihiros_led_control.protocol.led import parse_notification
from chihiros_led_control.protocol.notifications import SchedulePoint, ScheduleSnapshotNotification
from chihiros_led_control.registry import detect_model
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


def _snapshot(*levels: int) -> bytes:
    prefix = bytes([0x5B, 27, 0, 0, 1, 0xFE]) + bytes(19)
    return prefix + b"".join(bytes([8 + index, 0, level]) for index, level in enumerate(levels))


@pytest.mark.component
async def test_verified_vivid_raw_levels_manual_points_and_snapshot() -> None:
    """DYRGBV forwards extended levels; notifications retain valid model units."""
    transport = ScriptedTransport(realtime=False, name="DYRGBV-test")
    snapshot = _snapshot(115, 130, 200, 201)
    transport.expect(90, 4, [1], respond=[snapshot])
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address), detect_model(transport.name), transport=transport
    )
    await device.set_brightness([115, 130, 200])
    await device.set_auto_point(2, 510, 200)
    await device.set_brightness({"blue": 0})
    await device.set_brightness({"blue": 1})
    await device.turn_on()
    assert [frame[6:8] for frame in transport.writes if frame[5] == 7] == [
        bytes([0, 115]),
        bytes([1, 130]),
        bytes([2, 200]),
        bytes([2, 0]),
        bytes([2, 1]),
        bytes([0, 115]),
        bytes([1, 130]),
        bytes([2, 200]),
    ]
    await device.set_auto_curve([(0, 480, 115), (1, 510, 130), (2, 540, 200)])
    assert [frame[6:9] for frame in transport.writes if frame[5] == 6] == [
        bytes([2, 17, 200]),
        bytes([0, 16, 115]),
        bytes([1, 17, 130]),
        bytes([2, 18, 200]),
    ]
    assert device.last_schedule_snapshot_notification == ScheduleSnapshotNotification(
        27,
        (
            SchedulePoint(8, 0, {"red": 115, "green": 115, "blue": 115}),
            SchedulePoint(9, 0, {"green": 130, "blue": 130}),
            SchedulePoint(10, 0, {"blue": 200}),
        ),
        snapshot,
    )
    writes_before = len(transport.writes)
    for channel, maximum in enumerate((115, 130, 200)):
        with pytest.raises(ValueError, match=f"between 0 and {maximum}"):
            await device.set_brightness({channel: maximum + 1})
        with pytest.raises(ValueError, match=f"between 0 and {maximum}"):
            await device.set_auto_point(channel, 510, maximum + 1)
    assert len(transport.writes) == writes_before
    await device.disconnect()


async def _verify_scaled_model(scale: LedLevelScale) -> None:
    """Exercise one scaled setter mode across manual, point, and snapshot paths."""
    spec = LedSpec(WHITE_CHANNELS, channel_maxima={0: 125}, level_scale=scale)
    model = DeviceModel("Explicit model, not a prefix assignment", (), spec)
    transport = ScriptedTransport(realtime=False)
    snapshot = _snapshot(0, 1, 72, 100, 101)
    transport.expect(90, 4, [1], respond=[snapshot])
    device = ChihirosDevice(ScriptedBLEDevice(transport.name, transport.address), model, transport=transport)
    for requested in (0, 1, 2, 90, 125):
        await device.set_brightness(requested)
        await device.set_auto_point(0, 480, requested)
    expected = [0, 1, 1, 72, 100]
    assert [frame[7] for frame in transport.writes if frame[5] == 7] == expected
    assert [frame[8] for frame in transport.writes if frame[5] == 6] == expected
    assert device.last_schedule_snapshot_notification == ScheduleSnapshotNotification(
        27,
        tuple(SchedulePoint(8 + index, 0, {"white": level}) for index, level in enumerate((0, 1, 90, 125))),
        snapshot,
    )
    with pytest.raises(ValueError, match="between 0 and 125"):
        await device.set_auto_point(0, 480, 126)
    await device.disconnect()


@pytest.mark.component
async def test_explicit_scaled_model_manual_points_and_snapshot() -> None:
    """Only explicitly selected scaled setters normalize raw values, including 0/1."""
    for scale in (LedLevelScale.NEW_A_SERIES, LedLevelScale.MAGNETIC):
        await _verify_scaled_model(scale)


@pytest.mark.component
async def test_sea_led_scaled_and_vivid_wire_encoding() -> None:
    """SeaLed scaled (DYDD, DYNCM) and extended-range (DYNVVD) models emit 4-byte points and proper wire levels."""
    for name, channel, requested, expected_wire in (
        ("DYDD-test", 1, 125, 100),
        ("DYDD-test", 0, 1, 1),
        ("DYNCM-test", 0, 90, 72),
        ("DYNVVD-test", 2, 200, 200),
    ):
        transport = ScriptedTransport(realtime=False, name=name)
        device = ChihirosDevice(
            ScriptedBLEDevice(transport.name, transport.address), detect_model(name), transport=transport
        )
        await device.set_brightness({channel: requested})
        await device.set_auto_point(channel, 8 * 60 + 15, requested)
        assert [frame[6:8] for frame in transport.writes if frame[5] == 7] == [bytes([channel, expected_wire])]
        assert [frame[6:10] for frame in transport.writes if frame[5] == 6] == [bytes([channel, 8, 15, expected_wire])]
        await device.disconnect()


@pytest.mark.unit
def test_led_spec_validation_defaults_and_percentage_conversion() -> None:
    """Booleans fail, non-extended models keep max100, and percentages respect channel maxima."""
    with pytest.raises(ValueError):
        LedSpec(WHITE_CHANNELS, channel_maxima={0: True})
    with pytest.raises(ValueError):
        LedSpec(WHITE_CHANNELS).validate_level(0, True)

    for name in ("DYCOM-test", "DYA-test"):
        spec = detect_model(name).spec
        assert isinstance(spec, LedSpec)
        assert all(spec.max_level(channel) == 100 for channel in spec.channels.values())
        with pytest.raises(ValueError, match="between 0 and 100"):
            spec.to_wire_level(next(iter(spec.channels.values())), 101)
        assert parse_notification(_snapshot(101), spec).points == ()

    for name in ("DYDD-test", "DYCXD-test", "DYECO-test"):
        spec = detect_model(name).spec
        assert isinstance(spec, LedSpec)
        assert spec.level_scale is LedLevelScale.MAGNETIC
        assert [spec.max_level(channel) for channel in spec.channels.values()] == [125, 125]

    a2_max = detect_model("DYNCM-test").spec
    assert isinstance(a2_max, LedSpec)
    assert a2_max.level_scale is LedLevelScale.NEW_A_SERIES
    assert a2_max.max_level(0) == 125

    for name in ("DYRGBV-test", "DYNVVD-test", "DYNV-test"):
        vivid = detect_model(name).spec
        assert isinstance(vivid, LedSpec)
        for channel, maximum in ((0, 115), (1, 130), (2, 200)):
            assert vivid.percent_to_level(channel, 0) == 0
            assert vivid.percent_to_level(channel, 100) == maximum
            assert vivid.percent_to_level(channel, 50) == (maximum + 1) // 2
