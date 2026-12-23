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


def test_free_schedule_reports_count_range() -> None:
    """A numeric count outside the wire range gets the specific range error."""
    result = RUNNER.invoke(app, ["dosing", "schedule", ADDRESS, "1", "08:00-09:00:256", "--mode", "free"])
    assert result.exit_code != 0
    assert "Dose count must be between 0 and 255" in unstyle(result.output)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("DYNA2-test", ["turn-on", ADDRESS]),
        ("DYTDOS-test", ["dosing", "dose", ADDRESS, "1", "2"]),
        ("DYMIXR-test", ["stirrer", "on", ADDRESS, "1"]),
        ("DYHET-test", ["heater", "mode", ADDRESS, "manual"]),
        ("DYFAN-test", ["fan", "set-speed", ADDRESS, "40"]),
        ("DYPCO2-test", ["co2", "sync-clock", ADDRESS]),
    ],
)
def test_driver_value_error_becomes_cli_parameter_error(name: str, arguments: list[str]) -> None:
    """Each family reports a driver ValueError as an ordinary CLI argument error."""
    peripheral = BluetoothPeripheral(name)

    def fail(_frame: bytes) -> list[bytes]:
        raise ValueError("peripheral rejected command")

    peripheral.ble.expect(90, 4, respond=fail)
    peripheral.ble.expect(165, 4, respond=fail)
    result = RUNNER.invoke(app, arguments, obj=peripheral.access)
    assert result.exit_code == 2
    assert "peripheral rejected command" in unstyle(result.output)
    assert not peripheral.ble.is_connected


def test_list_devices_prints_model_and_address() -> None:
    """Discovery presents the advertised name, address and detected model."""
    peripheral = BluetoothPeripheral("DYMIXR-test")
    result = RUNNER.invoke(app, ["list-devices"], obj=peripheral.access)
    assert result.exit_code == 0, result.output
    assert all(text in result.output for text in ("DYMIXR-test", ADDRESS, "Mag Stirrer"))


@pytest.mark.parametrize(
    ("flags", "flag_byte"), [([], "01"), (["--first-setting"], "00"), (["--not-first-setting"], "01")]
)
def test_program_translates_one_based_channel_and_weekdays(flags: list[str], flag_byte: str) -> None:
    """CLI defaults to pump readback; both explicit flags bypass it on legacy hardware."""
    peripheral = BluetoothPeripheral("DYDOSE-test")
    if not flags:
        peripheral.ble.expect(165, 4, [5], respond=[dydose_daily_frame(second=27)])
    result = RUNNER.invoke(
        app,
        ["dosing", "program", ADDRESS, "2", "08:30:2.5", "--daily-ml", "10", "--weekdays", "monday", *flags],
        obj=peripheral.access,
    )
    assert result.exit_code == 0, result.output or result.exception
    assert [frame[5:-1].hex(" ") for frame in peripheral.ble.writes if frame[0] == 165] == [
        *([] if flags else ["04 05"]),
        "20 01 00 01",
        f"1b 01 40 01 {flag_byte} 00 64",
        "15 01 03 08 1e 00 19",
    ]
    assert peripheral.ble.connections == 1
    assert not peripheral.ble.is_connected


@pytest.mark.parametrize("daily", [True, False], ids=["daily-settings", "slots-only"])
def test_cli_program_without_counter_reply(daily: bool) -> None:
    """Daily settings query the counter but can use the default; slots skip the query."""
    peripheral = BluetoothPeripheral("DYDOSE-test")
    result = RUNNER.invoke(
        app,
        ["dosing", "program", ADDRESS, "1", "08:30:2.5", *(["--daily-ml", "10"] if daily else [])],
        obj=peripheral.access,
    )
    assert result.exit_code == 0, result.output or result.exception
    assert [frame[5] for frame in peripheral.ble.writes if frame[0] == 165] == ([4, 32, 27, 21] if daily else [32, 21])
    if daily:
        assert peripheral.ble.writes[-2][9] == 0


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["dosing", "program", ADDRESS, "1", "--weekdays", "monday"], "requires --daily-ml"),
        (["dosing", "program", ADDRESS, "1", "--first-setting"], "requires --daily-ml"),
        (["dosing", "schedule", ADDRESS, "1", "25:00:1"], "expected HH:MM:ML"),
        (["stirrer", "schedule", ADDRESS, "1", "08:00:0"], "between 1 and 999 minutes"),
        (["heater", "manual-set", ADDRESS, "27", "201"], "divisible by 10 watts"),
        (["co2", "schedule", ADDRESS, "25:00", "17:15"], "Invalid time"),
        (["co2", "schedule", ADDRESS, "08:45", "17:60", "--disable"], "Invalid time"),
        (["co2", "schedule", ADDRESS, "not-a-time", "17:15"], "expected HH:MM"),
    ],
)
def test_cli_rejects_invalid_input_before_using_bluetooth(args: list[str], message: str) -> None:
    """These local errors do not require a discovered device or any BLE I/O."""
    result = RUNNER.invoke(app, args)
    assert result.exit_code == 2
    assert message in unstyle(result.output)


def test_cli_rejects_wrong_family() -> None:
    """A dosing command cannot talk to a stirrer, despite their shared framing."""
    peripheral = BluetoothPeripheral("DYMIXR-test")
    result = RUNNER.invoke(app, ["dosing", "dose", ADDRESS, "1", "2.5"], obj=peripheral.access)
    assert result.exit_code == 2
    assert "not a dosing pump" in unstyle(result.output)
    assert peripheral.ble.writes == []


@pytest.mark.parametrize("prefix", ["DYCO2", "DYPCO2", "DYAPRCO2"])
@pytest.mark.parametrize(
    ("extra_args", "values", "enabled"),
    [([], (0x64, 0x00), 1), (["--disable"], (0x6F, 0x6F), 0)],
)
def test_co2_schedule_writes_daily_slots(
    prefix: str, extra_args: list[str], values: tuple[int, int], enabled: int
) -> None:
    """Both setting and disabling preserve the supplied slot times."""
    peripheral = BluetoothPeripheral(f"{prefix}-test")
    result = RUNNER.invoke(app, ["co2", "schedule", ADDRESS, "08:45", "17:15", *extra_args], obj=peripheral.access)
    assert result.exit_code == 0, result.output or result.exception
    assert [(frame[0], frame[5], list(frame[6:-1])) for frame in peripheral.ble.writes[2:]] == [
        (0x5A, 5, [7, 255, 255]),
        (0x5A, 22, [8, 45, values[0]]),
        (0x5A, 22, [17, 15, values[1]]),
        (0x5F, 1, [8, 45, 17, 15, enabled]),
    ]
    assert [frame[5] for frame in peripheral.ble.writes[:2]] == [4, 9]
    assert not peripheral.ble.is_connected


@pytest.mark.parametrize(
    ("extra", "start_value", "end_value", "enabled"),
    [([], 100, 0, 1), (["--disable"], 111, 111, 0)],
)
def test_co2_schedule_multiple_windows(extra: list[str], start_value: int, end_value: int, enabled: int) -> None:
    """A CLI replacement clears the table once and encodes both windows."""
    peripheral = BluetoothPeripheral("DYPCO2-test")
    result = RUNNER.invoke(
        app, ["co2", "schedule", ADDRESS, "08:00", "09:00", "12:00", "13:00", *extra], obj=peripheral.access
    )
    assert result.exit_code == 0, result.output or result.exception
    assert [(frame[5], list(frame[6:-1])) for frame in peripheral.ble.writes[2:]] == [
        (5, [7, 255, 255]),
        (22, [8, 0, start_value]),
        (22, [9, 0, end_value]),
        (1, [8, 0, 9, 0, enabled]),
        (22, [12, 0, start_value]),
        (22, [13, 0, end_value]),
        (1, [12, 0, 13, 0, enabled]),
    ]


def test_co2_schedule_rejects_unpaired_time() -> None:
    """Reject an incomplete window without needing a Bluetooth device."""
    result = RUNNER.invoke(app, ["co2", "schedule", ADDRESS, "08:00", "09:00", "12:00"])
    assert result.exit_code == 2
    assert "START and END" in unstyle(result.output)


def test_co2_sync_clock_does_not_change_schedule() -> None:
    """Clock synchronization writes no schedule frames."""
    peripheral = BluetoothPeripheral("DYPCO2-test")
    result = RUNNER.invoke(app, ["co2", "sync-clock", ADDRESS], obj=peripheral.access)
    assert result.exit_code == 0, result.output or result.exception
    assert [frame[5] for frame in peripheral.ble.writes] == [4, 9]
    assert not peripheral.ble.is_connected


@pytest.mark.parametrize("extra", [[], ["--disable"]])
@pytest.mark.parametrize(("start", "end"), [("09:00", "09:00"), ("21:00", "06:00")])
def test_co2_schedule_rejects_invalid_times(start: str, end: str, extra: list[str]) -> None:
    """Invalid times must not replace or clear an existing schedule."""
    peripheral = BluetoothPeripheral("DYPCO2-test")
    result = RUNNER.invoke(app, ["co2", "schedule", ADDRESS, start, end, *extra], obj=peripheral.access)
    assert result.exit_code == 2
    assert "Start Time must be before End Time on the same day" in unstyle(result.output)
    assert peripheral.ble.writes == []
    assert not peripheral.ble.is_connected


@pytest.mark.parametrize("extra", [[], ["--disable"]])
def test_co2_schedule_rejects_six_windows(extra: list[str]) -> None:
    """An oversized list is rejected before sending a reset."""
    peripheral = BluetoothPeripheral("DYPCO2-test")
    times = [f"{hour:02d}:00" for hour in range(12)]
    result = RUNNER.invoke(app, ["co2", "schedule", ADDRESS, *times, *extra], obj=peripheral.access)
    assert result.exit_code == 2
    assert "At most 5 CO2 windows are allowed" in unstyle(result.output)
    assert peripheral.ble.writes == []


@pytest.mark.parametrize("command", [["sync-clock"], ["schedule", "08:45", "17:15"]])
def test_co2_rejects_wrong_family(command: list[str]) -> None:
    """CO2 commands cannot operate on another device family."""
    peripheral = BluetoothPeripheral("DYMIXR-test")
    result = RUNNER.invoke(app, ["co2", command[0], ADDRESS, *command[1:]], obj=peripheral.access)
    assert result.exit_code == 2
    assert "not a CO2 controller" in unstyle(result.output)
    assert peripheral.ble.writes == []
    assert not peripheral.ble.is_connected


def test_cli_surfaces_failed_dose_without_repeating_it() -> None:
    """A command-level error leaves the ambiguous physical dose unrepeated."""
    peripheral = BluetoothPeripheral("DYDOSE-test")
    peripheral.ble.expect(165, 27, [0], fail=True)
    result = RUNNER.invoke(app, ["dosing", "dose", ADDRESS, "1", "2.5"], obj=peripheral.access)
    assert result.exit_code == 1
    assert isinstance(result.exception, BleakError)
    assert [frame[6:-1].hex(" ") for frame in peripheral.ble.writes if frame[5] == 27] == ["00 00 02 00 19"]
    assert peripheral.ble.connections == 1
    assert not peripheral.ble.is_connected


def test_co2_schedule_rejects_overlapping_windows_before_connecting() -> None:
    """Overlapping CO2 windows fail locally without opening BLE."""
    peripheral = BluetoothPeripheral("DYPCO2-test")
    result = RUNNER.invoke(
        app,
        ["co2", "schedule", ADDRESS, "08:00", "10:00", "09:00", "11:00"],
        obj=peripheral.access,
    )
    assert result.exit_code == 2
    assert "overlap" in unstyle(result.output)
    assert peripheral.ble.connections == 0
    assert peripheral.ble.writes == []


def test_fan_cli_commands_and_validation() -> None:
    """Standalone fan CLI commands encode expected frames and validate ranges before connecting."""
    cases = [
        (["fan", "set-speed", ADDRESS, "45"], (0x5A, 7)),
        (["fan", "set-temps", ADDRESS, "24", "29"], (0xA5, 33)),
        (["fan", "set-alert", ADDRESS, "35"], (0x5A, 40)),
        (["fan", "set-eco", ADDRESS, "--enable"], (0x5A, 5)),
    ]
    for args, expected in cases:
        peripheral = BluetoothPeripheral("DYFAN-test")
        assert RUNNER.invoke(app, args, obj=peripheral.access).exit_code == 0
        assert expected in [(f[0], f[5]) for f in peripheral.ble.writes]

    peripheral = BluetoothPeripheral("DYFAN-test")
    bad = RUNNER.invoke(app, ["fan", "set-temps", ADDRESS, "29", "24"], obj=peripheral.access)
    assert bad.exit_code == 2
    assert "below high" in unstyle(bad.output)
    assert peripheral.ble.connections == 0


def test_co2_override_and_dosing_color_cli_commands() -> None:
    """CO2 override and DYTDOSE channel-color CLI commands enforce model guards and encode frames."""
    apro_on = BluetoothPeripheral("DYAPRCO2-test")
    assert RUNNER.invoke(app, ["co2", "override", ADDRESS, "20", "--on"], obj=apro_on.access).exit_code == 0
    assert (0xA5, 0x14, [20, 0, 0x64]) in [(f[0], f[5], list(f[6:9])) for f in apro_on.ble.writes]

    apro_cancel = BluetoothPeripheral("DYAPRCO2-test")
    assert RUNNER.invoke(app, ["co2", "cancel-override", ADDRESS], obj=apro_cancel.access).exit_code == 0
    assert (0xA5, 0x14, [0xFF, 0xFF, 0xFF]) in [(f[0], f[5], list(f[6:9])) for f in apro_cancel.ble.writes]

    pro = BluetoothPeripheral("DYPCO2-test")
    bad_co2 = RUNNER.invoke(app, ["co2", "override", ADDRESS, "20"], obj=pro.access)
    assert bad_co2.exit_code == 2
    assert pro.ble.writes == []

    pump = BluetoothPeripheral("DYTDOS-test")
    assert RUNNER.invoke(app, ["dosing", "channel-color", ADDRESS, "1", "3"], obj=pump.access).exit_code == 0
    assert (0xA5, 59) in [(f[0], f[5]) for f in pump.ble.writes]


def test_cli_strips_control_sequences_from_wrong_family_error() -> None:
    """ANSI escape sequences in advertised names are sanitized in BadParameter errors."""
    peripheral = BluetoothPeripheral("DYMIXR\x1b[31m-evil")
    result = RUNNER.invoke(app, ["dosing", "dose", ADDRESS, "1", "2.5"], obj=peripheral.access)
    assert result.exit_code == 2
    assert "DYMIXR?[31m-evil" in unstyle(result.output)  # the escape byte itself was replaced
    assert "not a dosing pump" in unstyle(result.output)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["09:00", "00:00"], (0xA5, 0x26, [9, 0, 23, 59, 0x7F, 0x64])),
        (["22:00", "06:00"], (0xA5, 0x26, [22, 0, 6, 0, 0x7F, 0x64])),
        (["09:00", "17:00", "--offset", "-60"], (0xA5, 0x26, [8, 0, 16, 0, 0x7F, 0x64])),
        (["09:00", "17:00", "--cancel"], (0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0xFF])),
    ],
)
def test_co2_linked_scene_cli_encodings(args: list[str], expected: tuple[int, int, list[int]]) -> None:
    """Linked-scene CLI accepts midnight end, overnight windows, negative offsets, and cancel."""
    peripheral = BluetoothPeripheral("DYNCO2-test")
    result = RUNNER.invoke(app, ["co2", "linked-scene", ADDRESS, *args], obj=peripheral.access)
    assert result.exit_code == 0, result.output or result.exception
    assert [(f[0], f[5], list(f[6:-1])) for f in peripheral.ble.writes if f[5] == 0x26] == [expected]


@pytest.mark.parametrize("offset", ["721", "-721"])
def test_co2_linked_scene_rejects_out_of_range_offset(offset: str) -> None:
    """Out-of-range offsets fail argument validation before opening Bluetooth."""
    peripheral = BluetoothPeripheral("DYNCO2-test")
    result = RUNNER.invoke(
        app,
        ["co2", "linked-scene", ADDRESS, "09:00", "17:00", "--offset", offset],
        obj=peripheral.access,
    )
    assert result.exit_code == 2
    assert peripheral.ble.connections == 0
    assert peripheral.ble.writes == []


@pytest.mark.parametrize(("flag", "value"), [("--on", 0x64), ("--off", 0x00)])
def test_co2_manual_cli_command(flag: str, value: int) -> None:
    """The co2 manual CLI toggles New/Smart CO2 controllers on and off."""
    peripheral = BluetoothPeripheral("DYNSCO2-test")
    result = RUNNER.invoke(app, ["co2", "manual", ADDRESS, flag], obj=peripheral.access)
    assert result.exit_code == 0, result.output or result.exception
    assert [(f[0], f[5], list(f[6:-1])) for f in peripheral.ble.writes if f[5] == 0x27] == [(0x5A, 0x27, [value])]


def test_fan_calibrate_and_clear_schedule_cli_commands() -> None:
    """Fan calibrate and clear-schedule CLI commands emit the expected frames."""
    calibrate = BluetoothPeripheral("DYFAN-test")
    res_cal = RUNNER.invoke(app, ["fan", "calibrate", ADDRESS, "25.4"], obj=calibrate.access)
    assert res_cal.exit_code == 0, res_cal.output or res_cal.exception
    assert [(f[0], f[5], list(f[6:-1])) for f in calibrate.ble.writes if f[5] == 47] == [(0x5A, 47, [25, 4])]

    clear = BluetoothPeripheral("DYFAN-test")
    res_clear = RUNNER.invoke(app, ["fan", "clear-schedule", ADDRESS], obj=clear.access)
    assert res_clear.exit_code == 0, res_clear.output or res_clear.exception
    assert [(f[0], f[5], list(f[6:-1])) for f in clear.ble.writes if f[5] == 5] == [(0x5A, 5, [0x28, 0xFF, 0xFF])]
