"""Tests for CO2 controller support: model detection, protocol and client API."""

from __future__ import annotations

import datetime

import pytest

from chihiros_led_control.devices import ChihirosCo2Controller
from chihiros_led_control.devices.co2 import co2_period_slots
from chihiros_led_control.factory import create_device, detect_model
from chihiros_led_control.models import DeviceKind
from chihiros_led_control.protocol.co2 import (
    CO2_SLOT_ON,
    create_evaluate_schedule_command,
    create_schedule_slot_command,
)
from chihiros_led_control.protocol.heater import HeaterScene, create_heater_scene_command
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
    """Evaluate-schedule and slot frames are byte-identical to the ESPHome bridge."""
    assert bytes(create_evaluate_schedule_command((0, 3))) == _reference_frame(3, 0x05, [0x07, 0xFF, 0xFF])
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
async def test_co2_set_schedule_writes_evaluate_then_on_and_off_slots() -> None:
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


@pytest.mark.unit
def test_co2_period_slots_reject_overlapping_and_empty_periods() -> None:
    """Several daily periods become on/off slots; overlapping or touching ones are refused."""
    t = datetime.time
    slots = co2_period_slots([(t(12, 30), t(18, 45)), (t(20), t(21))])
    assert slots == {t(12, 30): 0x64, t(18, 45): 0x00, t(20): 0x64, t(21): 0x00}
    assert co2_period_slots([(t(22), t(2))]) == {t(22): 0x64, t(2): 0x00}
    for periods in (
        [(t(8), t(8))],
        [(t(8), t(12)), (t(11), t(13))],
        [(t(8), t(12)), (t(12), t(13))],
        [(t(22), t(9)), (t(8), t(10))],
    ):
        with pytest.raises(ValueError, match="must"):
            co2_period_slots(periods)


@pytest.mark.unit
def test_heater_scene_uses_the_app_scene_frame() -> None:
    """A heater scene is the LED scene frame with the target temperature as the first two levels."""
    scene = HeaterScene(datetime.time(8), datetime.time(20, 30), 26.5)
    frame = create_heater_scene_command((0, 1), scene)
    assert frame[0] == 0xA5
    assert frame[5] == 25
    assert list(frame[6:-1]) == [8, 0, 20, 30, 0, 127, 26, 50] + [255] * 6
    with pytest.raises(ValueError, match="must differ"):
        HeaterScene(datetime.time(8), datetime.time(8), 25)
