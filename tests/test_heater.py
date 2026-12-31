"""Tests for heater support: model detection, client API, and protocol."""

from __future__ import annotations

import asyncio
import datetime

import pytest
from bleak.exc import BleakError

from chihiros_led_control.devices import ChihirosHeater
from chihiros_led_control.factory import create_device, detect_model
from chihiros_led_control.protocol.heater import (
    HeaterBacklightSchedule,
    HeaterScene,
    create_heater_backlight_command,
    create_heater_backlight_schedule_command,
    create_heater_calibrate_command,
    create_heater_protector_temperature_command,
    create_heater_scene_command,
    create_heater_set_command,
    encode_heater_power_watts,
    heater_alarm_names,
    split_heater_temperature,
    validate_heater_scenes,
)
from chihiros_led_control.protocol.heater import parse_notification as parse_heater_notification
from chihiros_led_control.protocol.led import parse_notification as parse_led_notification
from chihiros_led_control.protocol.notifications import (
    HeaterPowerNotification,
    HeaterStatusNotification,
    HeaterTemperatureNotification,
)
from chihiros_led_control.registry import HEATER
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport

TEST_ADDRESS = "AA:BB:CC:DD:EE:FF"


def _heater_temp_frame(measured_power_watts: int, current_tenths: int) -> bytes:
    """Build a 13-byte 0x5B/0x25 periodic measurement frame."""
    frame = bytearray(13)
    frame[0] = 0x5B
    frame[1] = 0x0F
    frame[5] = 0x25
    frame[6] = measured_power_watts >> 8
    frame[7] = measured_power_watts & 0xFF
    frame[10] = current_tenths >> 8
    frame[11] = current_tenths & 0xFF
    return bytes(frame)


def _heater_status_frame(*, work_hours: int, alarms: int) -> bytes:
    """Build a 16-byte 0x5B/0x0A heater status frame."""
    frame = bytearray(16)
    frame[0] = 0x5B
    frame[5] = 0x0A
    frame[7] = work_hours >> 8
    frame[8] = work_hours & 0xFF
    frame[11:13] = b"\xff\x22"
    frame[14] = alarms
    return bytes(frame)


def _heater_power_frame(power_watts: int, heating_time_seconds: int) -> bytes:
    """Build an 18-byte 0x5B/0x0B configured-power response."""
    frame = bytearray(18)
    frame[0] = 0x5B
    frame[5] = 0x0B
    frame[12] = power_watts // 10
    frame[13:17] = heating_time_seconds.to_bytes(4, "big")
    return bytes(frame)


def _make_heater(transport: ScriptedTransport) -> ChihirosHeater:
    return ChihirosHeater(ScriptedBLEDevice(transport.name, transport.address), HEATER, transport=transport)


def _sent_frames(transport: ScriptedTransport) -> list[tuple[int, list[int]]]:
    """Return the (mode, payload) pairs of the heater commands actually sent."""
    return [(frame[5], list(frame[6:-1])) for frame in transport.writes if frame[5] not in (4, 9)]


@pytest.mark.unit
def test_heater_detection_factory_and_value_encoding() -> None:
    """DYHET/DYH1T resolve to ChihirosHeater and temperature/power encodings match captures."""
    for name in ("DYHET1234567890AB", "DYH1T123456"):
        model = detect_model(name)
        assert model is HEATER and model.name == "Heater" and model.device_kind.value == "heater"
        assert dict(model.color_channels) == {}

    device = create_device(ScriptedBLEDevice("DYHET-test", TEST_ADDRESS))
    assert isinstance(device, ChihirosHeater) and device.model_name == "Heater"

    assert split_heater_temperature(25.5) == (25, 50)
    assert split_heater_temperature(36.9) == (36, 90)
    assert split_heater_temperature(24.0) == (24, 0)
    assert split_heater_temperature(25.999) == (26, 0)
    assert encode_heater_power_watts(800) == 80
    with pytest.raises(ValueError, match="divisible by 10"):
        encode_heater_power_watts(805)
    with pytest.raises(ValueError, match="temperature"):
        split_heater_temperature(-1.0)
    with pytest.raises(ValueError, match="power"):
        encode_heater_power_watts(3000)


@pytest.mark.unit
def test_heater_command_and_backlight_schedule_codecs() -> None:
    """Captured heater frames, backlight schedules, and field validation match spec."""
    assert (
        create_heater_set_command((0, 5), manual=True, temperature_c=25.0, power_watts=200).hex(" ")
        == "5a 01 09 00 05 2b 00 19 00 14 2b"
    )
    assert (
        create_heater_set_command((0, 5), manual=False, temperature_c=20.0, power_watts=500).hex(" ")
        == "5a 01 09 00 05 2b 01 14 00 32 01"
    )
    assert create_heater_protector_temperature_command((0, 5), 36.9).hex(" ") == "5a 01 07 00 05 2f 24 5a 52"
    assert create_heater_protector_temperature_command((0, 5), 36.5).hex(" ") == "5a 01 07 00 05 2f 24 32 3a"
    assert create_heater_calibrate_command((0, 5), 23.0).hex(" ") == "5a 01 07 00 05 30 17 00 24"
    assert create_heater_backlight_command((0, 7), enabled=True).hex(" ") == "a5 01 0a 00 07 38 c8 c8 c8 c8 7f 4b"
    assert create_heater_backlight_command((0, 7), enabled=False).hex(" ") == "a5 01 0a 00 07 38 64 64 64 64 7f 4b"

    schedule_cases = (
        (HeaterBacklightSchedule(8, 15, 21, 30, 81), [8, 15, 21, 30, 81]),
        (HeaterBacklightSchedule(0, 0, 23, 59), [0, 0, 23, 59, 127]),
        (HeaterBacklightSchedule(23, 59, 0, 0, 0), [23, 59, 0, 0, 0]),
    )
    for schedule, payload in schedule_cases:
        frame = create_heater_backlight_schedule_command((0, 7), schedule)
        assert (frame[0], frame[5], list(frame[6:-1])) == (0xA5, 0x38, payload)
    assert (
        create_heater_backlight_schedule_command((0, 7), HeaterBacklightSchedule(8, 15, 21, 30, 81)).hex(" ")
        == "a5 01 0a 00 07 38 08 0f 15 1e 51 69"
    )

    invalid_fields = (
        ("start_hour", -1),
        ("start_hour", 24),
        ("end_hour", -1),
        ("end_hour", 24),
        ("start_minute", -1),
        ("start_minute", 60),
        ("end_minute", -1),
        ("end_minute", 60),
        ("weekdays", -1),
        ("weekdays", 128),
        ("start_hour", 8.5),
        ("weekdays", True),
    )
    for field, value in invalid_fields:
        fields: dict[str, object] = dict(start_hour=8, start_minute=15, end_hour=21, end_minute=30, weekdays=81)
        fields[field] = value
        with pytest.raises(ValueError, match=field):
            HeaterBacklightSchedule(**fields)  # type: ignore[arg-type]


@pytest.mark.unit
def test_heater_notification_parsing_captures_and_boundaries() -> None:
    """Heater notifications are family-specific, require exact lengths, and decode byte boundaries."""
    status = parse_heater_notification(_heater_status_frame(work_hours=120, alarms=0x40))
    assert isinstance(status, HeaterStatusNotification) and (status.work_time_hours, status.alarms) == (120, 0x40)
    assert not isinstance(
        parse_led_notification(_heater_status_frame(work_hours=120, alarms=0)), HeaterStatusNotification
    )
    assert heater_alarm_names(0x01 | 0x40) == ("insufficient_water", "sensor_failure")

    captures = (
        ("5b060e017b25001e0bff00fa00", HeaterTemperatureNotification(30, 25.0)),
        ("5b060e00010a0000cbffffff22050022", HeaterStatusNotification(203, 0)),
        ("5b011000010b00000000000014000b335022", HeaterPowerNotification(200, 734032)),
    )
    for capture, expected in captures:
        frame = bytes.fromhex(capture)
        parsed = parse_heater_notification(frame)
        assert parsed == expected and parsed.raw == frame and parse_heater_notification(bytearray(frame)) == expected
        assert all(parse_heater_notification(frame[:length]) is None for length in range(len(frame)))
        assert parse_heater_notification(frame + b"\x00") is None
        assert parse_heater_notification(b"\x5a" + frame[1:]) is None

    for power_watts, heating_time_seconds in ((0, 0), (2000, 0xFFFFFFFF), (10, 0x01020304)):
        assert parse_heater_notification(_heater_power_frame(power_watts, heating_time_seconds)) == (
            HeaterPowerNotification(power_watts, heating_time_seconds)
        )


@pytest.mark.unit
def test_heater_scene_validation_and_midnight_normalization() -> None:
    """Midnight end normalizes to 23:59, adjacent/distinct weekdays pass, and zero-length fails."""
    validate_heater_scenes(
        [
            HeaterScene(datetime.time(23), datetime.time(0), 25, weekdays=64),
            HeaterScene(datetime.time(23, 59), datetime.time(0, 1), 26, weekdays=64),
        ]
    )
    validate_heater_scenes(
        [
            HeaterScene(datetime.time(23), datetime.time(1), 25, weekdays=1),
            HeaterScene(datetime.time(1), datetime.time(2), 26, weekdays=64),
            HeaterScene(datetime.time(0, 30), datetime.time(2), 26, weekdays=32),
        ]
    )
    with pytest.raises(ValueError, match="midnight normalization"):
        create_heater_scene_command((0, 0), HeaterScene(datetime.time(23, 59), datetime.time(0, 0), 25.0))


@pytest.mark.component
async def test_unknown_heater_settings_never_write_shared_frames() -> None:
    """Partial writes and scene replacement must not invent either setting."""
    transport = ScriptedTransport(name="DYHET-test", realtime=False)
    device = _make_heater(transport)
    try:
        assert device.setting_temperature_celsius is None and device.power_watts is None
        for operation in (
            lambda: device.set_power(600),
            lambda: device.set_state(power_watts=600),
            lambda: device.replace_scenes([]),
        ):
            with pytest.raises(ValueError, match="set both") as exc_info:
                await operation()
            assert "set_heater_auto_defaults" not in str(exc_info.value)
            assert transport.writes == []
        for operation in (
            lambda: device.set_temperature(26),
            lambda: device.set_state(temperature_c=26),
        ):
            with pytest.raises(ValueError, match="set both") as exc_info:
                await operation()
            assert "set_heater_auto_defaults" not in str(exc_info.value)
            assert _sent_frames(transport) == []

        await device.set_state(26, 600)
        assert _sent_frames(transport) == [(43, [1, 26, 0, 60])]
        await device.set_power(800)
        assert _sent_frames(transport)[-1] == (43, [0, 26, 0, 80])
    finally:
        await device.disconnect()


@pytest.mark.component
async def test_heater_temperature_write_follows_app_slider() -> None:
    """Send one manual-mode/state pair per tenth, using refreshed configured power."""
    cases = (
        (25.0, 26.0, [(25, fraction) for fraction in range(10, 100, 10)] + [(26, 0)]),
        (25.1, 24.9, [(25, 0), (24, 90)]),
        (25.0, 25.0, [(25, 0)]),
        (25.29, 25.41, [(25, 30), (25, 41)]),
    )
    for start, target, steps in cases:
        transport = ScriptedTransport(name="DYHET-test", realtime=False)
        transport.expect(90, 4, [1], respond=[_heater_power_frame(600, 734032)])
        device = _make_heater(transport)
        device.restore_setting_temperature(start)
        try:
            await device.set_temperature(target)
            assert [frame[5] for frame in transport.writes[:3]] == [4, 9, 4]
            assert _sent_frames(transport) == [
                frame for whole, fraction in steps for frame in [(5, [11, 255, 255]), (43, [0, whole, fraction, 60])]
            ]
            assert (device.setting_temperature_celsius, device.power_watts) == (target, 600)
        finally:
            await device.disconnect()


@pytest.mark.component
async def test_failed_heater_temperature_step_stops_at_last_completed_pair() -> None:
    """A mid-drag failure does not commit the failed step or send later steps."""
    transport = ScriptedTransport(name="DYHET-test", realtime=False)
    transport.expect(90, 43, [0, 25, 20, 20], fail=True)
    device = _make_heater(transport)
    device.restore_setting_temperature(25.0)
    device.restore_power(200)
    try:
        with pytest.raises(BleakError, match="scripted write failure"):
            await device.set_temperature(25.3)
        assert device.setting_temperature_celsius == 25.1
        state_writes = [payload for mode, payload in _sent_frames(transport) if mode == 43]
        assert state_writes[0] == [0, 25, 10, 20]
        assert set(map(tuple, state_writes[1:])) == {(0, 25, 20, 20)}
    finally:
        await device.disconnect()


@pytest.mark.component
async def test_concurrent_heater_setters_preserve_both_values() -> None:
    """Changing power during a temperature or state write keeps the newly applied target."""
    cases = (
        (False, ["00 19 0a 14", "00 19 14 14", "00 19 14 50"]),
        (True, ["01 16 32 3c", "00 16 32 50"]),
    )
    for preserve_mode, payloads in cases:
        transport = ScriptedTransport(name="DYHET-test", realtime=False)
        device = _make_heater(transport)
        device.restore_setting_temperature(25.0)
        device.restore_power(200)
        hold = transport.pause("write", mode=43)
        target = device.set_state(22.5, 600) if preserve_mode else device.set_temperature(25.2)
        first_write = asyncio.create_task(target)
        await hold.wait()
        second_write = asyncio.create_task(device.set_power(800))
        try:
            await asyncio.sleep(0)
            assert not second_write.done()
        finally:
            hold.release.set()
            await asyncio.gather(first_write, second_write)
            await device.disconnect()
        assert [bytes(payload).hex(" ") for mode, payload in _sent_frames(transport) if mode == 43] == payloads
        assert device.setting_temperature_celsius == (22.5 if preserve_mode else 25.2)
        assert device.power_watts == 800


@pytest.mark.component
async def test_scripted_heater_settings_and_backlight_modes() -> None:
    """Automatic power, unit, protector, calibration, reset, and backlight modes emit expected frames."""
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    device = _make_heater(transport)
    try:
        await device.set_automatic_power(True)
        await device.set_automatic_power(False)
        await device.set_temperature_unit(celsius=False)
        await device.set_protector_temperature(37.0)
        await device.calibrate(25.5)
        await device.reset_work_time()
        assert _sent_frames(transport) == [
            (5, [46, 255, 255]),
            (5, [47, 255, 255]),
            (5, [45, 255, 255]),
            (47, [37, 0]),
            (48, [25, 50]),
            (5, [58, 255, 255]),
        ]
        assert (device.automatic_power, device.is_celsius, device.protector_temperature_celsius) == (False, False, 37.0)

        transport.writes.clear()
        await device.set_backlight_schedule(8, 15, 21, 30, weekdays=81)
        assert device.backlight is None and device.backlight_schedule == HeaterBacklightSchedule(8, 15, 21, 30, 81)
        await device.set_backlight(False)
        assert device.backlight is False and device.backlight_schedule is None
        await device.set_backlight_schedule(0, 0, 23, 59)
        assert device.backlight is None
        await device.set_backlight(True)
        assert device.backlight is True and device.backlight_schedule is None
        assert _sent_frames(transport) == [
            (56, [8, 15, 21, 30, 81]),
            (56, [100, 100, 100, 100, 127]),
            (56, [0, 0, 23, 59, 127]),
            (56, [200, 200, 200, 200, 127]),
        ]
        assert all(frame[0] == 0xA5 for frame in transport.writes if frame[5] == 56)
    finally:
        await device.disconnect()


async def _assert_failed_backlight_preserves_state(enabled: bool | None, scheduled: bool) -> None:
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    device = _make_heater(transport)
    try:
        if scheduled:
            await device.set_backlight_schedule(8, 15, 21, 30, weekdays=81)
        else:
            await device.set_backlight(False)
        original = (device.backlight, device.backlight_schedule)
        payload = [9, 0, 20, 0, 127] if enabled is None else [200 if enabled else 100] * 4 + [127]
        transport.expect(165, 56, payload, fail=True)
        with pytest.raises(BleakError, match="scripted write failure"):
            await (device.set_backlight_schedule(9, 0, 20, 0) if enabled is None else device.set_backlight(enabled))
        assert (device.backlight, device.backlight_schedule) == original
    finally:
        await device.disconnect()


@pytest.mark.component
async def test_failed_heater_writes_and_backlight_preserve_tracked_state() -> None:
    """Failed state, manual, automatic-power, and backlight writes preserve committed state."""
    for scheduled in (True, False):
        for enabled in (True, False, None):
            await _assert_failed_backlight_preserves_state(enabled, scheduled)

    cases = (
        ("set_state", (26.5, 600), 43, [1, 26, 50, 60]),
        ("set_manual_state", (26.5, 600), 43, [0, 26, 50, 60]),
        ("set_manual_state", (26.5, 600), 5, [11, 255, 255]),
        ("set_temperature", (27.4,), 43, [0, 27, 40, 80]),
        ("set_power", (600,), 43, [0, 27, 50, 60]),
        ("set_automatic_power", (False,), 5, [47, 255, 255]),
    )
    for method, args, mode, payload in cases:
        transport = ScriptedTransport(realtime=False, name="DYHET-test")
        device = _make_heater(transport)
        try:
            await device.set_state(27.5, 800)
            await device.set_automatic_power(True)
            transport.expect(90, mode, payload, fail=True)
            with pytest.raises(BleakError, match="scripted write failure"):
                await getattr(device, method)(*args)
            assert (device.setting_temperature_celsius, device.power_watts, device.automatic_power) == (27.5, 800, True)
        finally:
            await device.disconnect()


@pytest.mark.component
async def test_shared_and_restored_state_drive_manual_mutations() -> None:
    """Shared and restored target/power pairs drive subsequent manual and mode-preserving writes."""
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    device = _make_heater(transport)
    device.restore_setting_temperature(25.0)
    device.restore_power(200)
    try:
        await device.set_temperature(25.1)
        await device.set_power(800)
        await device.set_auto_mode()
        await device.set_state(22.5, 800)
        await device.set_temperature(22.6)
        await device.set_state(24.0, 600)
        await device.set_power(400)
        await device.set_manual_state(27.0, 1000)
        await device.set_auto_mode()
        await device.set_manual_mode()
        assert _sent_frames(transport) == [
            (5, [11, 255, 255]),
            (43, [0, 25, 10, 20]),
            (5, [11, 255, 255]),
            (43, [0, 25, 10, 80]),
            (5, [18, 255, 255]),
            (43, [1, 22, 50, 80]),
            (5, [11, 255, 255]),
            (43, [0, 22, 60, 80]),
            (43, [1, 24, 0, 60]),
            (5, [11, 255, 255]),
            (43, [0, 24, 0, 40]),
            (5, [11, 255, 255]),
            (43, [0, 27, 0, 100]),
            (5, [18, 255, 255]),
            (5, [11, 255, 255]),
        ]
        assert (device.setting_temperature_celsius, device.power_watts) == (27.0, 1000)
    finally:
        await device.disconnect()

    restored_ble = ScriptedTransport(realtime=False, name="DYHET-test")
    restored = _make_heater(restored_ble)
    restored.restore_setting_temperature(27.5)
    restored.restore_power(800)
    assert restored_ble.connections == 0 and restored_ble.writes == []
    await restored.set_power(600)
    await restored.set_temperature(27.4)
    await restored.set_state(23.0, 900)
    await restored.disconnect()
    assert _sent_frames(restored_ble) == [
        (5, [11, 255, 255]),
        (43, [0, 27, 50, 60]),
        (5, [11, 255, 255]),
        (43, [0, 27, 40, 60]),
        (43, [1, 23, 0, 90]),
    ]


@pytest.mark.component
async def test_heater_notifications_keep_measurements_separate_and_drop_invalid_power() -> None:
    """Configured power, periodic measurements, alarms, and out-of-range power frames behave cleanly."""
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    transport.expect(
        90, 4, [1], respond=[_heater_status_frame(work_hours=1994, alarms=0x09), _heater_power_frame(800, 734032)]
    )
    device = _make_heater(transport)
    try:
        assert device.measured_power_watts is None and device.heating_time_seconds is None
        await device.query_status()
        assert (device.power_watts, device.heating_time_seconds, device.current_temperature_celsius) == (
            800,
            734032,
            None,
        )
        transport.notify(_heater_temp_frame(30, 258))
        assert (device.measured_power_watts, device.setting_temperature_celsius, device.power_watts) == (30, None, 800)
        assert device.current_temperature_celsius == pytest.approx(25.8)
        transport.notify(bytes.fromhex("5b060e017b25001e0bff00fa00"))
        assert (
            device.measured_power_watts,
            device.current_temperature_celsius,
            device.setting_temperature_celsius,
        ) == (
            30,
            25.0,
            None,
        )
        await device.set_temperature(25.1)
        assert list(next(f for f in transport.writes if f[5] == 43)[6:-1]) == [0, 25, 10, 80]
        assert device.work_time_hours == 1994
        assert device.heater_alarms == ("insufficient_water", "needs_cleaning")
    finally:
        await device.disconnect()

    bad_ble = ScriptedTransport(realtime=False, name="DYHET-test")
    bad_dev = _make_heater(bad_ble)
    received: list[object] = []
    bad_dev.add_notification_callback(received.append)
    bad_frame = bytes([0x5B, 0, 0, 0, 0, 0x0B, 0, 0, 0, 0, 0, 0, 0xFF, 0, 0, 0, 1, 0])
    bad_ble.expect(90, 4, [1], respond=lambda _frame: [bad_frame])
    await bad_dev.query_status()
    await bad_dev.disconnect()
    assert received == [] and bad_dev.last_heater_power_notification is None and bad_dev.power_watts is None


async def _assert_power_readback(method: str, flag: int, reported_power: int) -> None:
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    transport.expect(
        90,
        43,
        [flag, 26, 50, 40],
        respond=[_heater_power_frame(reported_power, 734032), bytes.fromhex("5b060e017b25001e0bff00fa00")],
    )
    device = _make_heater(transport)
    try:
        await getattr(device, method)(26.5, 400)
        assert (device.setting_temperature_celsius, device.power_watts, device.measured_power_watts) == (
            26.5,
            reported_power,
            30,
        )
        await device.set_temperature(27.0)
        state_frames = [frame for frame in transport.writes if frame[5] == 43]
        assert list(state_frames[-1][6:-1]) == [0, 27, 0, reported_power // 10]
    finally:
        await device.disconnect()


async def _assert_cold_heater_mutation(
    method: str,
    args: tuple[float | int, ...],
    initial_power: int,
    next_target: float,
    expected_payloads: list[list[int]],
) -> None:
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    configured_power = initial_power

    def report_state(_frame: bytes) -> list[bytes]:
        return [_heater_power_frame(configured_power, 734032)]

    def apply_state(frame: bytes) -> tuple[bytes, ...]:
        nonlocal configured_power
        configured_power = frame[9] * 10
        return ()

    transport.expect(90, 4, [1], respond=report_state)
    transport.expect(90, 43, respond=apply_state)
    device = _make_heater(transport)
    if method == "set_power":
        device.restore_setting_temperature(25.0)
    try:
        await getattr(device, method)(*args)
        await device.set_temperature(next_target)
        assert [list(f[6:-1]) for f in transport.writes if f[5] == 43] == expected_payloads
        assert device.power_watts == configured_power == expected_payloads[-1][-1] * 10
    finally:
        await device.disconnect()


@pytest.mark.component
async def test_power_readback_during_write_and_cold_mutations() -> None:
    """In-flight 0x0B readback stays authoritative and cold mutations preserve actual configured power."""
    for method, flag in (("set_state", 1), ("set_manual_state", 0)):
        for reported_power in (200, 800):
            await _assert_power_readback(method, flag, reported_power)

    cold_cases = (
        ("set_state", (25.1,), 600, 25.2, [[1, 25, 10, 60], [0, 25, 20, 60]]),
        ("set_power", (400,), 200, 25.1, [[0, 25, 0, 40], [0, 25, 10, 40]]),
        ("set_temperature", (25.1,), 600, 25.2, [[0, 25, 10, 60], [0, 25, 20, 60]]),
    )
    for method, args, initial_power, next_target, expected_payloads in cold_cases:
        await _assert_cold_heater_mutation(method, args, initial_power, next_target, expected_payloads)


async def _assert_scene_replacement_stage(stage: str) -> None:
    transport = ScriptedTransport(name="DYHET-test", realtime=False)
    transport.expect(90, 4, [1], respond=[_heater_power_frame(600, 0)])
    command = 40 if stage in ("reset", "delay") else 18
    if stage in ("delay", "auto_deferred"):

        def report_deferred(_frame: bytes) -> tuple[()]:
            asyncio.get_running_loop().call_soon(transport.notify, _heater_power_frame(800, 0))
            return ()

        transport.expect(90, 5, [command, 255, 255], respond=report_deferred)
    else:
        transport.expect(90, 5, [command, 255, 255], respond=[_heater_power_frame(800, 0)])
    device = _make_heater(transport)
    device.restore_setting_temperature(25.0)
    try:
        await device.replace_scenes([])
        assert _sent_frames(transport)[-1] == (43, [1, 25, 0, 80]) and device.power_watts == 800
    finally:
        await device.disconnect()


@pytest.mark.component
async def test_heater_scene_replacement_and_later_power_readback() -> None:
    """Empty replacement still resets, and later readback at any stage wins before the shared write."""
    transport = ScriptedTransport(name="DYHET-test", realtime=False)
    transport.expect(90, 4, [1], respond=[_heater_power_frame(600, 734032)])
    device = _make_heater(transport)
    device.restore_setting_temperature(25.0)
    try:
        await device.replace_scenes([])
        assert _sent_frames(transport) == [(5, [40, 255, 255]), (5, [18, 255, 255]), (43, [1, 25, 0, 60])]
    finally:
        await device.disconnect()

    for stage in ("reset", "delay", "auto", "auto_deferred"):
        await _assert_scene_replacement_stage(stage)


@pytest.mark.component
async def test_heater_validates_settings_and_scenes_before_connecting() -> None:
    """Invalid settings, midnight-collapsed scenes, and overnight overlaps fail before BLE I/O."""
    transport = ScriptedTransport(realtime=False, name="DYHET-test")
    device = _make_heater(transport)
    with pytest.raises(ValueError, match="temperature"):
        await device.set_temperature(-5.0)
    with pytest.raises(ValueError, match="power"):
        await device.set_power(3000)
    with pytest.raises(ValueError, match="divisible by 10"):
        await device.set_power(805)
    with pytest.raises(ValueError, match="divisible by 10"):
        await device.set_state(20.0, 805)
    with pytest.raises(ValueError, match="temperature"):
        await device.set_protector_temperature(200.0)
    with pytest.raises(ValueError, match="start_hour"):
        await device.set_backlight_schedule(24, 0, 21, 30)
    with pytest.raises(ValueError, match="weekdays"):
        await device.set_backlight_schedule(8, 15, 21, 30, weekdays=128)
    with pytest.raises(ValueError, match="start and end"):
        await device.replace_scenes([HeaterScene(datetime.time(23, 59), datetime.time(0), 25)])
    with pytest.raises(ValueError, match="overlap"):
        await device.replace_scenes(
            [
                HeaterScene(datetime.time(23), datetime.time(1), 25, weekdays=1),
                HeaterScene(datetime.time(0, 30), datetime.time(2), 26, weekdays=64),
            ]
        )
    assert transport.connections == 0 and transport.writes == []


@pytest.mark.component
async def test_heater_replace_scenes_resets_before_retrying_scenes() -> None:
    """A retry after a failed scene write must reset again so scenes are never duplicated."""
    transport = ScriptedTransport(name="DYHET-test", realtime=False)
    failed_once = False

    def fail_second_scene(_frame: bytes) -> list[bytes]:
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise BleakError("scene write dropped")
        return []

    transport.expect(0xA5, 25, respond=fail_second_scene)
    device = _make_heater(transport)
    device.restore_setting_temperature(25.0)
    device.restore_power(200)
    try:
        await device.replace_scenes([HeaterScene(datetime.time(8, 0), datetime.time(20, 0), 26.0)])
        modes = [mode for mode, _payload in _sent_frames(transport) if mode in (5, 43, 25)]
        assert modes.count(5) == 4  # two full reset+auto attempts
        assert modes[-4:] == [5, 5, 43, 25]
    finally:
        await device.disconnect()
