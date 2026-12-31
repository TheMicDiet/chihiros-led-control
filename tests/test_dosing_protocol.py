"""Protocol tests for dosing-pump and magnetic-stirrer commands.

Expected bytes follow the reverse engineering of My Chihiros 2.8.59
(``chihiros_xapk/DOSING_CONTROL.md``): all pump/stirrer frames use header
``0xA5`` with payload bytes sent verbatim (no reserved-byte escaping), and
volumes ride as 0.1 mL buckets ``(hi << 8 | lo)``.
"""

from __future__ import annotations

import pytest

from chihiros_led_control.protocol import dosing as commands
from chihiros_led_control.protocol import stirrer as stirrer_protocol
from chihiros_led_control.protocol.dosing import DosingMode, DosingWorkPoint, parse_notification
from chihiros_led_control.protocol.frame import calculate_checksum
from chihiros_led_control.protocol.notifications import DosingDailyNotification, DosingTotalsNotification
from chihiros_led_control.protocol.stirrer import (
    stirrer_dosage_for_seconds,
    stirrer_seconds_for_dosage,
    validate_stirrer_work_points,
)

pytestmark = pytest.mark.unit

MSG_ID = (0, 6)


def _payload(frame: bytes | bytearray) -> list[int]:
    """Return the command payload of an encoded frame (mode byte excluded)."""
    return list(frame[6:-1])


def test_dosing_volume_dosing_set_and_manual_dose_encoding() -> None:
    """Volumes floor to 0.1 mL buckets; dosingSet and manual dose share volume encoding."""
    assert commands.encode_dose_volume_ml(105.5) == (4, 31)
    assert commands.encode_dose_volume_ml(0.0) == (0, 0)
    assert commands.encode_dose_volume_ml(2.0) == (0, 20)
    assert commands.encode_dose_volume_ml(6553.5) == (255, 255)
    assert commands.encode_dose_volume_ml(105.55) == (4, 31)
    assert commands.encode_dose_volume_ml(0.7) == (0, 7)
    with pytest.raises(ValueError, match="between 0 and"):
        commands.encode_dose_volume_ml(6553.6)
    with pytest.raises(ValueError, match="between 0 and"):
        commands.encode_dose_volume_ml(-0.1)

    assert stirrer_dosage_for_seconds(10) == pytest.approx(6.0)
    assert stirrer_seconds_for_dosage(6.0) == pytest.approx(10.0)

    frame = commands.create_dosing_set_command(MSG_ID, 0, 10.0, 127, is_first_setting=True)
    assert (frame[0], frame[5], _payload(frame)) == (165, 27, [0, 127, 1, 0, 0, 100])
    assert _payload(commands.create_dosing_set_command(MSG_ID, 3, 0.0, 1, is_first_setting=False)) == [3, 1, 1, 1, 0, 0]
    assert _payload(commands.create_dosing_set_command(MSG_ID, 0, None, 127, is_first_setting=True))[-2:] == [255, 255]
    assert _payload(commands.create_dosing_set_command(MSG_ID, 0, 6553.4, 127, is_first_setting=True))[-2:] == [
        255,
        254,
    ]
    with pytest.raises(ValueError, match="Daily dose"):
        commands.create_dosing_set_command(MSG_ID, 0, 6553.5, 127, is_first_setting=True)
    assert _payload(
        commands.create_dosing_schedule_command(MSG_ID, 0, DosingMode.SINGLE, [DosingWorkPoint(0, 0, 6553.5)])[0]
    )[-2:] == [255, 255]
    assert _payload(commands.create_manual_dose_command(MSG_ID, 3, 105.5)) == [3, 0, 0, 4, 31]
    with pytest.raises(ValueError, match="Channel"):
        commands.create_dosing_set_command(MSG_ID, 4, 1.0, 127, is_first_setting=True)
    with pytest.raises(ValueError, match="Pump index"):
        commands.create_manual_dose_command(MSG_ID, 4, 1.0)
    with pytest.raises(ValueError, match="Frequency"):
        commands.create_dosing_set_command(MSG_ID, 0, 1.0, 256, is_first_setting=True)


def test_dosing_schedule_modes_batching_and_validation() -> None:
    """Single/auto emit per-point frames, timer batches 54-byte chunks, free encodes windows, and errors fail."""
    points = [DosingWorkPoint(8, 30, volume_ml=2.5), DosingWorkPoint(20, 0, volume_ml=105.5)]
    for mode in (DosingMode.SINGLE, DosingMode.AUTO):
        frames = commands.create_dosing_schedule_command(MSG_ID, 1, mode, points)
        assert [(f[0], f[5], _payload(f)) for f in frames] == [
            (165, 21, [1, int(mode), 8, 30, 0, 25]),
            (165, 21, [1, int(mode), 20, 0, 4, 31]),
        ]

    timer_points = [DosingWorkPoint(hour, 0, volume_ml=5.0) for hour in range(13)]
    timer_frames = commands.create_dosing_schedule_command(MSG_ID, 0, DosingMode.TIMER, timer_points)
    assert len(timer_frames) == 1 and timer_frames[0][5] == 21 and len(timer_frames[0]) - 7 == 54
    assert list(timer_frames[0][6:12]) == [0, 3, 0, 0, 0, 50]
    assert list(timer_frames[0][6:-1])[2::4] == list(range(13))

    more = commands.create_dosing_schedule_command(
        MSG_ID, 0, DosingMode.TIMER, [DosingWorkPoint(h % 24, 0, volume_ml=5.0) for h in range(25)]
    )
    assert [len(f) - 7 for f in more] == [54, 50] and list(more[1][6:8]) == [0, 3]

    free = commands.create_dosing_schedule_command(
        MSG_ID,
        1,
        DosingMode.FREE,
        [DosingWorkPoint(8, 0, duration_minutes=120, number=3), DosingWorkPoint(23, 0, duration_minutes=180, number=1)],
    )
    assert len(free) == 1 and free[0][5] == 23 and _payload(free[0]) == [1, 8, 0, 10, 0, 3, 23, 0, 26, 0, 1]

    with pytest.raises(ValueError, match="At least one work point"):
        commands.create_dosing_schedule_command(MSG_ID, 0, DosingMode.TIMER, [])
    with pytest.raises(ValueError, match="Channel"):
        commands.create_dosing_schedule_command(MSG_ID, 4, DosingMode.TIMER, [DosingWorkPoint(0, 0, 1.0)])
    with pytest.raises(ValueError, match="wall-clock"):
        commands.create_dosing_schedule_command(MSG_ID, 0, DosingMode.SINGLE, [DosingWorkPoint(24, 0, 1.0)])
    with pytest.raises(ValueError, match="duration"):
        commands.create_dosing_schedule_command(MSG_ID, 0, DosingMode.FREE, [DosingWorkPoint(0, 0, duration_minutes=0)])
    with pytest.raises(ValueError, match="1 and 1440"):
        commands.create_dosing_schedule_command(
            MSG_ID, 0, DosingMode.FREE, [DosingWorkPoint(8, 0, duration_minutes=1441)]
        )
    with pytest.raises(ValueError, match="1 and 255"):
        commands.create_dosing_schedule_command(
            MSG_ID, 0, DosingMode.FREE, [DosingWorkPoint(8, 0, duration_minutes=120, number=0)]
        )


def test_dosing_reset_calibrate_delay_active_and_color_commands() -> None:
    """Reset, calibration rounding/bounds, delay, active/compensation, and color frames match spec."""
    channel = commands.create_reset_dosing_channel_command(MSG_ID, 2)
    totals = commands.create_reset_total_dosing_command(MSG_ID, 2)
    assert (channel[5], _payload(channel)) == (5, [27, 255, 255])
    assert (totals[5], _payload(totals)) == (5, [23, 255, 255])

    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, seconds=10)) == [0, 10, 255, 255]
    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, volume_ml=2.5)) == [0, 255, 2, 50]
    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, seconds=10, volume_ml=8.0)) == [0, 10, 8, 0]
    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, volume_ml=2.999)) == [0, 255, 2, 100]
    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, volume_ml=0.999)) == [0, 255, 0, 100]
    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, volume_ml=2.994)) == [0, 255, 2, 99]
    assert _payload(commands.create_dosing_calibrate_command(MSG_ID, 0, volume_ml=2.985)) == [0, 255, 2, 99]
    with pytest.raises(ValueError, match="seconds"):
        commands.create_dosing_calibrate_command(MSG_ID, 0, seconds=256)
    with pytest.raises(ValueError, match="0 and 254"):
        commands.create_dosing_calibrate_command(MSG_ID, 0, seconds=255)
    with pytest.raises(ValueError, match="volume"):
        commands.create_dosing_calibrate_command(MSG_ID, 0, volume_ml=256.0)

    delay_on = commands.create_set_dosing_delay_command(MSG_ID, True)
    assert (delay_on[5], _payload(delay_on)) == (31, [1])
    assert _payload(commands.create_set_dosing_delay_command(MSG_ID, False)) == [0]
    active = commands.create_dosing_active_compensation_command(MSG_ID, 3, active=True, compensate=False)
    assert (active[5], _payload(active)) == (32, [3, 0, 1])
    assert _payload(commands.create_dosing_active_compensation_command(MSG_ID, 3, active=False, compensate=True)) == [
        3,
        1,
        0,
    ]
    with pytest.raises(ValueError, match="Channel"):
        commands.create_dosing_active_compensation_command(MSG_ID, 4, active=True, compensate=False)
    color = commands.create_dosing_channel_color_command(MSG_ID, 2, 3)
    assert (color[5], _payload(color)) == (59, [2, 3])
    assert _payload(stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 3, 5, 10)) == [3, 0, 5, 10]
    with pytest.raises(ValueError, match="Channel"):
        stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 4, 5, 10)


def test_stirrer_temp_run_pre_second_and_work_point_validation() -> None:
    """GeneralTempSet duration-first layout, pre-second range, and inclusive stirrer intervals match spec."""
    unlimited = commands.create_general_temp_run_command(MSG_ID, {2: True})
    assert (unlimited[5], _payload(unlimited)) == (20, [255, 255, 255, 255, 1, 255, 255, 255, 255, 255])
    assert _payload(commands.create_general_temp_run_command(MSG_ID, {0: False}))[2] == 0
    timed = commands.create_general_temp_run_command(MSG_ID, {3: True}, seconds=90)
    assert _payload(timed) == [1, 30, 255, 255, 255, 1, 255, 255, 255, 255]
    with pytest.raises(ValueError, match="Duration"):
        commands.create_general_temp_run_command(MSG_ID, {0: True}, seconds=15360)
    for channel in range(4, 9):
        with pytest.raises(ValueError, match="channels 1–4"):
            commands.create_general_temp_run_command(MSG_ID, {0: True, channel: False})

    # 60s -> ceil(60/60) + 1 = 2-minute span (inclusive): 08:00..08:02 overlaps 08:02.
    with pytest.raises(ValueError, match="overlap"):
        validate_stirrer_work_points(
            [
                DosingWorkPoint(8, 0, volume_ml=stirrer_dosage_for_seconds(60)),
                DosingWorkPoint(8, 2, volume_ml=stirrer_dosage_for_seconds(30)),
            ]
        )
    # 08:03 clears 08:00..08:02 without pre-stir, but overlaps with pre_seconds > 0 (effective start 08:02).
    points_with_gap = [
        DosingWorkPoint(8, 0, volume_ml=stirrer_dosage_for_seconds(60)),
        DosingWorkPoint(8, 3, volume_ml=stirrer_dosage_for_seconds(30)),
    ]
    validate_stirrer_work_points(points_with_gap)
    with pytest.raises(ValueError, match="overlap"):
        validate_stirrer_work_points(points_with_gap, pre_seconds=10)
    # Combined duration + pre-stir cannot exceed 999 s.
    with pytest.raises(ValueError, match="999 seconds"):
        validate_stirrer_work_points([DosingWorkPoint(8, 0, volume_ml=stirrer_dosage_for_seconds(950))], pre_seconds=50)
    validate_stirrer_work_points(
        [
            DosingWorkPoint(0, 0, volume_ml=stirrer_dosage_for_seconds(30)),
            DosingWorkPoint(23, 59, volume_ml=stirrer_dosage_for_seconds(30)),
        ]
    )

    frame = stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 0, 90, 20)
    assert (frame[5], _payload(frame), frame[-1]) == (42, [0, 0, 90, 20], calculate_checksum(frame[:-1]))
    assert _payload(stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 0, 0, 0)) == [0, 0, 0, 0]
    assert _payload(stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 3, 999, 20)) == [3, 3, 231, 20]
    with pytest.raises(ValueError):
        stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 0, 1000, 20)
    for speed in (-1, 21, 40):
        with pytest.raises(ValueError):
            stirrer_protocol.create_stirrer_pre_second_command(MSG_ID, 0, 90, speed)


def test_parse_captured_firmware_reply_frames() -> None:
    """0x5B uplink replies (fw 07.25.18 quirk) parse with identical scaling."""
    today_frame = bytes.fromhex("5b 01 0a 00 01 22 02 58 08 04 01 53 00 c3 7f")
    assert parse_notification(today_frame) == DosingDailyNotification((60000, 205200, 33900, 19500), today_frame)

    lifetime_frame = bytes.fromhex("5b 01 0a 00 02 1e 02 b2 27 7c 08 7a 07 30 84")
    assert parse_notification(lifetime_frame) == DosingTotalsNotification(
        (69000, 1010800, 217000, 184000), lifetime_frame
    )
