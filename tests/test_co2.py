"""Tests for CO2 controller support: model detection, protocol and client API."""

from __future__ import annotations

import asyncio
import datetime

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control import ChihirosCo2Controller as ExportedCo2Controller
from chihiros_led_control.devices import ChihirosCo2Controller
from chihiros_led_control.factory import create_device
from chihiros_led_control.models import DeviceKind
from chihiros_led_control.protocol.co2 import (
    CO2_MAX_WINDOWS,
    CO2_SLOT_ON,
    create_reset_schedule_command,
    create_schedule_slot_command,
    create_schedule_window_command,
    validate_schedule_windows,
)
from chihiros_led_control.registry import APRO_CO2_CONTROLLER, CO2_CONTROLLER, NEW_CO2_CONTROLLER
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport

TEST_ADDRESS = "AA:BB:CC:DD:EE:FF"


def _reference_frame(seq: int, cmd: int, data: list[int]) -> bytes:
    """Frame as built by the chihiros-esphome reference implementation."""
    frame = [0x01, 5 + len(data), 0x00, seq, cmd, *data]
    crc = 0
    for byte in frame:
        crc ^= byte
    return bytes([0x5A, *frame, crc])


def _make_controller(transport: ScriptedTransport) -> ChihirosCo2Controller:
    ble_device = ScriptedBLEDevice(transport.name, transport.address)
    return ChihirosCo2Controller(ble_device, CO2_CONTROLLER, transport=transport)  # type: ignore[arg-type]


def _payloads(transport: ScriptedTransport) -> list[tuple[int, list[int]]]:
    return [(frame[5], list(frame[6:-1])) for frame in transport.writes if frame[5] not in (4, 9)]


@pytest.mark.unit
def test_co2_detection_export_and_capabilities() -> None:
    """CO2 prefixes construct ChihirosCo2Controller and explicit models retain capabilities."""
    assert ExportedCo2Controller is ChihirosCo2Controller
    for prefix in ("DYCO2", "DYPCO2", "DYAPRCO2"):
        device = create_device(ScriptedBLEDevice(f"{prefix}E4C6EFB0E11B", TEST_ADDRESS))  # type: ignore[arg-type]
        assert isinstance(device, ChihirosCo2Controller) and device.device_kind is DeviceKind.CO2_CONTROLLER

    for model, override, linked in (
        (APRO_CO2_CONTROLLER, True, False),
        (NEW_CO2_CONTROLLER, False, True),
        (CO2_CONTROLLER, False, False),
    ):
        device = ChihirosCo2Controller(ScriptedBLEDevice("", TEST_ADDRESS), model)
        assert (device.supports_temporary_override, device.supports_linked_co2) == (override, linked)


@pytest.mark.unit
def test_co2_frame_codecs_and_window_validation() -> None:
    """CO2 reset/slot/window frames match reference bytes and window validation rejects limits/overlaps."""
    assert bytes(create_reset_schedule_command((0, 3))) == _reference_frame(3, 0x05, [0x07, 0xFF, 0xFF])
    assert bytes(create_schedule_slot_command((0, 4), datetime.time(9, 30), CO2_SLOT_ON)) == _reference_frame(
        4, 0x16, [9, 30, 0x64]
    )
    assert create_schedule_window_command((0, 4), datetime.time(8), datetime.time(10), enabled=True) == bytes.fromhex(
        "5f 01 0a 00 04 01 08 00 0a 00 01 0d"
    )
    assert create_schedule_window_command((0, 4), datetime.time(8), datetime.time(10), enabled=False) == bytes.fromhex(
        "5f 01 0a 00 04 01 08 00 0a 00 00 0c"
    )
    with pytest.raises(ValueError):
        create_schedule_slot_command((0, 1), datetime.time(8, 0), 0x01)

    windows = [
        (datetime.time(m // 60, m % 60), datetime.time((m + 1) // 60, (m + 1) % 60))
        for m in range(0, 2 * CO2_MAX_WINDOWS, 2)
    ]
    validate_schedule_windows(windows)
    minute = 2 * CO2_MAX_WINDOWS
    extra = (datetime.time(minute // 60, minute % 60), datetime.time((minute + 1) // 60, (minute + 1) % 60))
    with pytest.raises(ValueError, match=str(CO2_MAX_WINDOWS)):
        validate_schedule_windows([*windows, extra])
    with pytest.raises(ValueError, match="overlap"):
        validate_schedule_windows(
            [(datetime.time(10), datetime.time(11)), (datetime.time(9), datetime.time(10, 0, 59))]
        )
    with pytest.raises(ValueError, match="overlap"):
        validate_schedule_windows([(datetime.time(8), datetime.time(12)), (datetime.time(9), datetime.time(10))])


@pytest.mark.component
async def test_co2_replace_schedule_orders_disabled_then_enabled_and_snapshots() -> None:
    """Keep the original batch when a caller changes its input during a write."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    windows = [(datetime.time(12), datetime.time(13)), (datetime.time(8), datetime.time(9))]
    disabled = [(datetime.time(6), datetime.time(7))]
    pause = transport.pause("write", mode=9)
    task = asyncio.create_task(controller.replace_schedule(windows, disabled=disabled))
    try:
        await pause.wait()
        windows.clear()
        disabled.clear()
        pause.release.set()
        await task
        assert _payloads(transport) == [
            (5, [7, 255, 255]),
            (22, [6, 0, 111]),
            (22, [7, 0, 111]),
            (1, [6, 0, 7, 0, 0]),
            (22, [12, 0, 100]),
            (22, [13, 0, 0]),
            (1, [12, 0, 13, 0, 1]),
            (22, [8, 0, 100]),
            (22, [9, 0, 0]),
            (1, [8, 0, 9, 0, 1]),
        ]
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_set_clear_and_empty_schedule_writes() -> None:
    """Setting, clearing, and empty replacement emit the expected reset, slot, and window sequences."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    try:
        await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert [frame[5] for frame in transport.writes[:2]] == [4, 9]
        assert _payloads(transport) == [
            (5, [7, 255, 255]),
            (22, [8, 45, 0x64]),
            (22, [17, 15, 0x00]),
            (1, [8, 45, 17, 15, 1]),
        ]
        transport.writes.clear()
        await controller.clear_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(transport) == [
            (5, [7, 255, 255]),
            (22, [8, 45, 0x6F]),
            (22, [17, 15, 0x6F]),
            (1, [8, 45, 17, 15, 0]),
        ]
        transport.writes.clear()
        await controller.replace_schedule(())
        assert _payloads(transport) == [(5, [7, 255, 255])]
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_multi_failure_clears_every_intended_window() -> None:
    """Cleanup clears every attempted window after an incomplete replacement."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5F, 1, [8, 0, 9, 0, 1], fail=True)
    controller = _make_controller(transport)
    try:
        with pytest.raises(BleakError):
            await controller.replace_schedule(
                [(datetime.time(8), datetime.time(9)), (datetime.time(12), datetime.time(13))],
                disabled=[(datetime.time(6), datetime.time(7))],
            )
        assert _payloads(transport)[-10:] == [
            (5, [7, 255, 255]),
            (22, [6, 0, 111]),
            (22, [7, 0, 111]),
            (1, [6, 0, 7, 0, 0]),
            (22, [8, 0, 111]),
            (22, [9, 0, 111]),
            (1, [8, 0, 9, 0, 0]),
            (22, [12, 0, 111]),
            (22, [13, 0, 111]),
            (1, [12, 0, 13, 0, 0]),
        ]
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_invalid_inputs_rejected_before_ble_io() -> None:
    """Invalid classic windows, disabled windows, overrides, and linked scenes never open BLE."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    for start, end in ((datetime.time(9), datetime.time(9, 0, 59)), (datetime.time(21), datetime.time(6))):
        with pytest.raises(ValueError, match="Start Time must be before End Time"):
            await controller.set_schedule(start, end)
    with pytest.raises(ValueError, match="overlap"):
        await controller.replace_schedule(
            [(datetime.time(8), datetime.time(10)), (datetime.time(10), datetime.time(11))]
        )
    with pytest.raises(ValueError, match="before End"):
        await controller.replace_schedule((), disabled=[(datetime.time(21, 0), datetime.time(6, 0))])
    assert transport.connections == 0 and transport.writes == []

    apro_ble = ScriptedTransport(name="DYAPRCO2-test", realtime=False)
    apro = ChihirosCo2Controller(ScriptedBLEDevice(apro_ble.name, apro_ble.address), transport=apro_ble)
    for minutes, seconds in ((0, 0), (181, 0), (1, 60)):
        with pytest.raises(ValueError):
            await apro.set_temporary_override(minutes, on=True, duration_seconds=seconds)
    linked_ble = ScriptedTransport(name="DYNCO2-test", realtime=False)
    linked = ChihirosCo2Controller(ScriptedBLEDevice(linked_ble.name, linked_ble.address), transport=linked_ble)
    for start, end, weekdays in (
        (datetime.time(8), datetime.time(9), 0),
        (datetime.time(8), datetime.time(8), 127),
        (datetime.time(23, 59), datetime.time(0), 127),
    ):
        with pytest.raises(ValueError):
            await linked.set_linked_scene(start, end, weekdays)
    assert apro_ble.connections == linked_ble.connections == 0


@pytest.mark.component
async def test_co2_retries_entire_batch_after_write_failure() -> None:
    """Failure in either the OFF point or the final window frame retries the entire schedule."""
    for header, mode, payload in ((0x5A, 22, [17, 15, 0]), (0x5F, 1, [8, 45, 17, 15, 1])):
        transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
        controller = _make_controller(transport)
        failures = 0

        def fail_once(_frame: bytes) -> tuple[bytes, ...]:
            nonlocal failures
            failures += 1
            if failures == 1:
                raise BleakError("schedule write failed")
            return ()

        transport.expect(header, mode, payload, respond=fail_once)
        interruptions: list[bool] = []
        controller.add_schedule_interruption_callback(interruptions.append)
        try:
            await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
            schedule = [(5, [7, 255, 255]), (22, [8, 45, 100]), (22, [17, 15, 0]), (1, [8, 45, 17, 15, 1])]
            partial = schedule if mode == 1 else schedule[:-1]
            assert _payloads(transport) == partial + schedule
            assert [f[5] for f in transport.writes] == [4, 9, *(c for c, _ in partial), 4, 9, *(c for c, _ in schedule)]
            assert interruptions == []
        finally:
            await controller.disconnect()


@pytest.mark.component
async def test_co2_exhausted_failure_cleanup_uncertainty_and_callback_isolation() -> None:
    """Exhausted failure clears partial schedule, unresolved reset reports uncertainty, and callbacks isolate."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5F, 1, [8, 45, 17, 15, 1], fail=True)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(lambda _c: (_ for _ in ()).throw(RuntimeError("subscriber failed")))
    remove = controller.add_schedule_interruption_callback(interruptions.append)
    try:
        with pytest.raises(BleakError):
            await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(transport)[-4:] == [
            (5, [7, 255, 255]),
            (22, [8, 45, 111]),
            (22, [17, 15, 111]),
            (1, [8, 45, 17, 15, 0]),
        ]
        assert interruptions == [True]
        remove()
    finally:
        await controller.disconnect()

    unresolved_ble = ScriptedTransport(name="DYPCO2-test", realtime=False)
    unresolved_ble.expect(0x5A, 5, fail=True)
    unresolved = _make_controller(unresolved_ble)
    unresolved_events: list[bool] = []
    unresolved.add_schedule_interruption_callback(unresolved_events.append)
    try:
        with pytest.raises(BleakError):
            await unresolved.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert unresolved_events == [False] and len(_payloads(unresolved_ble)) == 6
    finally:
        await unresolved.disconnect()


@pytest.mark.component
async def test_co2_failure_or_cancellation_before_reset_preserves_previous_schedule() -> None:
    """Failed or cancelled clock writes must not trigger destructive cleanup."""
    ble_fail = ScriptedTransport(name="DYPCO2-test", realtime=False)
    ble_fail.expect(0x5A, 9, fail=True)
    ctrl_fail = _make_controller(ble_fail)
    events: list[bool] = []
    ctrl_fail.add_schedule_interruption_callback(events.append)
    try:
        with pytest.raises(BleakError):
            await ctrl_fail.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(ble_fail) == [] and events == []
    finally:
        await ctrl_fail.disconnect()

    ble_cancel = ScriptedTransport(name="DYPCO2-test", realtime=False)
    ctrl_cancel = _make_controller(ble_cancel)
    ctrl_cancel.add_schedule_interruption_callback(events.append)
    pause = ble_cancel.pause("write", mode=9)
    task = asyncio.create_task(ctrl_cancel.set_schedule(datetime.time(8, 45), datetime.time(17, 15)))
    try:
        await pause.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _payloads(ble_cancel) == [] and events == []
    finally:
        await ctrl_cancel.disconnect()


@pytest.mark.component
async def test_co2_cancelled_replacement_shields_cleanup() -> None:
    """Repeated cancellation cannot interrupt cleanup or release the device lock early."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
    on_pause = transport.pause("write", mode=22)
    task = asyncio.create_task(controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15)))
    try:
        await on_pause.wait()
        reset_pause = transport.pause("write", mode=5)
        task.cancel()
        await reset_pause.wait()
        task.cancel()
        reset_pause.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _payloads(transport)[-4:] == [
            (5, [7, 255, 255]),
            (22, [8, 45, 111]),
            (22, [17, 15, 111]),
            (1, [8, 45, 17, 15, 0]),
        ]
        assert interruptions == [True]
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_clock_sync_reused_connection_and_lazy_retry_timestamps() -> None:
    """Clock sync and schedules always build fresh RTC frames on reused connections and retries."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    now = datetime.datetime(2026, 1, 5, 12, 0, 1)
    controller = ChihirosCo2Controller(
        ScriptedBLEDevice(transport.name, transport.address), CO2_CONTROLLER, transport=transport, clock=lambda: now
    )
    try:
        await controller.sync_clock()
        now += datetime.timedelta(seconds=30)
        await controller.sync_clock()
        now += datetime.timedelta(seconds=29)
        await controller.set_schedule(datetime.time(8), datetime.time(9))
        assert [frame[6:-1] for frame in transport.writes if frame[5] == 9] == [
            bytes([26, 1, 1, 12, 0, 1]),
            bytes([26, 1, 1, 12, 0, 31]),
            bytes([26, 1, 1, 12, 1, 0]),
        ]
        assert transport.connections == 1
    finally:
        await controller.disconnect()

    for schedule in (False, True):
        ble = ScriptedTransport(name="DYPCO2-test", realtime=False)
        retry_now = datetime.datetime(2026, 1, 5, 12, 0, 0)
        ctrl = ChihirosCo2Controller(
            ScriptedBLEDevice(ble.name, ble.address), CO2_CONTROLLER, transport=ble, clock=lambda: retry_now
        )
        pause = ble.pause("connect")
        failures = 0

        def fail_once(_frame: bytes) -> tuple[bytes, ...]:
            nonlocal failures, retry_now
            failures += 1
            if failures == 1:
                retry_now += datetime.timedelta(seconds=20)
                raise BleakError("write failed")
            return ()

        ble.expect(0x5A, 5 if schedule else 9, respond=fail_once)
        op = ctrl.set_schedule(datetime.time(8), datetime.time(9)) if schedule else ctrl.sync_clock()
        task = asyncio.create_task(op)
        try:
            await pause.wait()
            retry_now += datetime.timedelta(seconds=10)
            pause.release.set()
            await task
            assert [f[6:-1] for f in ble.writes if f[5] == 9] == [
                bytes([26, 1, 1, 12, 0, 10]),
                bytes([26, 1, 1, 12, 0, 30]),
            ]
            assert ble.connections == 2
        finally:
            await ctrl.disconnect()


@pytest.mark.component
async def test_co2_temporary_override_apro_only() -> None:
    """Temporary overrides succeed on DYAPRCO2 and are rejected locally on other CO2 models."""
    apro_ble = ScriptedTransport(name="DYAPRCO2-test", realtime=False)
    apro = ChihirosCo2Controller(ScriptedBLEDevice(apro_ble.name, apro_ble.address), transport=apro_ble)
    try:
        assert apro.supports_temporary_override is True
        await apro.set_temporary_override(30, on=True, duration_seconds=15)
        await apro.cancel_temporary_override()
        assert [(f[0], f[5], list(f[6:9])) for f in apro_ble.writes if f[0] == 0xA5] == [
            (0xA5, 0x14, [30, 15, 0x64]),
            (0xA5, 0x14, [0xFF, 0xFF, 0xFF]),
        ]
    finally:
        await apro.disconnect()

    for prefix in ("DYPCO2", "DYCO2"):
        ble = ScriptedTransport(name=f"{prefix}-test", realtime=False)
        ctrl = ChihirosCo2Controller(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
        assert ctrl.supports_temporary_override is False
        with pytest.raises(ValueError, match="DYAPRCO2"):
            await ctrl.set_temporary_override(10, on=True)
        with pytest.raises(ValueError, match="DYAPRCO2"):
            await ctrl.cancel_temporary_override()
        assert ble.connections == 0 and ble.writes == []


@pytest.mark.component
async def test_linked_scene_with_plain_transport_sends_clock_before_scene() -> None:
    """The basic transport contract supports both warm scene updates and cancellation."""

    class PlainTransport(ScriptedTransport):
        async def send(self, frames, *, attempts: int, notification_wait: float) -> None:
            await super().send(frames, attempts=attempts, notification_wait=notification_wait)

    ble = PlainTransport(name="DYNCO2-test", realtime=False)
    ctrl = ChihirosCo2Controller(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
    try:
        await ctrl.set_linked_manual(on=True)
        ble.writes.clear()
        await ctrl.set_linked_scene(datetime.time(9), datetime.time(17))
        await ctrl.set_linked_scene(datetime.time(9), datetime.time(17), cancel=True)
        assert [frame[5] for frame in ble.writes] == [9, 0x26, 0x26]
        assert list(ble.writes[1][6:-1]) == [9, 0, 17, 0, 127, 100]
        assert list(ble.writes[2][6:-1]) == [9, 0, 17, 0, 127, 255]
    finally:
        await ctrl.disconnect()


@pytest.mark.component
async def test_linked_scene_weekday_rollover_and_midnight_wrap() -> None:
    """Offsets wrap across midnight without rotating weekdays, matching My Chihiros."""
    ble = ScriptedTransport(name="DYNCO2-test", realtime=False)
    ctrl = ChihirosCo2Controller(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
    try:
        await ctrl.set_linked_scene(datetime.time(23), datetime.time(23, 30), 64, offset_minutes=120)
        await ctrl.set_linked_scene(datetime.time(0, 30), datetime.time(1), 64, offset_minutes=-60)
        await ctrl.set_linked_scene(datetime.time(23), datetime.time(23, 30), 64, offset_minutes=45)
        assert [(f[0], f[5], list(f[6:-1])) for f in ble.writes if f[5] == 0x26] == [
            (0xA5, 0x26, [1, 0, 1, 30, 64, 100]),
            (0xA5, 0x26, [23, 30, 23, 59, 64, 100]),
            (0xA5, 0x26, [23, 45, 0, 15, 64, 100]),
        ]
    finally:
        await ctrl.disconnect()


@pytest.mark.component
async def test_co2_linked_commands_and_classic_schedule_guards() -> None:
    """Linked manual/scene commands work only on DYNCO2/DYNSCO2, which reject classic schedule replacement."""
    for prefix in ("DYNCO2", "DYNSCO2"):
        ble = ScriptedTransport(name=f"{prefix}-test", realtime=False)
        ctrl = ChihirosCo2Controller(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
        try:
            assert ctrl.supports_linked_co2 is True
            with pytest.raises(ValueError, match="DYNCO2 / DYNSCO2"):
                await ctrl.replace_schedule([(datetime.time(9, 0), datetime.time(17, 0))])
            assert ble.connections == 0
            await ctrl.set_linked_manual(on=True)
            await ctrl.set_linked_manual(on=False)
            await ctrl.set_linked_scene(datetime.time(9, 0), datetime.time(17, 0), 0x7F, offset_minutes=15)
            await ctrl.set_linked_scene(datetime.time(9, 0), datetime.time(0, 0), 0x3F, cancel=True)
            assert [(f[0], f[5], list(f[6:-1])) for f in ble.writes if f[5] in (0x26, 0x27)] == [
                (0x5A, 0x27, [0x64]),
                (0x5A, 0x27, [0x00]),
                (0xA5, 0x26, [9, 15, 17, 15, 0x7F, 0x64]),
                (0xA5, 0x26, [9, 0, 23, 59, 0x3F, 0xFF]),
            ]
            # Linked scene writes must prepend a clock sync frame (0x5A/0x09).
            assert any(f[0] == 0x5A and f[5] == 0x09 for f in ble.writes)
            # sync_clock matches BaseChihirosDevice.sync_clock(timestamp=...).
            # encode_timestamp writes (year % 100, month, isoweekday, hour, minute, second).
            ble.writes.clear()
            await ctrl.sync_clock(datetime.datetime(2026, 12, 31, 8, 15, 0))
            assert [(f[0], f[5], list(f[6:-1])) for f in ble.writes] == [(0x5A, 0x09, [26, 12, 4, 8, 15, 0])]
        finally:
            await ctrl.disconnect()

    for prefix in ("DYPCO2", "DYAPRCO2", "DYCO2"):
        ble = ScriptedTransport(name=f"{prefix}-test", realtime=False)
        ctrl = ChihirosCo2Controller(ScriptedBLEDevice(ble.name, ble.address), transport=ble)
        assert ctrl.supports_linked_co2 is False
        with pytest.raises(ValueError, match="DYNCO2 / DYNSCO2"):
            await ctrl.set_linked_manual(on=True)
        with pytest.raises(ValueError, match="DYNCO2 / DYNSCO2"):
            await ctrl.set_linked_scene(datetime.time(9, 0), datetime.time(17, 0))
        assert ble.connections == 0 and ble.writes == []
