"""Unit and component tests for standalone fan and CO2 override/linked-scene codecs."""

from __future__ import annotations

import asyncio
import datetime

import pytest

from chihiros_led_control.devices.fan import ChihirosFan
from chihiros_led_control.protocol import co2 as co2_proto
from chihiros_led_control.protocol import fan as fan_proto
from chihiros_led_control.registry import COOLING_FAN
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


@pytest.mark.unit
def test_fan_command_and_notification_codecs() -> None:
    """Standalone fan frames and 0x5B/0x25 telemetry notifications encode/decode per spec."""
    speed = fan_proto.create_fan_manual_speed_command((0, 1), speed=55, normal_mode_temp=28)
    assert list(speed[:8]) == [0x5A, 0x01, 0x07, 0x00, 0x01, 0x07, 28, 55]

    temp = fan_proto.create_fan_temperature_command((0, 2), low_temp_c=24, high_temp_c=28)
    assert list(temp[:9]) == [0xA5, 0x01, 0x08, 0x00, 0x02, 33, 24, 28, 0xFF]

    alert = fan_proto.create_fan_alert_command((0, 3), alert_temp_c=35)
    assert list(alert[:8]) == [0x5A, 0x01, 0x07, 0x00, 0x03, 40, 35, 0]

    calibrate = fan_proto.create_fan_calibrate_command((0, 4), temp_c=26.4)
    assert list(calibrate[:8]) == [0x5A, 0x01, 0x07, 0x00, 0x04, 47, 26, 4]

    assert list(fan_proto.create_fan_eco_command((0, 5), enabled=True)[6:9]) == [0x22, 0xFF, 0xFF]
    assert list(fan_proto.create_fan_eco_command((0, 6), enabled=False)[6:9]) == [0x23, 0xFF, 0xFF]

    period = fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(20, 30), speed=65, weekdays=0x7F)
    assert list(fan_proto.create_fan_schedule_command((0, 9), period)[:14]) == [
        0xA5,
        0x01,
        0x13,
        0x00,
        0x09,
        25,
        8,
        0,
        20,
        30,
        0,
        0x7F,
        65,
        25,
    ]
    custom_temp = fan_proto.FanSchedulePeriod(
        datetime.time(8, 0), datetime.time(20, 30), speed=65, weekdays=0x7F, temperature_c=28
    )
    assert list(fan_proto.create_fan_schedule_command((0, 11), custom_temp)[:15]) == [
        0xA5,
        0x01,
        0x13,
        0x00,
        0x0B,
        25,
        8,
        0,
        20,
        30,
        0,
        0x7F,
        65,
        28,
        0xFF,
    ]
    assert list(fan_proto.create_fan_reset_schedule_command((0, 10))[:9]) == [
        0x5A,
        0x01,
        0x08,
        0x00,
        0x0A,
        5,
        0x28,
        0xFF,
        0xFF,
    ]

    parsed = fan_proto.parse_notification(
        bytes([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    )
    assert parsed is not None
    assert parsed.humidity_percent == pytest.approx(25.5)
    assert parsed.ambient_temperature_celsius == pytest.approx(26.0)
    assert parsed.water_temperature_celsius == pytest.approx(28.0)


@pytest.mark.unit
def test_fan_validation_errors() -> None:
    """Invalid fan speeds, temperatures, weekdays, and equal wire endpoints raise ValueError."""
    with pytest.raises(ValueError, match="Fan speed"):
        fan_proto.create_fan_manual_speed_command((0, 1), speed=101)
    with pytest.raises(ValueError, match="below high"):
        fan_proto.create_fan_temperature_command((0, 1), low_temp_c=28, high_temp_c=28)
    with pytest.raises(ValueError, match="Alert temperature"):
        fan_proto.create_fan_alert_command((0, 1), alert_temp_c=101)
    with pytest.raises(ValueError, match="Calibration temperature"):
        fan_proto.create_fan_calibrate_command((0, 1), temp_c=-0.1)
    for bad_temp in (-1, 101):
        with pytest.raises(ValueError, match="Target temperature"):
            fan_proto.create_fan_schedule_command(
                (0, 1),
                fan_proto.FanSchedulePeriod(
                    datetime.time(8, 0), datetime.time(12, 0), speed=50, temperature_c=bad_temp
                ),
            )
    with pytest.raises(ValueError, match="weekdays"):
        fan_proto.create_fan_schedule_command(
            (0, 1), fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(12, 0), speed=50, weekdays=0)
        )
    for start, end in (
        (datetime.time(8, 0), datetime.time(8, 0)),
        (datetime.time(8, 0, 1), datetime.time(8, 0, 59)),
        (datetime.time(23, 59), datetime.time(0, 0)),
    ):
        with pytest.raises(ValueError, match="differ"):
            fan_proto.create_fan_schedule_command((0, 1), fan_proto.FanSchedulePeriod(start, end, 50, 127))
    with pytest.raises(ValueError, match="overlap"):
        fan_proto.validate_fan_schedule_periods(
            [
                fan_proto.FanSchedulePeriod(datetime.time(23, 0), datetime.time(1, 0), speed=50, weekdays=1),
                fan_proto.FanSchedulePeriod(datetime.time(0, 30), datetime.time(2, 0), speed=60, weekdays=64),
            ]
        )


@pytest.mark.unit
def test_co2_override_linked_scene_and_manual_codecs() -> None:
    """APRO override/cancel, linked-scene offset/validation, and New/Smart manual frames match spec."""
    on_frame = co2_proto.create_temporary_override_command((0, 6), 30, on=True)
    assert list(on_frame[:16]) == [
        0xA5,
        0x01,
        0x0F,
        0x00,
        0x06,
        0x14,
        0x1E,
        0x00,
        0x64,
        0xFF,
        0xFF,
        0xFF,
        0xFF,
        0xFF,
        0xFF,
        0xFF,
    ]
    cancel = co2_proto.create_cancel_override_command((0, 7))
    assert list(cancel[:9]) == [0xA5, 0x01, 0x08, 0x00, 0x07, 0x14, 0xFF, 0xFF, 0xFF]

    linked = co2_proto.create_linked_scene_command(
        (0, 8), datetime.time(23, 0), datetime.time(23, 30), offset_minutes=30
    )
    assert list(linked[5:12]) == [0x26, 23, 30, 23, 59, 0x7F, 0x64]
    with pytest.raises(ValueError, match="differ"):
        co2_proto.create_linked_scene_command((0, 9), datetime.time(10, 0), datetime.time(10, 0))
    with pytest.raises(ValueError, match="differ"):
        co2_proto.create_linked_scene_command((0, 10), datetime.time(23, 59), datetime.time(0, 0))

    assert list(co2_proto.create_new_co2_manual_command((0, 11), on=True)[:7]) == [
        0x5A,
        0x01,
        0x06,
        0x00,
        0x0B,
        0x27,
        0x64,
    ]
    assert list(co2_proto.create_new_co2_manual_command((0, 12), on=False)[:7]) == [
        0x5A,
        0x01,
        0x06,
        0x00,
        0x0C,
        0x27,
        0x00,
    ]


@pytest.mark.component
async def test_fan_schedule_cancellation_before_submission_preserves_mode() -> None:
    """A cancelled connection cannot have submitted the schedule reset."""
    transport = ScriptedTransport(name="DYFAN-test", realtime=False)
    fan = ChihirosFan(ScriptedBLEDevice(transport.name, transport.address), COOLING_FAN, transport=transport)
    uncertain: list[bool] = []
    fan.add_mode_uncertainty_callback(lambda: uncertain.append(True))
    hold = transport.pause("connect")
    period = fan_proto.FanSchedulePeriod(datetime.time(8), datetime.time(20), 50, 127)
    task = asyncio.create_task(fan.set_schedule([period]))
    try:
        await hold.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert uncertain == []
        assert not transport.writes
    finally:
        hold.release.set()
        await fan.disconnect()


@pytest.mark.component
async def test_fan_schedule_cancellation_reports_reset_submission() -> None:
    """Cancellation after the reset boundary marks the program uncertain."""
    transport = ScriptedTransport(name="DYFAN-test", realtime=False)
    fan = ChihirosFan(ScriptedBLEDevice(transport.name, transport.address), COOLING_FAN, transport=transport)
    uncertain: list[bool] = []
    fan.add_mode_uncertainty_callback(lambda: uncertain.append(True))
    hold = transport.pause("write", mode=5)
    period = fan_proto.FanSchedulePeriod(datetime.time(8), datetime.time(20), 50, 127)
    task = asyncio.create_task(fan.set_schedule([period]))
    try:
        await hold.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert uncertain == [True]
    finally:
        hold.release.set()
        await fan.disconnect()


@pytest.mark.component
async def test_concurrent_fan_speed_preserves_latest_temperature() -> None:
    """A queued speed change uses the temperature committed by the preceding write."""
    transport = ScriptedTransport(name="DYFAN-test", realtime=False)
    fan = ChihirosFan(ScriptedBLEDevice(transport.name, transport.address), COOLING_FAN, transport=transport)
    hold = transport.pause("write", mode=7)
    first = asyncio.create_task(fan.set_speed(30, normal_mode_temp=27))
    await hold.wait()
    second = asyncio.create_task(fan.set_speed(40))
    try:
        await asyncio.sleep(0)
    finally:
        hold.release.set()
        await asyncio.gather(first, second)
        await fan.disconnect()
    assert [list(frame[6:8]) for frame in transport.writes if frame[5] == 7] == [[27, 30], [27, 40]]


@pytest.mark.component
async def test_fan_driver_commands_notifications_and_schedule_validation() -> None:
    """ChihirosFan parses 0x5B/0x25 telemetry, validates schedules before clearing, and batches frames."""
    transport = ScriptedTransport(name="DYFAN-test", realtime=False)
    fan = ChihirosFan(ScriptedBLEDevice(transport.name, transport.address), COOLING_FAN, transport=transport)
    received: list[fan_proto.FanTemperatureNotification] = []
    fan.add_notification_callback(
        lambda item: received.append(item) if isinstance(item, fan_proto.FanTemperatureNotification) else None
    )
    raw = bytes([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    transport.expect(0x5A, 7, respond=lambda _frame: [raw])
    try:
        await fan.query_status()
        await fan.set_speed(50, normal_mode_temp=27)
        assert fan.last_temperature_notification is not None
        assert fan.last_temperature_notification.water_temperature_celsius == pytest.approx(28.0)
        assert len(received) == 1 and received[0].humidity_percent == pytest.approx(25.5)
        await fan.set_speed(70)
        await fan.set_temperature_range(24, 29)
        await fan.set_alert_temperature(34)
        await fan.calibrate_temperature(26.3)
        await fan.set_eco_mode(True)
        await fan.clear_schedule()
        assert [
            (f[0], f[5], list(f[6:-1])) for f in transport.writes if (f[0], f[5]) not in {(0x5A, 4), (0x5A, 9)}
        ] == [
            (0x5A, 7, [27, 50]),
            (0x5A, 7, [27, 70]),
            (0xA5, 33, [24, 29, 0xFF]),
            (0x5A, 40, [34, 0]),
            (0x5A, 47, [26, 3]),
            (0x5A, 5, [0x22, 0xFF, 0xFF]),
            (0x5A, 5, [0x28, 0xFF, 0xFF]),
        ]
        transport.writes.clear()
        with pytest.raises(ValueError, match="Fan speed"):
            await fan.set_schedule(
                [
                    fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(12, 0), speed=50),
                    fan_proto.FanSchedulePeriod(datetime.time(12, 0), datetime.time(18, 0), speed=101),
                ]
            )
        assert transport.writes == []
        await fan.set_schedule([fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(20, 0), speed=60)])
        assert [(f[0], f[5]) for f in transport.writes] == [(0x5A, 5), (0xA5, 25)]
    finally:
        await fan.disconnect()
