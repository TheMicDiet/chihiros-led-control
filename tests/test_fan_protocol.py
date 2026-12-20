"""Unit tests for standalone fan and CO2 override/linked-scene encoders."""

from __future__ import annotations

import datetime

import pytest
from bleak.backends.device import BLEDevice

from chihiros_led_control.devices.fan import ChihirosFan
from chihiros_led_control.protocol import co2 as co2_proto
from chihiros_led_control.protocol import fan as fan_proto
from chihiros_led_control.registry import COOLING_FAN


@pytest.mark.unit
def test_fan_manual_speed_reverses_temp_and_speed() -> None:
    """Manual fan speed frame encodes [normal_mode_temp, speed]."""
    frame = fan_proto.create_fan_manual_speed_command((0, 1), speed=55, normal_mode_temp=28)
    assert list(frame[:6]) == [0x5A, 0x01, 0x07, 0x00, 0x01, 0x07]
    assert list(frame[6:8]) == [28, 55]


@pytest.mark.unit
def test_fan_temperature_alert_and_eco_frames() -> None:
    """Fan temperature range, alert, and echo frames match FAN_CONTROL.md."""
    temp_frame = fan_proto.create_fan_temperature_command((0, 2), low_temp_c=24, high_temp_c=28)
    assert list(temp_frame[:9]) == [0xA5, 0x01, 0x08, 0x00, 0x02, 33, 24, 28, 0xFF]

    alert_frame = fan_proto.create_fan_alert_command((0, 3), alert_temp_c=35)
    assert list(alert_frame[:8]) == [0x5A, 0x01, 0x07, 0x00, 0x03, 40, 35, 0]

    eco_on = fan_proto.create_fan_eco_command((0, 4), enabled=True)
    eco_off = fan_proto.create_fan_eco_command((0, 5), enabled=False)
    assert list(eco_on[6:9]) == [0x22, 0xFF, 0xFF]
    assert list(eco_off[6:9]) == [0x23, 0xFF, 0xFF]


@pytest.mark.unit
def test_fan_validation_errors() -> None:
    """Invalid fan speeds and non-increasing thresholds raise ValueError."""
    with pytest.raises(ValueError, match="Fan speed"):
        fan_proto.create_fan_manual_speed_command((0, 1), speed=101)
    with pytest.raises(ValueError, match="below high"):
        fan_proto.create_fan_temperature_command((0, 1), low_temp_c=28, high_temp_c=28)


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
    """Standalone fan 0x5B/0x25 frames decode three live temperatures."""
    raw = bytes([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    parsed = fan_proto.parse_notification(raw)
    assert parsed is not None
    assert parsed.t1_c == pytest.approx(25.5)
    assert parsed.t2_c == pytest.approx(26.0)
    assert parsed.t3_c == pytest.approx(28.0)


@pytest.mark.component
def test_fan_driver_dispatches_temperature_notifications() -> None:
    """ChihirosFan parses 0x5B/0x25 frames, records the latest reading, and notifies subscribers."""
    device = BLEDevice("FA:CE:C0:00:00:15", "DYFAN-test", None)
    fan = ChihirosFan(device, COOLING_FAN)
    received: list[fan_proto.FanTemperatureNotification] = []
    fan.add_notification_callback(received.append)  # type: ignore[arg-type]
    raw = bytearray([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    fan._notification_handler(None, raw)
    assert fan.last_temperature_notification is not None
    assert fan.last_temperature_notification.t1_c == pytest.approx(25.5)
    assert len(received) == 1
    assert received[0].t1_c == pytest.approx(25.5)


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
    """Linked-scene offset wraps endpoints and encodes midnight end as 23:59."""
    frame = co2_proto.create_linked_scene_command(
        (0, 8), datetime.time(23, 0), datetime.time(23, 30), offset_minutes=30
    )
    # 23:00+30 = 23:30, 23:30+30 = 00:00 -> encoded as 23:59
    assert list(frame[5:12]) == [0x26, 23, 30, 23, 59, 0x7F, 0x64]
