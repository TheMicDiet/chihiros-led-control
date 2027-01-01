"""Command-line arguments and output through real device drivers."""

from __future__ import annotations

import re

import pytest
from bleak.backends.device import BLEDevice
from bleak_retry_connector import BleakError
from dosing_frames import dydose_daily_frame
from typer.testing import CliRunner

from chihiros_led_control.cli import BluetoothAccess, CliDevice, app
from chihiros_led_control.devices import (
    ChihirosCo2Controller,
    ChihirosDevice,
    ChihirosDosingPump,
    ChihirosFan,
    ChihirosHeater,
    ChihirosMagStirrer,
)
from chihiros_led_control.exceptions import DeviceNotFound
from chihiros_led_control.models import DeviceKind
from chihiros_led_control.registry import detect_model
from chihiros_led_control.testing import ScriptedTransport

pytestmark = pytest.mark.component
RUNNER = CliRunner()
ADDRESS = "AA:BB:CC:DD:EE:FF"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def unstyle(text: str) -> str:
    """Strip ANSI escape codes from CLI output."""
    return _ANSI_RE.sub("", text)


class BluetoothPeripheral:
    """A discoverable fixture peripheral with the real driver and GATT transport."""

    def __init__(self, name: str) -> None:
        """Advertise one Chihiros device at the test Bluetooth address."""
        self.device = BLEDevice(ADDRESS, name, None)
        self.ble = ScriptedTransport(name=name, realtime=False)
        self.access = BluetoothAccess(connect=self.connect, discover=self.discover)

    async def connect(self, address: str) -> CliDevice:
        """Return the appropriate real driver for this peripheral."""
        if address != self.device.address:
            raise DeviceNotFound(address)
        model = detect_model(self.device.name)
        driver = {
            DeviceKind.LED: ChihirosDevice,
            DeviceKind.DOSING_PUMP: ChihirosDosingPump,
            DeviceKind.FAN: ChihirosFan,
            DeviceKind.MAG_STIRRER: ChihirosMagStirrer,
            DeviceKind.HEATER: ChihirosHeater,
            DeviceKind.CO2_CONTROLLER: ChihirosCo2Controller,
        }[model.device_kind]
        return driver(self.device, model, transport=self.ble)

    async def discover(self, _timeout: int) -> list[BLEDevice]:
        """Return the peripheral currently advertising."""
        return [self.device]


def test_list_devices_and_driver_value_errors_surface_cleanly() -> None:
    """Discovery formats devices and driver ValueErrors become CLI parameter errors for every family."""
    listed = BluetoothPeripheral("DYMIXR-test")
    result = RUNNER.invoke(app, ["list-devices"], obj=listed.access)
    assert result.exit_code == 0, result.output
    assert all(text in result.output for text in ("DYMIXR-test", ADDRESS, "Mag Stirrer"))

    def fail(_frame: bytes) -> list[bytes]:
        raise ValueError("peripheral rejected command")

    cases = (
        ("DYNA2-test", ["turn-on", ADDRESS]),
        ("DYTDOS-test", ["dosing", "dose", ADDRESS, "1", "2"]),
        ("DYMIXR-test", ["stirrer", "on", ADDRESS, "1"]),
        ("DYHET-test", ["heater", "mode", ADDRESS, "manual"]),
        ("DYFAN-test", ["fan", "set-speed", ADDRESS, "40"]),
        ("DYPCO2-test", ["co2", "sync-clock", ADDRESS]),
    )
    for name, arguments in cases:
        peripheral = BluetoothPeripheral(name)
        peripheral.ble.expect(90, 4, respond=fail)
        peripheral.ble.expect(165, 4, respond=fail)
        err = RUNNER.invoke(app, arguments, obj=peripheral.access)
        assert err.exit_code == 2 and "peripheral rejected command" in unstyle(err.output)
        assert not peripheral.ble.is_connected


def test_calibrated_led_cli_requires_all_channels() -> None:
    """A one-shot CLI invocation cannot guess an omitted channel on a calibrated lamp."""
    lamp = BluetoothPeripheral("DYWPR120-test")
    result = RUNNER.invoke(app, ["set-brightness", ADDRESS, "140"], obj=lamp.access)
    assert result.exit_code == 2
    assert "provide all channel levels" in unstyle(result.output)
    assert not lamp.ble.writes

    result = RUNNER.invoke(app, ["set-brightness", ADDRESS, "140", "0", "0", "0"], obj=lamp.access)
    assert result.exit_code == 0, result.output
    # Lower the other channels before applying red overdrive.
    assert [frame[6:8] for frame in lamp.ble.writes if frame[5] == 7] == [
        b"\x01\x00",
        b"\x02\x00",
        b"\x03\x00",
        b"\x00\x8c",
    ]


def test_cli_local_validation_rejects_invalid_inputs_before_bluetooth() -> None:
    """Invalid arguments fail locally before opening Bluetooth."""
    cases = (
        (
            ["dosing", "schedule", ADDRESS, "1", "08:00-09:00:256", "--mode", "free"],
            "Dose count must be between 1 and 255",
        ),
        (["dosing", "program", ADDRESS, "1", "--weekdays", "monday"], "requires --daily-ml"),
        (["dosing", "program", ADDRESS, "1", "--first-setting"], "requires --daily-ml"),
        (["dosing", "schedule", ADDRESS, "1", "25:00:1"], "expected HH:MM:ML"),
        (["stirrer", "schedule", ADDRESS, "1", "08:00:0", "--pre-seconds", "0"], "between 1 and 999 seconds"),
        (["heater", "manual-set", ADDRESS, "27", "201"], "divisible by 10 watts"),
        (["co2", "schedule", ADDRESS, "25:00", "17:15"], "Invalid time"),
        (["co2", "schedule", ADDRESS, "08:45", "17:60", "--disable"], "Invalid time"),
        (["co2", "schedule", ADDRESS, "not-a-time", "17:15"], "expected HH:MM"),
        (["co2", "schedule", ADDRESS, "08:00", "09:00", "12:00"], "START and END"),
    )
    for args, message in cases:
        result = RUNNER.invoke(app, args)
        assert result.exit_code != 0 and message in unstyle(result.output)

    for args in (
        ["on", ADDRESS, "5"],
        ["off", ADDRESS, "8"],
        ["speed", ADDRESS, "1", "12"],
        ["speed", ADDRESS, "5", "12", "--pre-seconds", "3"],
        ["speed", ADDRESS, "6", "12", "--pre-seconds", "3", "--restart"],
        ["schedule", ADDRESS, "5", "08:00:10", "--pre-seconds", "0"],
        ["schedule", ADDRESS, "1", "08:00:10"],
        ["schedule", ADDRESS, "1", "08:00:950", "--pre-seconds", "100"],
        ["schedule", ADDRESS, "1", "08:00:10", "08:03:10", "--pre-seconds", "1"],
    ):
        peripheral = BluetoothPeripheral("DYMIXR-test")
        result = RUNNER.invoke(app, ["stirrer", *args], obj=peripheral.access)
        assert result.exit_code == 2 and peripheral.ble.connections == 0 and not peripheral.ble.writes

    for args in (
        ["program", ADDRESS, "1", "--daily-ml", "6553.5", "--no-compensate"],
        ["active", ADDRESS, "1", "--disable"],
        ["active", ADDRESS, "1", "--compensate"],
        ["active", ADDRESS, "5", "--disable", "--no-compensate"],
        ["active", ADDRESS, "8", "--enable", "--no-compensate"],
        ["dose", ADDRESS, "5", "1.0"],
    ):
        peripheral = BluetoothPeripheral("DYTDOS-test")
        result = RUNNER.invoke(app, ["dosing", *args], obj=peripheral.access)
        assert result.exit_code == 2 and peripheral.ble.connections == 0 and not peripheral.ble.writes

    for offset in ("721", "-721"):
        peripheral = BluetoothPeripheral("DYNCO2-test")
        result = RUNNER.invoke(
            app, ["co2", "linked-scene", ADDRESS, "09:00", "17:00", "--offset", offset], obj=peripheral.access
        )
        assert result.exit_code == 2 and peripheral.ble.connections == 0 and peripheral.ble.writes == []


def test_cli_stirrer_schedule_validates_but_does_not_write_pre_run() -> None:
    """A combined 999 seconds is valid and must not overwrite speed or pre-run."""
    peripheral = BluetoothPeripheral("DYMIXR-test")
    result = RUNNER.invoke(
        app, ["stirrer", "schedule", ADDRESS, "1", "08:00:950", "--pre-seconds", "49"], obj=peripheral.access
    )
    assert result.exit_code == 0, result.output
    assert [frame[6:-1] for frame in peripheral.ble.writes if frame[5] == 21] == [bytes([0, 3, 8, 0, 22, 68])]
    assert all(frame[5] != 42 for frame in peripheral.ble.writes)


def test_cli_wrong_family_and_ansi_sanitization() -> None:
    """Wrong-family commands do no I/O and sanitize control sequences in device names."""
    cases = (
        ("DYMIXR-test", ["dosing", "dose", ADDRESS, "1", "2.5"], "not a dosing pump"),
        ("DYMIXR\x1b[31m-evil", ["dosing", "dose", ADDRESS, "1", "2.5"], "DYMIXR?[31m-evil"),
        ("DYMIXR-test", ["co2", "sync-clock", ADDRESS], "not a CO2 controller"),
        ("DYMIXR-test", ["co2", "schedule", ADDRESS, "08:45", "17:15"], "not a CO2 controller"),
    )
    for name, args, expected in cases:
        peripheral = BluetoothPeripheral(name)
        result = RUNNER.invoke(app, args, obj=peripheral.access)
        assert result.exit_code == 2 and expected in unstyle(result.output)
        assert peripheral.ble.writes == [] and not peripheral.ble.is_connected


def test_dosing_program_flags_and_readback_fallbacks() -> None:
    """CLI translates 1-based channels/weekdays, respects explicit flags, and handles missing counter replies."""
    for flags, flag_byte in (([], "01"), (["--first-setting"], "00"), (["--not-first-setting"], "01")):
        peripheral = BluetoothPeripheral("DYDOSE-test")
        if not flags:
            peripheral.ble.expect(165, 4, [5], respond=[dydose_daily_frame(second=27)])
        result = RUNNER.invoke(
            app,
            [
                "dosing",
                "program",
                ADDRESS,
                "2",
                "08:30:2.5",
                "--daily-ml",
                "10",
                "--weekdays",
                "monday",
                "--no-compensate",
                *flags,
            ],
            obj=peripheral.access,
        )
        assert result.exit_code == 0, result.output or result.exception
        assert [frame[5:-1].hex(" ") for frame in peripheral.ble.writes if frame[0] == 165] == [
            *([] if flags else ["04 05"]),
            "20 01 00 01",
            f"1b 01 40 01 {flag_byte} 00 64",
            "15 01 03 08 1e 00 19",
        ]
        assert peripheral.ble.connections == 1 and not peripheral.ble.is_connected

    for daily in (True, False):
        peripheral = BluetoothPeripheral("DYDOSE-test")
        result = RUNNER.invoke(
            app,
            [
                "dosing",
                "program",
                ADDRESS,
                "1",
                "08:30:2.5",
                "--no-compensate",
                *(["--daily-ml", "10"] if daily else []),
            ],
            obj=peripheral.access,
        )
        assert result.exit_code == 0, result.output or result.exception
        assert [frame[5] for frame in peripheral.ble.writes if frame[0] == 165] == (
            [4, 32, 27, 21] if daily else [32, 21]
        )
        assert not daily or peripheral.ble.writes[-2][9] == 0


@pytest.mark.parametrize(
    ("model", "command", "writes_activation"),
    [
        ("DYDOSE-test", "schedule", True),
        ("DYTDOS-test", "schedule", False),
        ("DYDOSE-test", "program", True),
        ("DYTDOS-test", "program", True),
    ],
)
def test_dosing_cli_only_writes_explicit_compensation(model: str, command: str, writes_activation: bool) -> None:
    """Missing compensation is rejected before BLE when the write shares an activation frame."""
    args = ["dosing", command, ADDRESS, "1", "08:30:2.5"]
    peripheral = BluetoothPeripheral(model)
    result = RUNNER.invoke(app, args, obj=peripheral.access)
    if not writes_activation:
        assert result.exit_code == 0, result.output
        assert [frame[5] for frame in peripheral.ble.writes if frame[0] == 165] == [21]
        return

    assert result.exit_code == 2 and "interrupt compensation" in unstyle(result.output)
    assert peripheral.ble.writes == []
    for option, byte in (("--compensate", "01"), ("--no-compensate", "00")):
        peripheral = BluetoothPeripheral(model)
        result = RUNNER.invoke(app, [*args, option], obj=peripheral.access)
        assert result.exit_code == 0, result.output or result.exception
        assert [frame[6:-1].hex(" ") for frame in peripheral.ble.writes if frame[5] == 32] == [f"00 {byte} 01"]


def test_cli_surfaces_failed_dose_without_repeating_it() -> None:
    """A command-level error leaves the ambiguous physical dose unrepeated."""
    peripheral = BluetoothPeripheral("DYDOSE-test")
    peripheral.ble.expect(165, 27, [0], fail=True)
    result = RUNNER.invoke(app, ["dosing", "dose", ADDRESS, "1", "2.5"], obj=peripheral.access)
    assert result.exit_code == 1 and isinstance(result.exception, BleakError)
    assert [frame[6:-1].hex(" ") for frame in peripheral.ble.writes if frame[5] == 27] == ["00 00 00 00 19"]
    assert peripheral.ble.connections == 1 and not peripheral.ble.is_connected


def _assert_co2_single_window(prefix: str, extra_args: list[str], values: tuple[int, int], enabled: int) -> None:
    peripheral = BluetoothPeripheral(f"{prefix}-test")
    result = RUNNER.invoke(app, ["co2", "schedule", ADDRESS, "08:45", "17:15", *extra_args], obj=peripheral.access)
    assert result.exit_code == 0, result.output or result.exception
    assert [(f[0], f[5], list(f[6:-1])) for f in peripheral.ble.writes[2:]] == [
        (0x5A, 5, [7, 255, 255]),
        (0x5A, 22, [8, 45, values[0]]),
        (0x5A, 22, [17, 15, values[1]]),
        (0x5F, 1, [8, 45, 17, 15, enabled]),
    ]
    assert [frame[5] for frame in peripheral.ble.writes[:2]] == [4, 9] and not peripheral.ble.is_connected


def test_co2_schedule_and_clock_sync_cli_commands() -> None:
    """Single-window, multi-window, disable, and clock-sync CO2 CLI commands encode expected frames."""
    for prefix in ("DYCO2", "DYPCO2", "DYAPRCO2"):
        _assert_co2_single_window(prefix, [], (0x64, 0x00), 1)
        _assert_co2_single_window(prefix, ["--disable"], (0x6F, 0x6F), 0)

    for extra, start_val, end_val, enabled in (([], 100, 0, 1), (["--disable"], 111, 111, 0)):
        peripheral = BluetoothPeripheral("DYPCO2-test")
        result = RUNNER.invoke(
            app, ["co2", "schedule", ADDRESS, "08:00", "09:00", "12:00", "13:00", *extra], obj=peripheral.access
        )
        assert result.exit_code == 0, result.output or result.exception
        assert [(f[5], list(f[6:-1])) for f in peripheral.ble.writes[2:]] == [
            (5, [7, 255, 255]),
            (22, [8, 0, start_val]),
            (22, [9, 0, end_val]),
            (1, [8, 0, 9, 0, enabled]),
            (22, [12, 0, start_val]),
            (22, [13, 0, end_val]),
            (1, [12, 0, 13, 0, enabled]),
        ]

    clock = BluetoothPeripheral("DYPCO2-test")
    assert RUNNER.invoke(app, ["co2", "sync-clock", ADDRESS], obj=clock.access).exit_code == 0
    assert [frame[5] for frame in clock.ble.writes] == [4, 9] and not clock.ble.is_connected


def test_co2_schedule_rejects_invalid_times_count_and_overlaps() -> None:
    """Invalid CO2 times, >5 windows, and overlaps fail before BLE I/O."""
    six_times = [f"{hour:02d}:00" for hour in range(12)]
    cases = (
        (["09:00", "09:00"], "Start Time must be before End Time on the same day"),
        (["09:00", "09:00", "--disable"], "Start Time must be before End Time on the same day"),
        (["21:00", "06:00"], "Start Time must be before End Time on the same day"),
        (["21:00", "06:00", "--disable"], "Start Time must be before End Time on the same day"),
        (six_times, "At most 5 CO2 windows are allowed"),
        ([*six_times, "--disable"], "At most 5 CO2 windows are allowed"),
        (["08:00", "10:00", "09:00", "11:00"], "overlap"),
    )
    for args, message in cases:
        peripheral = BluetoothPeripheral("DYPCO2-test")
        result = RUNNER.invoke(app, ["co2", "schedule", ADDRESS, *args], obj=peripheral.access)
        assert result.exit_code == 2 and message in unstyle(result.output)
        assert peripheral.ble.connections == 0 and peripheral.ble.writes == []


def test_co2_override_linked_manual_and_dosing_color_cli_commands() -> None:
    """CO2 override, linked-scene, manual, and DYTDOSE channel-color CLI commands encode frames and guard models."""
    apro_on = BluetoothPeripheral("DYAPRCO2-test")
    assert RUNNER.invoke(app, ["co2", "override", ADDRESS, "20", "--on"], obj=apro_on.access).exit_code == 0
    assert (0xA5, 0x14, [20, 0, 0x64]) in [(f[0], f[5], list(f[6:9])) for f in apro_on.ble.writes]

    apro_cancel = BluetoothPeripheral("DYAPRCO2-test")
    assert RUNNER.invoke(app, ["co2", "cancel-override", ADDRESS], obj=apro_cancel.access).exit_code == 0
    assert (0xA5, 0x14, [0xFF, 0xFF, 0xFF]) in [(f[0], f[5], list(f[6:9])) for f in apro_cancel.ble.writes]

    pro = BluetoothPeripheral("DYPCO2-test")
    assert RUNNER.invoke(app, ["co2", "override", ADDRESS, "20"], obj=pro.access).exit_code == 2
    assert pro.ble.writes == []

    pump = BluetoothPeripheral("DYTDOS-test")
    assert RUNNER.invoke(app, ["dosing", "channel-color", ADDRESS, "1", "3"], obj=pump.access).exit_code == 0
    assert (0xA5, 59) in [(f[0], f[5]) for f in pump.ble.writes]

    linked_cases = (
        (["09:00", "00:00"], (0xA5, 0x26, [9, 0, 23, 59, 0x7F, 0x64])),
        (["22:00", "06:00"], (0xA5, 0x26, [22, 0, 6, 0, 0x7F, 0x64])),
        (["09:00", "17:00", "--offset", "-60"], (0xA5, 0x26, [8, 0, 16, 0, 0x7F, 0x64])),
        (["09:00", "17:00", "--cancel"], (0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0xFF])),
    )
    for args, expected in linked_cases:
        peripheral = BluetoothPeripheral("DYNCO2-test")
        result = RUNNER.invoke(app, ["co2", "linked-scene", ADDRESS, *args], obj=peripheral.access)
        assert result.exit_code == 0, result.output or result.exception
        assert [(f[0], f[5], list(f[6:-1])) for f in peripheral.ble.writes if f[5] == 0x26] == [expected]

    for flag, value in (("--on", 0x64), ("--off", 0x00)):
        peripheral = BluetoothPeripheral("DYNSCO2-test")
        result = RUNNER.invoke(app, ["co2", "manual", ADDRESS, flag], obj=peripheral.access)
        assert result.exit_code == 0, result.output or result.exception
        assert [(f[0], f[5], list(f[6:-1])) for f in peripheral.ble.writes if f[5] == 0x27] == [(0x5A, 0x27, [value])]


def test_fan_cli_commands_and_validation() -> None:
    """Standalone fan CLI commands encode expected frames and validate ranges before connecting."""
    cases = (
        (["fan", "set-speed", ADDRESS, "45"], (0x5A, 7, [255, 45])),
        (["fan", "set-temps", ADDRESS, "24", "29"], (0xA5, 33, [24, 29, 0xFF])),
        (["fan", "set-alert", ADDRESS, "35"], (0x5A, 40, [35, 0])),
        (["fan", "set-eco", ADDRESS, "--enable"], (0x5A, 5, [0x22, 0xFF, 0xFF])),
        (["fan", "calibrate", ADDRESS, "25.4"], (0x5A, 47, [25, 4])),
        (["fan", "clear-schedule", ADDRESS], (0x5A, 5, [0x28, 0xFF, 0xFF])),
    )
    for args, expected in cases:
        peripheral = BluetoothPeripheral("DYFAN-test")
        result = RUNNER.invoke(app, args, obj=peripheral.access)
        assert result.exit_code == 0, result.output or result.exception
        assert expected in [(f[0], f[5], list(f[6:-1])) for f in peripheral.ble.writes]

    peripheral = BluetoothPeripheral("DYFAN-test")
    bad = RUNNER.invoke(app, ["fan", "set-temps", ADDRESS, "29", "24"], obj=peripheral.access)
    assert bad.exit_code == 2 and "below high" in unstyle(bad.output) and peripheral.ble.connections == 0
