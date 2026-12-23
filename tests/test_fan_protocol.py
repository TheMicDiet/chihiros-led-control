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
def test_fan_manual_speed_reverses_temp_and_speed() -> None:
    """Manual fan speed frame encodes [normal_mode_temp, speed]."""
    frame = fan_proto.create_fan_manual_speed_command((0, 1), speed=55, normal_mode_temp=28)
    assert list(frame[:6]) == [0x5A, 0x01, 0x07, 0x00, 0x01, 0x07]
    assert list(frame[6:8]) == [28, 55]


@pytest.mark.unit
def test_fan_temperature_alert_calibrate_and_eco_frames() -> None:
    """Fan temperature range, alert, calibration, and eco frames match FAN_CONTROL.md."""
    temp_frame = fan_proto.create_fan_temperature_command((0, 2), low_temp_c=24, high_temp_c=28)
    assert list(temp_frame[:9]) == [0xA5, 0x01, 0x08, 0x00, 0x02, 33, 24, 28, 0xFF]

    alert_frame = fan_proto.create_fan_alert_command((0, 3), alert_temp_c=35)
    assert list(alert_frame[:8]) == [0x5A, 0x01, 0x07, 0x00, 0x03, 40, 35, 0]

    calibrate_frame = fan_proto.create_fan_calibrate_command((0, 4), temp_c=26.4)
    assert list(calibrate_frame[:8]) == [0x5A, 0x01, 0x07, 0x00, 0x04, 47, 26, 4]

    eco_on = fan_proto.create_fan_eco_command((0, 5), enabled=True)
    eco_off = fan_proto.create_fan_eco_command((0, 6), enabled=False)
    assert list(eco_on[6:9]) == [0x22, 0xFF, 0xFF]
    assert list(eco_off[6:9]) == [0x23, 0xFF, 0xFF]


@pytest.mark.unit
def test_fan_validation_errors() -> None:
    """Invalid fan speeds, temperatures, weekdays, and equal endpoints raise ValueError."""
    with pytest.raises(ValueError, match="Fan speed"):
        fan_proto.create_fan_manual_speed_command((0, 1), speed=101)
    with pytest.raises(ValueError, match="below high"):
        fan_proto.create_fan_temperature_command((0, 1), low_temp_c=28, high_temp_c=28)
    with pytest.raises(ValueError, match="Alert temperature"):
        fan_proto.create_fan_alert_command((0, 1), alert_temp_c=101)
    with pytest.raises(ValueError, match="Calibration temperature"):
        fan_proto.create_fan_calibrate_command((0, 1), temp_c=-0.1)
    with pytest.raises(ValueError, match="weekdays"):
        fan_proto.create_fan_schedule_command(
            (0, 1), fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(12, 0), speed=50, weekdays=0)
        )
    with pytest.raises(ValueError, match="differ"):
        fan_proto.create_fan_schedule_command(
            (0, 1), fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(8, 0), speed=50, weekdays=127)
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("start", "end"),
    [(datetime.time(8, 0, 1), datetime.time(8, 0, 59)), (datetime.time(23, 59), datetime.time(0, 0))],
)
def test_fan_schedule_rejects_equal_wire_endpoints(start: datetime.time, end: datetime.time) -> None:
    """Distinct wall times cannot collapse to the same encoded minute."""
    with pytest.raises(ValueError, match="differ"):
        fan_proto.create_fan_schedule_command((0, 1), fan_proto.FanSchedulePeriod(start, end, 50, 127))


@pytest.mark.unit
def test_fan_schedule_and_reset_frames() -> None:
    """Timed fan schedule reuses 0xA5/25 with speed in channel 1 and clears via 0x5A/5[0x28]."""
    period = fan_proto.FanSchedulePeriod(datetime.time(8, 0), datetime.time(20, 30), speed=65, weekdays=0x7F)
    frame = fan_proto.create_fan_schedule_command((0, 9), period)
    assert list(frame[:14]) == [0xA5, 0x01, 0x13, 0x00, 0x09, 25, 8, 0, 20, 30, 0, 0x7F, 65, 0xFF]

    reset = fan_proto.create_fan_reset_schedule_command((0, 10))
    assert list(reset[:9]) == [0x5A, 0x01, 0x08, 0x00, 0x0A, 5, 0x28, 0xFF, 0xFF]


@pytest.mark.unit
def test_fan_temperature_notification_parser() -> None:
    """Standalone fan 0x5B/0x25 frames decode humidity, ambient temperature, and water temperature."""
    raw = bytes([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    parsed = fan_proto.parse_notification(raw)
    assert parsed is not None
    assert parsed.humidity_percent == pytest.approx(25.5)
    assert parsed.ambient_temperature_celsius == pytest.approx(26.0)
    assert parsed.water_temperature_celsius == pytest.approx(28.0)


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
async def test_fan_driver_dispatches_temperature_notifications() -> None:
    """ChihirosFan parses 0x5B/0x25 frames delivered by the BLE transport."""
    transport = ScriptedTransport(name="DYFAN-test", realtime=False)
    fan = ChihirosFan(ScriptedBLEDevice(transport.name, transport.address), COOLING_FAN, transport=transport)
    received: list[fan_proto.FanTemperatureNotification] = []
    fan.add_notification_callback(
        lambda item: received.append(item) if isinstance(item, fan_proto.FanTemperatureNotification) else None
    )
    raw = bytes([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    transport.expect(0x5A, 7, respond=lambda _frame: [raw])
    try:
        await fan.set_speed(40)
        assert fan.last_temperature_notification is not None
        assert fan.last_temperature_notification.water_temperature_celsius == pytest.approx(28.0)
        assert len(received) == 1
        assert received[0].humidity_percent == pytest.approx(25.5)
        assert received[0].ambient_temperature_celsius == pytest.approx(26.0)
        assert received[0].water_temperature_celsius == pytest.approx(28.0)
    finally:
        await fan.disconnect()


@pytest.mark.component
async def test_fan_driver_commands_and_schedule_validation() -> None:
    """ChihirosFan validates schedules before clearing, batches frames, and preserves normal-mode temp."""
    transport = ScriptedTransport(name="DYFAN-test", realtime=False)
    fan = ChihirosFan(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
    try:
        await fan.query_status()
        await fan.set_speed(50, normal_mode_temp=27)
        await fan.set_speed(70)
        await fan.set_temperature_range(24, 29)
        await fan.set_alert_temperature(34)
        await fan.calibrate_temperature(26.3)
        await fan.set_eco_mode(True)
        await fan.clear_schedule()
        # Filter out auth prelude (0x5A, 0x04) and clock sync (0x5A, 0x09) frames.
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


@pytest.mark.unit
def test_co2_apro_override_and_cancel_frames() -> None:
    """APRO temporary override and cancel frames match CO2_CONTROL.md."""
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

    cancel_frame = co2_proto.create_cancel_override_command((0, 7))
    assert list(cancel_frame[:9]) == [0xA5, 0x01, 0x08, 0x00, 0x07, 0x14, 0xFF, 0xFF, 0xFF]


@pytest.mark.unit
def test_co2_linked_scene_applies_offset_and_midnight_end() -> None:
    """Linked-scene offset wraps endpoints, encodes midnight end as 23:59, and rejects zero-length windows."""
    frame = co2_proto.create_linked_scene_command(
        (0, 8), datetime.time(23, 0), datetime.time(23, 30), offset_minutes=30
    )
    # 23:00+30 = 23:30, 23:30+30 = 00:00 -> encoded as 23:59
    assert list(frame[5:12]) == [0x26, 23, 30, 23, 59, 0x7F, 0x64]
    with pytest.raises(ValueError, match="differ"):
        co2_proto.create_linked_scene_command((0, 9), datetime.time(10, 0), datetime.time(10, 0))
    with pytest.raises(ValueError, match="differ"):
        co2_proto.create_linked_scene_command((0, 10), datetime.time(23, 59), datetime.time(0, 0))


@pytest.mark.unit
def test_co2_new_manual_command_frames() -> None:
    """New/Smart CO2 manual command encodes 0x5A/0x27 with 0x64 (on) or 0x00 (off)."""
    on_frame = co2_proto.create_new_co2_manual_command((0, 11), on=True)
    off_frame = co2_proto.create_new_co2_manual_command((0, 12), on=False)
    assert list(on_frame[:7]) == [0x5A, 0x01, 0x06, 0x00, 0x0B, 0x27, 0x64]
    assert list(off_frame[:7]) == [0x5A, 0x01, 0x06, 0x00, 0x0C, 0x27, 0x00]
