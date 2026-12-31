"""Tests for Chihiros BLE protocol helpers."""

from __future__ import annotations

import datetime

import pytest

from chihiros_led_control.models import RGB_CHANNELS, WHITE_CHANNELS, WRGB_CHANNELS, LedProtocol, LedSpec
from chihiros_led_control.protocol import dosing as dosing_commands
from chihiros_led_control.protocol import led as commands
from chihiros_led_control.protocol.dosing import parse_notification as parse_dosing_notification
from chihiros_led_control.protocol.frame import calculate_checksum, create_command_encoding, next_message_id
from chihiros_led_control.protocol.led import parse_notification as parse_led_notification
from chihiros_led_control.protocol.notifications import (
    DosingDailyNotification,
    DosingTotalsNotification,
    FanStatusNotification,
    RuntimeNotification,
    SchedulePoint,
    ScheduleSnapshotNotification,
)

pytestmark = pytest.mark.unit

SCHEDULE_SNAPSHOT_PREFIX = [
    0x5B,
    0x17,
    0x30,
    0x00,
    0x01,
    0xFE,
    0x01,
    0x12,
    0x0B,
    0x0D,
    0x0F,
    0x00,
    0x00,
    0x00,
    0x00,
    0x11,
    0x08,
    0x11,
    0x0C,
    0x11,
    0x13,
    0x00,
    0x01,
    0x12,
    0x0B,
]


def framed(values: list[int]) -> bytearray:
    """Add the declared length and checksum used by inbound frames."""
    frame = bytearray(values)
    frame[2] = len(frame) - 4
    frame.append(calculate_checksum(frame) ^ 0xFF)
    return frame


def test_message_id_checksum_and_frame_encoding() -> None:
    """Message IDs skip 0x5A, wrap cleanly, and frames preserve unescaped 0x5A payload bytes."""
    assert next_message_id((0, 89)) == (0, 91)
    assert next_message_id((89, 255)) == (91, 0)
    assert next_message_id((0, 90)) == (0, 91)
    assert next_message_id((1, 89)) == (1, 91)
    assert next_message_id((255, 255)) == (0, 1)

    assert calculate_checksum(bytes([90, 1, 7, 0, 1, 7, 0, 100])) == 100
    assert create_command_encoding(90, 7, (0, 1), [0, 90]) == bytes.fromhex("5a 01 07 00 01 07 00 5a 5a")
    assert create_command_encoding(165, 27, (0, 1), [0, 90]) == bytes.fromhex("a5 01 07 00 01 1b 00 5a 46")
    assert create_command_encoding(90, 7, (0, 90), [0, 100])[3:5] == bytearray([0, 91])


def test_led_basic_and_schedule_command_encodings() -> None:
    """Brightness, auth, manual mode, and delete-auto-setting frames match captures."""
    assert commands.create_set_brightness_command((0, 1), 0, 100) == bytearray([90, 1, 7, 0, 1, 7, 0, 100, 100])
    assert commands.create_base_auth_command((0, 1)) == bytearray([90, 1, 6, 0, 1, 4, 1, 3])
    assert commands.create_switch_to_manual_mode_command((0, 1)) == bytearray([90, 1, 8, 0, 1, 5, 11, 255, 255, 6])

    deleted = commands.create_delete_auto_setting_command(
        (0, 0x17),
        datetime.time(2, 30),
        datetime.time(5, 10),
        1,
        127,
        brightness_channels=4,
    )
    assert deleted == bytearray.fromhex("A5 01 13 00 17 19 02 1E 05 0A 01 7F FF FF FF FF FF FF FF FF 71")


def test_led_auto_point_encodings_and_validation() -> None:
    """SeaLed uses hour/minute, BleLed uses 30-min rounded slots, and ranges are validated."""
    sea = commands.create_auto_point_command((0, 1), 2, 8 * 60 + 30, 80, protocol=LedProtocol.SEA_LED)
    assert (sea[0], sea[2], sea[5], sea[6:-1], sea[-1]) == (
        0x5A,
        9,
        6,
        bytearray([2, 8, 30, 80]),
        calculate_checksum(sea[:-1]),
    )
    assert commands.create_auto_point_command((0, 1), 1, 2880, 90, protocol=LedProtocol.SEA_LED)[6:-1] == bytearray(
        [1, 48, 0, 0x5A]
    )

    assert commands.create_auto_point_command((0, 1), 3, 8 * 60 + 30, 60, protocol=LedProtocol.BLE_LED)[
        6:-1
    ] == bytearray([3, 17, 60])
    assert commands.create_auto_point_command((0, 1), 3, 8 * 60 + 45, 60, protocol=LedProtocol.BLE_LED)[
        6:-1
    ] == bytearray([3, 18, 60])
    assert commands.create_auto_point_command((0, 1), 3, 8 * 60 + 44, 60, protocol=LedProtocol.BLE_LED)[
        6:-1
    ] == bytearray([3, 17, 60])
    assert commands.create_auto_point_command((0, 1), 0, 0, 0, protocol=LedProtocol.BLE_LED)[6:-1] == bytearray(
        [0, 0, 0]
    )
    assert commands.create_auto_point_command((0, 1), 0, 1439, 0, protocol=LedProtocol.BLE_LED)[6:-1] == bytearray(
        [0, 48, 0]
    )
    assert commands.create_auto_point_command((0, 1), 0, 2880, 0, protocol=LedProtocol.BLE_LED)[6:-1] == bytearray(
        [0, 96, 0]
    )

    for kwargs in (
        {"channel": 8, "minutes": 60, "level": 50},
        {"channel": 0, "minutes": -1, "level": 50},
        {"channel": 0, "minutes": 2881, "level": 50},
        {"channel": 0, "minutes": 60, "level": 255},
    ):
        with pytest.raises(ValueError):
            commands.create_auto_point_command((0, 1), protocol=LedProtocol.BLE_LED, **kwargs)


def test_vivid3_fan_and_switch_encodings_and_validation() -> None:
    """VIVID III fan speed, hysteresis thresholds, and switch polarities match captures."""
    assert commands.create_set_fan_speed_command((0, 0xC7), 100) == bytearray.fromhex("5A 01 06 00 C7 0F 64 AB")
    assert commands.create_set_fan_speed_command((0, 0xC5), 53) == bytearray.fromhex("5A 01 06 00 C5 0F 35 F8")
    assert commands.create_set_fan_speed_command((0, 0xCB), 0) == bytearray.fromhex("5A 01 06 00 CB 0F 00 C3")
    for speed in (-1, 101):
        with pytest.raises(ValueError):
            commands.create_set_fan_speed_command((0, 1), speed)

    assert commands.create_vivid3_fan_start_stop_temp_command((0, 2), 38, 33) == bytearray.fromhex(
        "a5 01 07 00 02 2d 26 21 2e"
    )
    assert commands.create_vivid3_fan_start_stop_temp_command((0, 4), 90, 30)[6:8] == bytearray([90, 30])
    for start, stop in ((-1, 33), (38, 256), (300, 33)):
        with pytest.raises(ValueError):
            commands.create_vivid3_fan_start_stop_temp_command((0, 1), start, stop)

    assert commands.create_vivid3_temp_protect_command((0, 1), True) == bytearray.fromhex(
        "5a 01 08 00 01 05 30 ff ff 3d"
    )
    assert commands.create_vivid3_temp_protect_command((0, 1), False) == bytearray.fromhex(
        "5a 01 08 00 01 05 31 ff ff 3c"
    )
    assert commands.create_vivid3_bluetooth_led_command((0, 1), True) == bytearray.fromhex(
        "5a 01 08 00 01 05 33 ff ff 3e"
    )
    assert commands.create_vivid3_bluetooth_led_command((0, 1), False) == bytearray.fromhex(
        "5a 01 08 00 01 05 32 ff ff 3f"
    )


def test_dosing_auth_and_manual_dose_encodings() -> None:
    """Dosing auth frames, large/reserved volumes, and 4-channel limits encode cleanly."""
    assert dosing_commands.create_dose_auth_1_command((0, 4)) == bytearray([165, 1, 6, 0, 4, 4, 4, 3])
    assert dosing_commands.create_dose_auth_2_command((0, 5)) == bytearray([165, 1, 6, 0, 5, 4, 5, 3])
    assert dosing_commands.split_dose_volume_ml(29.0) == (1, 34)
    assert dosing_commands.create_manual_dose_command((0, 6), 2, 29.0)[6:-1] == bytearray([2, 0, 0, 1, 34])
    for volume_ml, expected in ((9.0, (0, 90)), (25.6, (1, 0)), (34.6, (1, 90))):
        assert tuple(dosing_commands.create_manual_dose_command((0, 6), 0, volume_ml)[-3:-1]) == expected
    assert dosing_commands.create_manual_dose_command((0, 6), 3, 2.0)[6] == 3
    for pump_idx in (-1, 4, 8):
        with pytest.raises(ValueError, match="between 0 and 3"):
            dosing_commands.create_manual_dose_command((0, 6), pump_idx, 2.0)


def test_parse_led_runtime_fan_and_invalid_notifications() -> None:
    """Runtime and fan notifications parse accurately, tolerating legacy framing and ignoring unknowns."""
    valid = bytearray.fromhex("5b170a00010a01ffffffffff13888c")
    assert parse_led_notification(valid) == RuntimeNotification(
        firmware_version=23, runtime_minutes=511, raw=bytes(valid)
    )
    bad_length = bytearray(valid)
    bad_length[2] -= 1
    bad_checksum = bytearray(valid)
    bad_checksum[-1] ^= 1
    assert parse_led_notification(bad_length) == RuntimeNotification(firmware_version=23, runtime_minutes=511)
    assert parse_led_notification(bad_checksum) == RuntimeNotification(firmware_version=23, runtime_minutes=511)

    fan = bytearray.fromhex("5b 1b 10 00 01 0b 02 58 19 00 01 00 00 00 00 00 48 22")
    assert parse_led_notification(fan) == FanStatusNotification(
        firmware_version=27, fan_rpm=600, temperature_celsius=25, raw=bytes(fan), fan_present=True
    )
    assert parse_led_notification(bytearray.fromhex("5b 1b 10 00 01 0b 07 bc 19 00 01 00 00 00 00 00 57 22")) == (
        FanStatusNotification(firmware_version=27, fan_rpm=1980, temperature_celsius=25, fan_present=True)
    )
    assert parse_led_notification(bytearray.fromhex("5b 1b 10 00 01 0b 00 1e 18 00 01 00 00 00 00 00 00 22")) == (
        FanStatusNotification(firmware_version=27, fan_rpm=30, temperature_celsius=24, fan_present=True)
    )

    absent = bytearray(fan)
    absent[10] = 0
    assert parse_led_notification(absent).fan_present is False
    assert parse_led_notification(fan[:11]).fan_present is None
    assert parse_led_notification(fan[:10]).fan_present is None

    assert parse_led_notification(bytes([0x5B, 0, 2, 0, 0, 0, 0])) is None
    assert parse_led_notification(bytes([0x00, 0, 3, 0, 0, 0, 0, 0])) is None
    assert parse_led_notification(bytearray([0xB6, 0, 0, 0, 0, 0x4A, 1, 2, 3, 4, 5, 6])) is None
    assert parse_led_notification(bytearray([0x5B, 0, 0, 0, 0, 0x99, 1, 2, 3, 4, 5, 6])) is None


def test_parse_schedule_snapshot_notifications() -> None:
    """Schedule snapshots require channel context, skip metadata, and map levels across model channels."""
    assert (
        parse_led_notification(
            bytearray(
                [
                    0x5B,
                    0x17,
                    0x13,
                    0x00,
                    0x01,
                    0xFE,
                    0x0D,
                    0x0F,
                    0x00,
                    0x0D,
                    0x2D,
                    0x64,
                    0x15,
                    0x0F,
                    0x64,
                    0x15,
                    0x2D,
                    0,
                    0,
                ]
            )
        )
        is None
    )
    assert parse_led_notification(
        framed([*SCHEDULE_SNAPSHOT_PREFIX, 0x08, 0x00, 0x32]), LedSpec(WHITE_CHANNELS)
    ) == ScheduleSnapshotNotification(firmware_version=23, points=(SchedulePoint(8, 0, {"white": 50}),))

    assert parse_led_notification(
        framed([*SCHEDULE_SNAPSHOT_PREFIX, 0x08, 0x00, 0x0A, 0x12, 0x1E, 0x3C]), LedSpec(RGB_CHANNELS)
    ) == ScheduleSnapshotNotification(
        firmware_version=23,
        points=(
            SchedulePoint(8, 0, {"red": 10, "green": 10, "blue": 10}),
            SchedulePoint(18, 30, {"red": 60, "green": 60, "blue": 60}),
        ),
    )

    assert parse_led_notification(
        framed([*SCHEDULE_SNAPSHOT_PREFIX, 0x08, 0x00, 0x0A, 0x12, 0x1E, 0x50]), LedSpec(WRGB_CHANNELS)
    ) == ScheduleSnapshotNotification(
        firmware_version=23,
        points=(
            SchedulePoint(8, 0, {"red": 10, "green": 10, "blue": 10, "white": 10}),
            SchedulePoint(18, 30, {"red": 80, "green": 80, "blue": 80, "white": 80}),
        ),
    )

    captured = framed(
        list(
            bytes.fromhex(
                "5B 15 30 00 01 FE 01 0C 0B 02 04 04 16 09 00 01 3B 02 04 02 16 00 01 0C 0B "
                "09 00 00 09 01 05 10 3B 05 11 00 00 11 01 41 15 3B 41 16 00 00 00 00 00 00"
            )
        )
    )
    parsed_captured = parse_led_notification(captured, LedSpec(WRGB_CHANNELS))
    assert parsed_captured is not None and parsed_captured.firmware_version == 21
    assert [(p.hour, p.minute, p.levels["white"]) for p in parsed_captured.points] == [
        (9, 0, 0),
        (9, 1, 5),
        (16, 59, 5),
        (17, 0, 0),
        (17, 1, 65),
        (21, 59, 65),
        (22, 0, 0),
    ]

    skipped = parse_led_notification(
        framed([*SCHEDULE_SNAPSHOT_PREFIX, 0x0D, 0x0F, 0x00, 0x0D, 0x2D, 0x64, 0x15, 0x0F, 0x64, 0x15, 0x2D, 0x00]),
        LedSpec(WHITE_CHANNELS),
    )
    assert skipped == ScheduleSnapshotNotification(
        firmware_version=23,
        points=(
            SchedulePoint(13, 15, {"white": 0}),
            SchedulePoint(13, 45, {"white": 100}),
            SchedulePoint(21, 15, {"white": 100}),
            SchedulePoint(21, 45, {"white": 0}),
        ),
    )


def test_parse_dosing_notifications() -> None:
    """Dosing lifetime and daily counters decode 16-bit x100 uL values and ignore short frames."""
    totals = bytearray([0x5B, 0x10, 0x10, 0x00, 0x01, 0x1E, 0x04, 0x1F, 0x00, 0x00, 0x05, 0xDC, 0x00, 0x00])
    assert parse_dosing_notification(totals) == DosingTotalsNotification((105500, 0, 150000, 0), raw=bytes(totals))

    daily = bytearray([0x5B, 0x10, 0x0E, 0x00, 0x01, 0x22, 0x00, 0x64, 0x01, 0x90])
    assert parse_dosing_notification(daily) == DosingDailyNotification((10000, 40000), raw=bytes(daily))

    assert parse_dosing_notification(bytearray([0x5B, 0, 0, 0, 0, 0x1E, 0])) is None
    assert parse_dosing_notification(bytearray([0x5B, 0, 0, 0, 0, 0x22, 0])) is None
