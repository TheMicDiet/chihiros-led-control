"""Device contracts not covered by the generic BLE session journeys."""

from __future__ import annotations

from datetime import datetime

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices import ChihirosDevice, ChihirosDosingPump
from chihiros_led_control.protocol.notifications import (
    DosingDailyNotification,
    FanStatusNotification,
    RuntimeNotification,
)
from chihiros_led_control.registry import detect_model
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport

pytestmark = pytest.mark.component


def _light(name: str) -> tuple[ChihirosDevice, ScriptedTransport]:
    ble = ScriptedTransport(name=name, realtime=False)
    return ChihirosDevice(ScriptedBLEDevice(name, ble.address), detect_model(name), transport=ble), ble


async def test_scene_levels_follow_model_channel_layout() -> None:
    """Scalar and multichannel schedules retain the layout of the advertised light."""
    cases: tuple[tuple[str, int | tuple[int, ...], str], ...] = (
        ("DYWPRO60-test", (10, 20, 30, 40), "0a 14 1e 28"),
        ("DYWPRO60-test", 40, "ff ff ff 28"),
        ("DYNW60-test", 40, "28 ff ff ff"),
    )
    for name, brightness, levels in cases:
        light, ble = _light(name)
        await light.add_setting(datetime(2026, 6, 14, 8), datetime(2026, 6, 14, 18, 30), brightness)
        await light.disconnect()
        assert ble.writes[-1][5:-1].hex(" ") == f"19 08 00 12 1e 00 7f {levels} ff ff ff ff"


async def test_sea_led_curve_uses_wall_clock_and_validates_before_writes() -> None:
    """Points use hours and minutes on SeaLed, and invalid requests cannot reset a curve."""
    light, ble = _light("DYNLED-test")
    for points, message in (([], "at least one point"), ([(4, 60, 50)], "Channel"), ([(0, 2881, 50)], "Minutes")):
        with pytest.raises(ValueError, match=message):
            await light.set_auto_curve(points)
    assert not ble.writes

    await light.set_auto_curve([(0, 480, 100), (1, 480, 60), (2, 720, 0)])
    await light.disconnect()
    assert [frame[5:-1].hex(" ") for frame in ble.writes[2:]] == [
        "05 05 ff ff",
        "05 03 ff ff",
        "06 00 08 00 64",
        "06 01 08 00 3c",
        "06 02 0c 00 00",
    ]


async def test_lite_enable_auto_mode_clears_partial_curve_and_clears_levels() -> None:
    """Lite replay failure triggers a cleanup reset, and non-Lite auto mode clears cached levels."""
    lite, ble = _light("DYNA2-test")
    await lite.set_auto_curve([(0, 480, 0), (0, 540, 100), (0, 1080, 0)])
    await lite.set_manual_mode()
    ble.writes.clear()
    ble.expect(90, 6, [0, 18, 0, 0], fail=True)
    with pytest.raises(BleakError):
        await lite.enable_auto_mode()
    # Trailing reset_auto (0x5A/0x05 [5, 255, 255]) clears the partial curve.
    assert ble.writes[-1][5:-1] == bytes((5, 5, 255, 255))
    await lite.disconnect()

    standard, _sble = _light("DYNWRGB-test")
    await standard.set_brightness({"red": 100, "green": 50, "blue": 0})
    assert standard.channel_levels == {"red": 100, "green": 50, "blue": 0}
    await standard.enable_auto_mode()
    assert standard.channel_levels == {}
    await standard.disconnect()


async def test_fan_thresholds_commit_only_after_success() -> None:
    """A failed replacement leaves the last applied hysteresis on the device API."""
    light, ble = _light("DYVVD3-test")
    assert (light.fan_start_temp, light.fan_stop_temp) == (None, None)
    await light.set_fan_start_stop_temp(40, 35)
    assert ble.writes[-1][5:-1].hex(" ") == "2d 28 23"
    ble.expect(ble.writes[-1][0], 45, fail=True)
    with pytest.raises(BleakError, match="scripted write failure"):
        await light.set_fan_start_stop_temp(41, 36)
    assert (light.fan_start_temp, light.fan_stop_temp) == (40, 35)


async def test_fan_presence_is_independent_of_rpm_and_short_frames() -> None:
    """Extended status reports presence independently of speed; short frames remain unknown."""
    light, ble = _light("DYVVD3-test")
    frame = bytearray.fromhex("5b 1b 10 00 01 0b 00 00 19 00 01 00 00 00 00 00 00 22")
    ble.expect(90, 4, [1], respond=lambda _: [bytes(frame)])
    await light.query_status()
    assert light.fan_present is True
    frame[7] = 100
    frame[10] = 0
    await light.query_status()
    assert light.fan_present is False
    del frame[10:]
    await light.query_status()
    assert light.fan_present is None
    await light.disconnect()


async def test_notifications_gate_by_capability_isolate_subscribers_and_publish_pump_daily() -> None:
    """Fan telemetry gates by model, broken subscribers stay isolated, and pumps publish daily reports."""
    fan_frame = bytes.fromhex("5b 1b 10 00 01 0b 02 58 19 00 01 00 00 00 00 00 48 22")
    for name, expected in (("DYVVD3-test", FanStatusNotification(27, 600, 25, fan_frame, True)), ("DYNA2-test", None)):
        light, ble = _light(name)
        seen: list[object] = []
        ble.expect(90, 4, [1], respond=lambda _frame, s=seen: [] if s else [fan_frame])
        light.add_notification_callback(seen.append)
        await light.query_status()
        await light.disconnect()
        assert light.last_fan_status_notification == expected
        assert seen == ([expected] if expected else [])

    light, ble = _light("DYNA2-test")
    runtime_frame = bytes.fromhex("5b 1b 0a 00 01 0a 01 ff")
    seen_runtime: list[object] = []
    light.add_notification_callback(lambda _n: (_ for _ in ()).throw(RuntimeError("subscriber failed")))
    light.add_notification_callback(seen_runtime.append)
    ble.expect(90, 4, [1], respond=lambda _frame: [] if seen_runtime else [runtime_frame])
    await light.query_status()
    await light.disconnect()
    assert seen_runtime == [RuntimeNotification(27, 511, runtime_frame)]

    pump_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    pump = ChihirosDosingPump(
        ScriptedBLEDevice(pump_ble.name, pump_ble.address), detect_model(pump_ble.name), transport=pump_ble
    )
    daily_frame = bytes.fromhex("5b 10 0e 00 01 22 00 64 01 90")
    pump_ble.expect(165, 4, [5], respond=lambda _frame: [daily_frame])
    seen_daily: list[object] = []
    pump.add_notification_callback(seen_daily.append)
    await pump.query_status()
    await pump.disconnect()
    expected_daily = DosingDailyNotification((10000, 40000), daily_frame)
    assert pump.last_dosing_daily_notification == expected_daily
    assert seen_daily and all(notification == expected_daily for notification in seen_daily)


async def test_legacy_transport_rejects_authoritative_edit_before_writing() -> None:
    """Public custom transports with an old send signature still handle ordinary commands."""

    class LegacyTransport(ScriptedTransport):
        """Simulated transport using the original extension signature."""

        async def send(self, frames, *, attempts: int, notification_wait: float) -> None:
            """Forward a batch without supporting the authoritative write boundary."""
            await super().send(frames, attempts=attempts, notification_wait=notification_wait)

    ble = LegacyTransport(realtime=False)
    light = ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
    await light.query_status()
    with pytest.raises(TypeError, match=r"Custom transports must implement send\(\.\.\., boundary="):
        await light.set_auto_curve([(0, 480, 0)])
    await light.disconnect()
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]

    pump_ble = LegacyTransport(name="DYDOSE-test", realtime=False)
    pump = ChihirosDosingPump(ScriptedBLEDevice(pump_ble.name, pump_ble.address), transport=pump_ble)
    with pytest.raises(ValueError, match="Transport cannot guard automatic programming; specify first_setting"):
        await pump.program_channel(0, active=True, dose_per_day_ml=1.0)
    assert [frame[5] for frame in pump_ble.writes] == [4, 9, 4]  # Setup and counter query only.
    assert await pump.program_channel(0, active=True, dose_per_day_ml=1.0, is_first_setting=False) is False
    assert [frame[5] for frame in pump_ble.writes] == [4, 9, 4, 27]
    await pump.disconnect()
