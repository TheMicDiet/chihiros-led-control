"""Tests for CO2 controller support: model detection, protocol and client API."""

from __future__ import annotations

import asyncio
import datetime

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices import ChihirosCo2Controller
from chihiros_led_control.factory import create_device
from chihiros_led_control.models import DeviceKind, DeviceModel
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


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["DYCO2", "DYPCO2", "DYAPRCO2"])
def test_co2_advertisement_selects_schedule_controller(prefix: str) -> None:
    """All supported prefixes select the CO2 client, never a light."""
    device = create_device(ScriptedBLEDevice(f"{prefix}E4C6EFB0E11B", TEST_ADDRESS))  # type: ignore[arg-type]
    assert isinstance(device, ChihirosCo2Controller)
    assert device.device_kind is DeviceKind.CO2_CONTROLLER


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "override", "linked"),
    [(APRO_CO2_CONTROLLER, True, False), (NEW_CO2_CONTROLLER, False, True), (CO2_CONTROLLER, False, False)],
)
def test_co2_explicit_model_capabilities_without_advertisement(
    model: DeviceModel, override: bool, linked: bool
) -> None:
    """An explicitly selected model retains its variant capabilities without an advertised name."""
    device = ChihirosCo2Controller(ScriptedBLEDevice("", TEST_ADDRESS), model)
    assert device.supports_temporary_override is override
    assert device.supports_linked_co2 is linked


@pytest.mark.unit
def test_co2_frames_match_reference_implementation() -> None:
    """Reset and slot frames are byte-identical to the ESPHome bridge."""
    assert bytes(create_reset_schedule_command((0, 3))) == _reference_frame(3, 0x05, [0x07, 0xFF, 0xFF])
    slot = create_schedule_slot_command((0, 4), datetime.time(9, 30), CO2_SLOT_ON)
    assert bytes(slot) == _reference_frame(4, 0x16, [9, 30, 0x64])


@pytest.mark.unit
@pytest.mark.parametrize(("enabled", "suffix"), [(True, "01 0d"), (False, "00 0c")])
def test_co2_window_frame_matches_app(enabled: bool, suffix: str) -> None:
    """The Classic window frame uses its own header and carries both times."""
    frame = create_schedule_window_command((0, 4), datetime.time(8), datetime.time(10), enabled=enabled)
    assert frame == bytes.fromhex(f"5f 01 0a 00 04 01 08 00 0a 00 {suffix}")


@pytest.mark.unit
def test_co2_rejects_unknown_slot_value() -> None:
    """Only the on, off and empty slot values are encoded."""
    with pytest.raises(ValueError):
        create_schedule_slot_command((0, 1), datetime.time(8, 0), 0x01)


def _make_controller(transport: ScriptedTransport) -> ChihirosCo2Controller:
    ble_device = ScriptedBLEDevice(transport.name, transport.address)
    return ChihirosCo2Controller(ble_device, CO2_CONTROLLER, transport=transport)  # type: ignore[arg-type]


def _payloads(transport: ScriptedTransport) -> list[tuple[int, list[int]]]:
    return [(frame[5], list(frame[6:-1])) for frame in transport.writes if frame[5] not in (4, 9)]


@pytest.mark.unit
def test_co2_window_validation_checks_overlap_and_limit_at_wire_precision() -> None:
    """The maximum fits, but one more, nested windows and shared endpoints do not."""
    windows = [
        (datetime.time(minute // 60, minute % 60), datetime.time((minute + 1) // 60, (minute + 1) % 60))
        for minute in range(0, 2 * CO2_MAX_WINDOWS, 2)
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
async def test_co2_replace_empty_clears_table() -> None:
    """An empty replacement clears the table without installing any timed points."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    try:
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
async def test_co2_multi_invalid_schedule_has_no_io() -> None:
    """Reject overlapping windows before connecting to the controller."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    with pytest.raises(ValueError, match="overlap"):
        await controller.replace_schedule(
            [(datetime.time(8), datetime.time(10)), (datetime.time(10), datetime.time(11))]
        )
    assert transport.writes == []


@pytest.mark.component
async def test_co2_set_schedule_writes_window_after_both_slots() -> None:
    """A schedule write sends the enabled window after the timed points."""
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
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_clear_schedule_marks_slots_unused() -> None:
    """Disabling clears both timed points and sends the disabled window."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    try:
        await controller.clear_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(transport) == [
            (5, [7, 255, 255]),
            (22, [8, 45, 0x6F]),
            (22, [17, 15, 0x6F]),
            (1, [8, 45, 17, 15, 0]),
        ]
    finally:
        await controller.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("start", "end"),
    [
        (datetime.time(9), datetime.time(9, 0, 59)),
        (datetime.time(21), datetime.time(6)),
    ],
)
async def test_co2_schedule_requires_same_day_order(start: datetime.time, end: datetime.time) -> None:
    """Equal wire minutes and overnight windows are rejected before Bluetooth I/O."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    with pytest.raises(ValueError, match="Start Time must be before End Time"):
        await controller.set_schedule(start, end)
    assert transport.writes == []


@pytest.mark.component
@pytest.mark.parametrize(("header", "mode", "payload"), [(0x5A, 22, [17, 15, 0]), (0x5F, 1, [8, 45, 17, 15, 1])])
async def test_co2_retries_entire_batch_after_write_failure(header: int, mode: int, payload: list[int]) -> None:
    """Failure in either the OFF point or the final window frame retries the entire schedule."""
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
        first_attempt = [4, 9, *(cmd for cmd, _ in partial)]
        second_attempt = [4, 9, *(cmd for cmd, _ in schedule)]
        assert [frame[5] for frame in transport.writes] == first_attempt + second_attempt
        assert interruptions == []
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_exhausted_failure_clears_partial_schedule() -> None:
    """Exhaustion on the final window frame clears and disables the incomplete schedule."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5F, 1, [8, 45, 17, 15, 1], fail=True)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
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
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_unresolved_cleanup_is_reported() -> None:
    """A failed reset during both replacement and cleanup reports uncertainty."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5A, 5, fail=True)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
    try:
        with pytest.raises(BleakError):
            await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert interruptions == [False]
        assert len(_payloads(transport)) == 6
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_failure_before_reset_preserves_previous_schedule() -> None:
    """Failed clock writes must not trigger destructive cleanup."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5A, 9, fail=True)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
    try:
        with pytest.raises(BleakError):
            await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(transport) == []
        assert interruptions == []
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_cancellation_before_reset_preserves_previous_schedule() -> None:
    """Cancellation at the clock write leaves the previous schedule untouched."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
    pause = transport.pause("write", mode=9)
    task = asyncio.create_task(controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15)))
    try:
        await pause.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _payloads(transport) == []
        assert interruptions == []
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_interruption_callback_failure_is_isolated() -> None:
    """A broken subscriber cannot hide the original error or block other subscribers."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5A, 0x16, [17, 15, 0], fail=True)
    controller = _make_controller(transport)
    interruptions: list[bool] = []

    def broken_callback(_cleared: bool) -> None:
        raise RuntimeError("subscriber failed")

    controller.add_schedule_interruption_callback(broken_callback)
    remove = controller.add_schedule_interruption_callback(interruptions.append)
    try:
        with pytest.raises(BleakError):
            await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert interruptions == [True]
        remove()
    finally:
        await controller.disconnect()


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
async def test_co2_clock_sync_on_cold_and_reused_connection() -> None:
    """Every clock sync writes the current RTC without resetting the schedule."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    now = datetime.datetime(2026, 1, 5, 12, 0, 1)
    device = ScriptedBLEDevice(transport.name, transport.address)
    controller = ChihirosCo2Controller(
        device,
        CO2_CONTROLLER,
        transport=transport,
        clock=lambda: now,  # type: ignore[arg-type]
    )
    try:
        await controller.sync_clock()
        now += datetime.timedelta(seconds=30)
        await controller.sync_clock()
        assert [frame[5] for frame in transport.writes] == [4, 9, 9]
        assert [frame[6:-1] for frame in transport.writes[1:]] == [
            bytes([26, 1, 1, 12, 0, 1]),
            bytes([26, 1, 1, 12, 0, 31]),
        ]
        assert transport.connections == 1
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_schedule_refreshes_clock_on_reused_connection() -> None:
    """Schedule writes use the current time even when already connected."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    now = datetime.datetime(2026, 1, 5, 12, 0, 0)
    device = ScriptedBLEDevice(transport.name, transport.address)
    controller = ChihirosCo2Controller(
        device,
        CO2_CONTROLLER,
        transport=transport,
        clock=lambda: now,  # type: ignore[arg-type]
    )
    try:
        await controller.sync_clock()
        now += datetime.timedelta(minutes=1)
        await controller.set_schedule(datetime.time(8), datetime.time(9))
        clocks = [frame[6:-1] for frame in transport.writes if frame[5] == 9]
        assert clocks == [bytes([26, 1, 1, 12, 0, 0]), bytes([26, 1, 1, 12, 1, 0])]
        assert transport.connections == 1
    finally:
        await controller.disconnect()


@pytest.mark.component
@pytest.mark.parametrize("schedule", [False, True])
async def test_co2_clock_is_created_after_connection_and_on_retry(schedule: bool) -> None:
    """A connection delay and a failed write cannot leave an RTC frame stale."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    now = datetime.datetime(2026, 1, 5, 12, 0, 0)
    device = ScriptedBLEDevice(transport.name, transport.address)
    controller = ChihirosCo2Controller(
        device,
        CO2_CONTROLLER,
        transport=transport,
        clock=lambda: now,  # type: ignore[arg-type]
    )
    pause = transport.pause("connect")
    failures = 0

    def fail_once(_frame: bytes) -> tuple[bytes, ...]:
        nonlocal failures, now
        failures += 1
        if failures == 1:
            now += datetime.timedelta(seconds=20)
            raise BleakError("write failed")
        return ()

    transport.expect(0x5A, 5 if schedule else 9, respond=fail_once)
    operation = controller.set_schedule(datetime.time(8), datetime.time(9)) if schedule else controller.sync_clock()
    task = asyncio.create_task(operation)
    try:
        await pause.wait()
        now += datetime.timedelta(seconds=10)
        pause.release.set()
        await task
        clocks = [frame[6:-1] for frame in transport.writes if frame[5] == 9]
        assert clocks == [bytes([26, 1, 1, 12, 0, 10]), bytes([26, 1, 1, 12, 0, 30])]
        assert transport.connections == 2
    finally:
        await controller.disconnect()


@pytest.mark.unit
def test_co2_controller_exported_from_top_level_package() -> None:
    """Library users can import ChihirosCo2Controller from chihiros_led_control."""
    from chihiros_led_control import ChihirosCo2Controller as Exported

    assert Exported is ChihirosCo2Controller


@pytest.mark.component
async def test_co2_replace_schedule_validates_disabled_windows() -> None:
    """Invalid or excessive disabled windows fail locally before connecting."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = ChihirosCo2Controller(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
    with pytest.raises(ValueError, match="before End"):
        await controller.replace_schedule((), disabled=[(datetime.time(21, 0), datetime.time(6, 0))])
    assert transport.connections == 0
    assert transport.writes == []


@pytest.mark.component
async def test_co2_invalid_override_and_linked_scene_fail_before_io() -> None:
    """CO2 duration and scene edge cases are rejected without touching BLE."""
    apro_transport = ScriptedTransport(name="DYAPRCO2-test", realtime=False)
    apro = ChihirosCo2Controller(
        ScriptedBLEDevice(apro_transport.name, apro_transport.address), transport=apro_transport
    )
    for minutes, seconds in [(0, 0), (181, 0), (1, 60)]:
        with pytest.raises(ValueError):
            await apro.set_temporary_override(minutes, on=True, duration_seconds=seconds)
    linked_transport = ScriptedTransport(name="DYNCO2-test", realtime=False)
    linked = ChihirosCo2Controller(
        ScriptedBLEDevice(linked_transport.name, linked_transport.address), transport=linked_transport
    )
    for start, end, weekdays in [
        (datetime.time(8), datetime.time(9), 0),
        (datetime.time(8), datetime.time(8), 127),
        (datetime.time(23, 59), datetime.time(0), 127),
    ]:
        with pytest.raises(ValueError):
            await linked.set_linked_scene(start, end, weekdays)
    assert apro_transport.connections == linked_transport.connections == 0


@pytest.mark.component
async def test_co2_temporary_override_apro_only() -> None:
    """Temporary overrides succeed on DYAPRCO2 and are rejected locally on other CO2 models."""
    apro_transport = ScriptedTransport(name="DYAPRCO2-test", realtime=False)
    apro = ChihirosCo2Controller(
        ScriptedBLEDevice(apro_transport.name, apro_transport.address), transport=apro_transport
    )
    try:
        assert apro.supports_temporary_override is True
        await apro.set_temporary_override(30, on=True, duration_seconds=15)
        await apro.cancel_temporary_override()
        assert [(f[0], f[5], list(f[6:9])) for f in apro_transport.writes if f[0] == 0xA5] == [
            (0xA5, 0x14, [30, 15, 0x64]),
            (0xA5, 0x14, [0xFF, 0xFF, 0xFF]),
        ]
    finally:
        await apro.disconnect()

    for prefix in ("DYPCO2", "DYCO2"):
        transport = ScriptedTransport(name=f"{prefix}-test", realtime=False)
        controller = ChihirosCo2Controller(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
        assert controller.supports_temporary_override is False
        with pytest.raises(ValueError, match="DYAPRCO2"):
            await controller.set_temporary_override(10, on=True)
        with pytest.raises(ValueError, match="DYAPRCO2"):
            await controller.cancel_temporary_override()
        assert transport.connections == 0
        assert transport.writes == []


@pytest.mark.component
async def test_co2_linked_commands_new_and_smart_only() -> None:
    """Linked manual and scene commands succeed on DYNCO2/DYNSCO2 and are rejected locally on other models."""
    for prefix in ("DYNCO2", "DYNSCO2"):
        transport = ScriptedTransport(name=f"{prefix}-test", realtime=False)
        controller = ChihirosCo2Controller(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
        try:
            assert controller.supports_linked_co2 is True
            await controller.set_linked_manual(on=True)
            await controller.set_linked_manual(on=False)
            await controller.set_linked_scene(datetime.time(9, 0), datetime.time(17, 0), 0x7F, offset_minutes=15)
            await controller.set_linked_scene(datetime.time(9, 0), datetime.time(0, 0), 0x3F, cancel=True)
            assert [(f[0], f[5], list(f[6:-1])) for f in transport.writes if f[5] in (0x26, 0x27)] == [
                (0x5A, 0x27, [0x64]),
                (0x5A, 0x27, [0x00]),
                (0xA5, 0x26, [9, 15, 17, 15, 0x7F, 0x64]),
                (0xA5, 0x26, [9, 0, 23, 59, 0x3F, 0xFF]),
            ]
        finally:
            await controller.disconnect()

    for prefix in ("DYPCO2", "DYAPRCO2", "DYCO2"):
        transport = ScriptedTransport(name=f"{prefix}-test", realtime=False)
        controller = ChihirosCo2Controller(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
        assert controller.supports_linked_co2 is False
        with pytest.raises(ValueError, match="DYNCO2 / DYNSCO2"):
            await controller.set_linked_manual(on=True)
        with pytest.raises(ValueError, match="DYNCO2 / DYNSCO2"):
            await controller.set_linked_scene(datetime.time(9, 0), datetime.time(17, 0))
        assert transport.connections == 0
        assert transport.writes == []


@pytest.mark.component
@pytest.mark.parametrize("prefix", ["DYNCO2", "DYNSCO2"])
async def test_co2_replace_schedule_rejected_on_linked_models(prefix: str) -> None:
    """Classic schedule replacement is rejected locally on DYNCO2 and DYNSCO2."""
    transport = ScriptedTransport(name=f"{prefix}-test", realtime=False)
    controller = ChihirosCo2Controller(ScriptedBLEDevice(transport.name, transport.address), transport=transport)
    with pytest.raises(ValueError, match="DYNCO2 / DYNSCO2"):
        await controller.replace_schedule([(datetime.time(9, 0), datetime.time(17, 0))])
    assert transport.connections == 0
    assert transport.writes == []
