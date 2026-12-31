"""Tests for magnetic-stirrer support: model detection and client API."""

from __future__ import annotations

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices import ChihirosDevice, ChihirosDosingPump, ChihirosMagStirrer
from chihiros_led_control.factory import create_device, detect_model
from chihiros_led_control.protocol import dosing as dosing_commands
from chihiros_led_control.protocol.dosing import DosingMode, DosingWorkPoint
from chihiros_led_control.protocol.stirrer import stirrer_dosage_for_seconds, validate_stirrer_work_points
from chihiros_led_control.registry import DOSING_PUMP, MAG_STIRRER
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


def _make_stirrer(transport: ScriptedTransport) -> ChihirosMagStirrer:
    return ChihirosMagStirrer(ScriptedBLEDevice(transport.name, transport.address), MAG_STIRRER, transport=transport)


@pytest.mark.unit
async def test_stirrer_detection_factory_and_input_validation() -> None:
    """DYMIXR builds ChihirosMagStirrer; invalid stirrer volumes and empty calibrations fail locally."""
    model = detect_model("DYMIXRCFAA123456")
    assert model is MAG_STIRRER and model.name == "Mag Stirrer"

    device = create_device(ScriptedBLEDevice("DYMIXR-test", "AA:BB:CC:DD:EE:FF"))
    assert isinstance(device, ChihirosMagStirrer)
    assert not isinstance(device, (ChihirosDosingPump, ChihirosDevice))
    assert device.model_name == "Mag Stirrer"

    for volume in (-0.1, 100000.0):
        with pytest.raises(ValueError, match="volume"):
            validate_stirrer_work_points([DosingWorkPoint(8, 0, volume_ml=volume)])

    pump = ChihirosDosingPump(ScriptedBLEDevice("DYDOSE-test", "AA:BB:CC:DD:EE:FF"), DOSING_PUMP)
    with pytest.raises(ValueError, match="seconds or volume_ml"):
        await pump.calibrate_channel(0)


@pytest.mark.component
async def test_scripted_stirrer_pre_second_and_manual_stir() -> None:
    """Speed/pre-stir uses (0xA5, 42); manual start/stop uses (0xA5, 20)."""
    transport = ScriptedTransport(realtime=False, name="DYMIXR-test")
    device = _make_stirrer(transport)
    await device.set_pre_second(0, 90, 20)
    await device.stir(2, True)
    await device.stir(2, False, seconds=300)
    await device.disconnect()

    modes = [frame[5] for frame in transport.writes]
    assert (modes.count(42), modes.count(20)) == (1, 2)
    pre_second = next(frame for frame in transport.writes if frame[5] == 42)
    assert pre_second[6:10] == bytes([0, 0, 90, 20])
    start, stop = (frame for frame in transport.writes if frame[5] == 20)
    assert list(start[6:-1]) == [255, 255, 255, 255, 1, 255, 255, 255, 255, 255]
    assert list(stop[6:-1]) == [5, 0, 255, 255, 0, 255, 255, 255, 255, 255]


@pytest.mark.component
@pytest.mark.parametrize("mode,params", [(20, [255, 255, 0]), (42, None), (20, [255, 255, 1])])
async def test_interrupted_restart_batch_is_not_replayed(mode: int, params: list[int] | None) -> None:
    """A failed write after acceptance never replays any part of a restart batch."""
    transport = ScriptedTransport(realtime=False, name="DYMIXR-test")

    def fail_after_acceptance(_frame: bytes) -> tuple[bytes, ...]:
        raise BleakError("failure after acceptance")

    transport.expect(165, mode, params, respond=fail_after_acceptance)
    device = _make_stirrer(transport)
    with pytest.raises(BleakError, match="failure after acceptance"):
        await device.set_pre_second(0, 3, 10, restart=True)
    await device.disconnect()
    modes = [frame[5] for frame in transport.writes if frame[5] in (20, 42)]
    assert modes == {(20, 0): [20], (42, 0): [20, 42], (20, 1): [20, 42, 20]}[(mode, params[-1] if params else 0)]


@pytest.mark.component
async def test_stirrer_rejects_channels_above_four() -> None:
    """Every stirrer operation rejects channels 5–8 without BLE traffic."""
    transport = ScriptedTransport(realtime=False, name="DYMIXR-test")
    device = _make_stirrer(transport)
    points = [DosingWorkPoint(8, 0, volume_ml=stirrer_dosage_for_seconds(10))]
    for channel in (4, 7):
        with pytest.raises(ValueError, match="channels 1–4"):
            await device.stir(channel, True)
        with pytest.raises(ValueError, match="Channel"):
            await device.set_pre_second(channel, 5, 10, restart=False)
        with pytest.raises(ValueError, match="channels 1–4"):
            await device.set_pre_second(channel, 5, 10, restart=True)
        with pytest.raises(ValueError, match="Channel"):
            await device.set_stir_schedule(channel, points)
        with pytest.raises(ValueError, match="Channel"):
            await device.program_channel(channel, active=True, mode=DosingMode.TIMER, points=points)
        with pytest.raises(ValueError, match="Channel"):
            await device.reset_channel(channel)
    assert not transport.writes


@pytest.mark.component
async def test_scripted_stirrer_schedule_and_program_channel_sequences() -> None:
    """Standalone schedules skip inactive slots, while linked replay writes inactive schedules and sequential IDs."""
    transport = ScriptedTransport(realtime=False, name="DYMIXR-test")
    device = _make_stirrer(transport)
    points = [
        DosingWorkPoint(8, 0, volume_ml=stirrer_dosage_for_seconds(10)),
        DosingWorkPoint(20, 30, volume_ml=stirrer_dosage_for_seconds(5)),
    ]
    await device.set_stir_schedule(1, points, frequency=127)
    dosing_frames = [frame for frame in transport.writes if frame[0] == 165]
    assert [frame[5] for frame in dosing_frames] == [32, 27, 21]
    ids = [int.from_bytes(frame[3:5]) for frame in dosing_frames]
    assert ids == list(range(ids[0], ids[0] + len(ids)))
    assert dosing_frames[0][6:9] == bytes([1, 0, 1])
    assert dosing_frames[1][6:12] == bytes([1, 127, 1, 0, 0, 0])
    assert list(dosing_frames[2][6:-1]) == [1, 3, 8, 0, 0, 60, 20, 30, 0, 30]

    transport.writes.clear()
    await device.reset_channel(1)
    assert [(frame[0], frame[5], list(frame[6:-1])) for frame in transport.writes if frame[0] == 165] == [
        (165, 5, [26, 255, 255])
    ]

    transport.writes.clear()
    await device.set_stir_schedule(0, points[:1], frequency=127, active=False)
    inactive_frames = [frame for frame in transport.writes if frame[0] == 165]
    assert [frame[5] for frame in inactive_frames] == [32, 27] and inactive_frames[0][6:9] == bytes([0, 0, 0])

    transport.writes.clear()
    await device.program_channel(
        2,
        active=False,
        compensate=True,
        dose_per_day_ml=2.5,
        frequency=9,
        is_first_setting=False,
        mode=DosingMode.TIMER,
        points=points[:1],
    )
    replay_frames = [frame for frame in transport.writes if frame[0] == 165]
    assert [frame[5] for frame in replay_frames] == [32, 27, 21]
    assert replay_frames[0][6:9] == bytes([2, 1, 0])
    assert replay_frames[1][6:12] == bytes([2, 9, 1, 1, 0, 25])
    assert replay_frames[2][6:-1] == bytes([2, 3, 8, 0, 0, 60])
    await device.disconnect()


@pytest.mark.component
async def test_stirrer_multiframe_schedules_use_unique_wire_ids() -> None:
    """Both standalone and mirrored multi-batch stirrer schedules assign sequential message IDs."""
    points = [DosingWorkPoint(hour, 0, volume_ml=0.6) for hour in range(14)]
    for linked in (False, True):
        transport = ScriptedTransport(realtime=False, name="DYMIXR-test")
        device = _make_stirrer(transport)
        try:
            if linked:
                await device.program_channel(
                    2, active=False, compensate=True, dose_per_day_ml=2.5, mode=DosingMode.TIMER, points=points
                )
            else:
                await device.set_stir_schedule(0, points)
            frames = [frame for frame in transport.writes if frame[0] == 165]
            assert [frame[5] for frame in frames] == [32, 27, 21, 21]
            ids = [int.from_bytes(frame[3:5]) for frame in frames]
            assert ids == list(range(ids[0], ids[0] + len(ids)))
        finally:
            await device.disconnect()


@pytest.mark.component
async def test_scripted_pump_schedule_and_settings() -> None:
    """Generic pump schedule/settings/calibration/reset commands keep their frames."""
    transport = ScriptedTransport(realtime=False, name="DYNDOS-test")
    device = ChihirosDosingPump(
        ScriptedBLEDevice(transport.name, transport.address),
        DOSING_PUMP,
        transport=transport,
    )
    await device.set_channel_active(0, active=True, compensate=True)
    await device.apply_dosing_settings(0, 10.0, 127, is_first_setting=False)
    await device.set_schedule(0, DosingMode.SINGLE, [DosingWorkPoint(8, 30, volume_ml=2.5)])
    await device.calibrate_channel(0, seconds=10)
    await device.reset_channel(0)
    await device.reset_total_dosed(0)
    await device.set_dose_delay(True)
    await device.disconnect()

    dosing_frames = [frame for frame in transport.writes if frame[0] == 165]
    assert [(frame[5], list(frame[6:-1])) for frame in dosing_frames] == [
        (32, [0, 1, 1]),
        (27, [0, 127, 1, 1, 0, 100]),
        (21, [0, 0, 8, 30, 0, 25]),
        (22, [0, 10, 255, 255]),
        (5, [25, 255, 255]),
        (5, [21, 255, 255]),
        (31, [1]),
    ]


async def _assert_broadcast_does_not_repeat(
    device_type: type[ChihirosDosingPump] | type[ChihirosMagStirrer], frame: bytes
) -> None:
    """Verify opaque run frames are attempted once when failing after peripheral acceptance."""
    transport = ScriptedTransport(realtime=False, name="DYMIXR-test")
    accepted: list[bytes] = []

    def accept_then_fail(data: bytes) -> tuple[bytes, ...]:
        accepted.append(data)
        raise BleakError("failure after acceptance")

    transport.expect(frame[0], frame[5], respond=accept_then_fail)
    device = device_type(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
    with pytest.raises(BleakError, match="failure after acceptance"):
        await device.send_frame(frame)
    await device.disconnect()
    assert accepted == [bytes(frame)] and transport.writes.count(bytes(frame)) == 1


@pytest.mark.component
async def test_raw_broadcast_does_not_repeat_accepted_run_frame() -> None:
    """Opaque broadcasts attempt once after an ambiguous accepted wire write on pumps and stirrers."""
    frames = (
        dosing_commands.create_manual_dose_command((0, 1), 0, 1.0),
        dosing_commands.create_dosing_calibrate_command((0, 1), 0, seconds=10),
    )
    for device_type in (ChihirosDosingPump, ChihirosMagStirrer):
        for frame in frames:
            await _assert_broadcast_does_not_repeat(device_type, bytes(frame))
