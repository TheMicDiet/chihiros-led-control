"""Tests for CO2 controller support: model detection, protocol and client API."""

from __future__ import annotations

import asyncio
import datetime

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices import ChihirosCo2Controller
from chihiros_led_control.factory import create_device, detect_model
from chihiros_led_control.models import DeviceKind
from chihiros_led_control.protocol.co2 import (
    CO2_SLOT_ON,
    create_reset_schedule_command,
    create_schedule_slot_command,
)
from chihiros_led_control.registry import CO2_CONTROLLER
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
def test_dypco2_resolves_to_co2_controller() -> None:
    """The advertised DYPCO2 prefix selects the CO2 controller family."""
    model = detect_model("DYPCO2E4C6EFB0E11B")
    assert model is CO2_CONTROLLER
    assert model.device_kind is DeviceKind.CO2_CONTROLLER
    device = create_device(ScriptedBLEDevice("DYPCO2E4C6EFB0E11B", TEST_ADDRESS))  # type: ignore[arg-type]
    assert isinstance(device, ChihirosCo2Controller)


@pytest.mark.unit
def test_co2_frames_match_reference_implementation() -> None:
    """Reset and slot frames are byte-identical to the ESPHome bridge."""
    assert bytes(create_reset_schedule_command((0, 3))) == _reference_frame(3, 0x05, [0x07, 0xFF, 0xFF])
    slot = create_schedule_slot_command((0, 4), datetime.time(9, 30), CO2_SLOT_ON)
    assert bytes(slot) == _reference_frame(4, 0x16, [9, 30, 0x64])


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


@pytest.mark.component
async def test_co2_set_schedule_writes_reset_then_on_and_off_slots() -> None:
    """A schedule write authenticates, syncs the clock and writes both slots."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    try:
        await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert [frame[5] for frame in transport.writes[:2]] == [4, 9]
        assert _payloads(transport) == [(5, [7, 255, 255]), (22, [8, 45, 0x64]), (22, [17, 15, 0x00])]
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_clear_schedule_marks_slots_unused() -> None:
    """Disabling keeps the slot times but marks both slots empty."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    try:
        await controller.clear_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(transport) == [(5, [7, 255, 255]), (22, [8, 45, 0x6F]), (22, [17, 15, 0x6F])]
    finally:
        await controller.disconnect()


@pytest.mark.unit
async def test_co2_schedule_requires_distinct_times() -> None:
    """Equal on and off times are rejected before anything is sent."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    with pytest.raises(ValueError):
        await controller.set_schedule(datetime.time(9, 0), datetime.time(9, 0))
    assert transport.writes == []


@pytest.mark.component
async def test_co2_retries_entire_batch_after_off_slot_failure() -> None:
    """An incomplete ON/OFF pair is retried from clock and reset."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    failures = 0

    def fail_once(_frame: bytes) -> tuple[bytes, ...]:
        nonlocal failures
        failures += 1
        if failures == 1:
            raise BleakError("OFF failed")
        return ()

    transport.expect(0x5A, 0x16, [17, 15, 0], respond=fail_once)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
    try:
        await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert [frame[5] for frame in transport.writes] == [4, 9, 5, 22, 22, 4, 9, 5, 22, 22]
        assert _payloads(transport) == [
            (5, [7, 255, 255]),
            (22, [8, 45, 100]),
            (22, [17, 15, 0]),
            (5, [7, 255, 255]),
            (22, [8, 45, 100]),
            (22, [17, 15, 0]),
        ]
        assert interruptions == []
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_exhausted_failure_clears_partial_schedule() -> None:
    """Exhaustion after reset sends a fresh reset and two EMPTY slots."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    transport.expect(0x5A, 0x16, [17, 15, 0], fail=True)
    controller = _make_controller(transport)
    interruptions: list[bool] = []
    controller.add_schedule_interruption_callback(interruptions.append)
    try:
        with pytest.raises(BleakError):
            await controller.set_schedule(datetime.time(8, 45), datetime.time(17, 15))
        assert _payloads(transport)[-3:] == [(5, [7, 255, 255]), (22, [8, 45, 111]), (22, [17, 15, 111])]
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
        assert _payloads(transport)[-3:] == [(5, [7, 255, 255]), (22, [8, 45, 111]), (22, [17, 15, 111])]
        assert interruptions == [True]
    finally:
        await controller.disconnect()


@pytest.mark.component
async def test_co2_clock_sync_on_cold_and_reused_connection() -> None:
    """Every clock sync writes an RTC frame without resetting the schedule."""
    transport = ScriptedTransport(name="DYPCO2-test", realtime=False)
    controller = _make_controller(transport)
    try:
        await controller.sync_clock()
        await controller.sync_clock()
        assert [frame[5] for frame in transport.writes] == [4, 9, 9]
        assert transport.connections == 1
    finally:
        await controller.disconnect()
