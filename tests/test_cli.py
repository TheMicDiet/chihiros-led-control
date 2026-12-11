"""Command-line arguments and output through real device drivers."""

from __future__ import annotations

from datetime import datetime

import pytest
from bleak.backends.device import BLEDevice
from bleak_retry_connector import BleakError
from click import unstyle
from dosing_frames import dydose_daily_frame
from typer.testing import CliRunner

from chihiros_led_control.cli import BluetoothAccess, CliDevice, app
from chihiros_led_control.devices import ChihirosDevice, ChihirosDosingPump, ChihirosHeater, ChihirosMagStirrer
from chihiros_led_control.exceptions import DeviceNotFound
from chihiros_led_control.models import DeviceKind
from chihiros_led_control.registry import detect_model
from chihiros_led_control.testing import ScriptedTransport

pytestmark = pytest.mark.component
RUNNER = CliRunner()
ADDRESS = "AA:BB:CC:DD:EE:FF"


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
            DeviceKind.MAG_STIRRER: ChihirosMagStirrer,
            DeviceKind.HEATER: ChihirosHeater,
        }[model.device_kind]
        return driver(self.device, model, transport=self.ble, clock=lambda: datetime(2026, 11, 23, 7, 59))

    async def discover(self, _timeout: int) -> list[BLEDevice]:
        """Return the peripheral currently advertising."""
        return [self.device]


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
        f"1b 01 20 01 {flag_byte} 00 64",
        "15 01 03 08 1e 00 19",
    ]
    assert peripheral.ble.connections == 1
    assert not peripheral.ble.is_connected


@pytest.mark.parametrize(("weekday", "mask"), [("monday", 0x40), ("sunday", 0x01)])
def test_legacy_cli_uses_app_clock_and_mask_together(weekday: str, mask: int) -> None:
    """The app-compatible option applies to both frames in a single connection."""
    peripheral = BluetoothPeripheral("DYDOSE-test")
    result = RUNNER.invoke(
        app,
        ["dosing", "--app-compatible-weekdays", "program", ADDRESS, "1", "--daily-ml", "10", "--weekdays", weekday],
        obj=peripheral.access,
    )
    assert result.exit_code == 0, result.output or result.exception
    assert peripheral.ble.connections == 1
    assert [frame[8] for frame in peripheral.ble.writes if frame[5] == 9] == [1]  # Monday.
    assert [frame[7] for frame in peripheral.ble.writes if frame[5] == 27] == [mask]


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
