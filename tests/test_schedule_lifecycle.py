"""Behavioral scene/custom-controller and Lite replay regressions."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import replace
from datetime import datetime, time

import pytest
from bleak_retry_connector import BleakError

from chihiros_led_control.devices.led import ChihirosDevice, LedSchedule
from chihiros_led_control.models import WHITE_CHANNELS, DeviceModel, LedControllerMode, LedSpec, supports_weekdays
from chihiros_led_control.protocol import led as commands
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport
from chihiros_led_control.weekday_encoding import WeekdaySelect


def _device(name: str = "DYLITE-test", *, model: DeviceModel | None = None) -> tuple[ChihirosDevice, ScriptedTransport]:
    transport = ScriptedTransport(realtime=False, name=name)
    device = ChihirosDevice(
        ScriptedBLEDevice(name, transport.address),
        model or DeviceModel("Test", (), LedSpec(WHITE_CHANNELS)),
        transport=transport,
    )
    return device, transport


def _scene() -> LedSchedule:
    return LedSchedule(datetime(2026, 10, 16, 8), datetime(2026, 10, 16), 90)


def _operations(frames: list[bytes]) -> list[tuple[int, int, bytes]]:
    return [(frame[0], frame[5], frame[6:-1]) for frame in frames if frame[5] not in (4, 9)]


@pytest.mark.unit
async def test_scene_end_encoding_and_weekday_selector_classification() -> None:
    """Only midnight end encodes 23:59, and no-weekday prefixes reject partial weeks before BLE I/O."""
    for end, encoded in ((time(0, 0), b"\x17\x3b"), (time(18, 0), b"\x12\x00")):
        active = commands.create_add_auto_setting_command((0, 1), time(8), end, [90], 0, 127)
        inactive = commands.create_delete_auto_setting_command((0, 1), time(8), end, 0, 127)
        assert active[8:10] == encoded and len(active[6:-1]) == 14 and active[12] == 90
        assert inactive[8:10] == encoded and inactive[12:-1] == bytes([255] * 8)

    no_weekday_prefixes = "DYZSD DYNA2N DYNA2 DYNC2N DYCXD DYECO MDTM DYDD DYCOM DYNCM DYFISHDL DYLITE DYZLPD DYZPRO"
    assert all(not supports_weekdays(f"{prefix}-test") for prefix in no_weekday_prefixes.split())
    assert supports_weekdays("DYRGBV-test") and supports_weekdays("unclassified-test")

    device, transport = _device()
    setting = LedSchedule(_scene().sunrise, _scene().sunset, weekdays=[WeekdaySelect.monday])
    with pytest.raises(ValueError, match="weekday selection"):
        await device.replace_settings([setting])
    assert not transport.writes


@pytest.mark.component
async def test_scene_initialization_and_unchanged_lite_reconnect() -> None:
    """Scene replacement and explicit auto enable keep Lite schedules, while reconnect never replays."""
    device, transport = _device()
    await device.replace_settings([_scene()])
    assert device.controller_mode is LedControllerMode.SCENE
    expected = [
        (90, 5, bytes([0x28, 255, 255])),
        (90, 5, bytes([18, 255, 255])),
        (165, 25, bytes([8, 0, 23, 59, 0, 127, 90] + [255] * 7)),
    ]
    assert _operations(transport.writes) == expected
    for _ in range(2):
        await device.disconnect()
        before = len(transport.writes)
        await device.query_status()
        assert _operations(transport.writes[before:]) == []
    assert transport.connections == 3
    await device.set_manual_mode()
    before = len(transport.writes)
    await device.enable_auto_mode()
    assert _operations(transport.writes[before:]) == expected
    await device.disconnect()


@pytest.mark.component
async def test_reset_auto_curve_preserves_owned_scene_replay() -> None:
    """Resetting custom points never erases or replaces the separate scene controller."""
    device, transport = _device()
    await device.replace_settings([_scene()])
    before = len(transport.writes)
    await device.reset_auto_curve()
    assert _operations(transport.writes[before:]) == [(90, 5, bytes([5, 255, 255]))]
    assert device.controller_mode is LedControllerMode.SCENE
    await device.disconnect()
    before = len(transport.writes)
    await device.query_status()
    assert _operations(transport.writes[before:]) == []
    before = len(transport.writes)
    await device.enable_auto_mode()
    assert [payload for _, _, payload in _operations(transport.writes[before:])][:2] == [
        bytes([0x28, 255, 255]),
        bytes([18, 255, 255]),
    ]
    await device.disconnect()


@pytest.mark.component
async def test_led_replacement_allocates_ids_in_wire_order() -> None:
    """Queued and cold scene/curve replacements assign sequential wire IDs."""
    for curve in (False, True):
        device, transport = _device()
        await device.query_status()
        before = len(transport.writes)
        hold = transport.pause("write", mode=5)
        first = asyncio.create_task(
            device.set_auto_curve([(0, 480, 50)]) if curve else device.replace_settings([_scene()])
        )
        await hold.wait()
        second = asyncio.create_task(
            device.set_auto_curve([(0, 600, 60)]) if curve else device.replace_settings([_scene()])
        )
        try:
            await asyncio.sleep(0)
        finally:
            hold.release.set()
            await asyncio.gather(first, second)
            await device.disconnect()
        ids = [int.from_bytes(frame[3:5]) for frame in transport.writes[before:]]
        assert ids == list(range(ids[0], ids[0] + len(ids)))

        cold, cold_ble = _device("DYRGB-test")
        try:
            await (
                cold.set_auto_curve([(0, 480, 50), (0, 600, 60)])
                if curve
                else cold.replace_settings([_scene(), _scene()])
            )
            frames = [frame for frame in cold_ble.writes if frame[5] in (5, 6, 25)]
            assert len(frames) == 4
            cold_ids = [int.from_bytes(frame[3:5]) for frame in frames]
            assert cold_ids == list(range(cold_ids[0], cold_ids[0] + len(cold_ids)))
        finally:
            await cold.disconnect()


@pytest.mark.component
async def test_scene_firmware_and_capability_gates() -> None:
    """Old firmware and no-scene models reject scenes while retaining custom-curve replay."""
    expected_curve = [
        (90, 5, bytes([5, 255, 255])),
        (90, 5, bytes([3, 255, 255])),
        (90, 6, bytes([0, 16, 90])),
        (90, 6, bytes([0, 36, 0])),
    ]
    for firmware in (19, 20, 27):
        device, transport = _device()
        transport.expect(90, 4, [1], respond=[bytes([0x5B, firmware, 0x0A, 0, 1, 0x0A, 1, 0xFF])])
        await device.query_status()
        if firmware < 20:
            with pytest.raises(ValueError, match="firmware 20"):
                await device.replace_settings([_scene()])
            assert not _operations(transport.writes)
        else:
            await device.replace_settings([_scene()])
        before = len(transport.writes)
        await device.set_auto_curve([(0, 480, 90), (0, 1080, 0)])
        assert device.controller_mode is LedControllerMode.CUSTOM_CURVE
        assert _operations(transport.writes[before:]) == expected_curve
        await device.disconnect()
        before = len(transport.writes)
        await device.query_status()
        assert _operations(transport.writes[before:]) == []
        before = len(transport.writes)
        await device.enable_auto_mode()
        assert _operations(transport.writes[before:]) == expected_curve
        await device.disconnect()

    no_scene_model = DeviceModel("No scenes", (), LedSpec(WHITE_CHANNELS, scene_min_firmware=None))
    device, transport = _device(model=no_scene_model)
    transport.expect(90, 4, [1], respond=[bytes.fromhex("5b 1b 0a 00 01 0a 01 ff")])
    await device.query_status()
    with pytest.raises(ValueError, match="does not support scenes"):
        await device.replace_settings([_scene()])
    assert not _operations(transport.writes)
    await device.set_auto_curve([(0, 480, 50)])
    assert transport.writes[-1][5] == 6
    await device.disconnect()


async def _prepare_non_replay_authority(authority: str) -> tuple[ChihirosDevice, ScriptedTransport]:
    device, transport = _device("DYRGB-test" if authority == "non_lite" else "DYLITE-test")
    if authority in ("manual", "brightness", "non_lite"):
        await device.replace_settings([_scene()])
        if authority == "manual":
            await device.set_manual_mode()
        elif authority == "brightness":
            await device.set_brightness(50)
    elif authority == "incremental":
        await device.add_setting(_scene().sunrise, _scene().sunset)
        await device.enable_auto_mode()
    else:
        await device.enable_auto_mode()
    return device, transport


@pytest.mark.component
async def test_reconnect_never_resets_without_authoritative_lite_auto_schedule() -> None:
    """Unknown state, incremental edits, manual mode, and non-Lite models never replay on reconnect."""
    for authority in ("unknown", "incremental", "manual", "brightness", "non_lite"):
        device, transport = await _prepare_non_replay_authority(authority)
        await device.disconnect()
        before = len(transport.writes)
        await device.query_status()
        assert not _operations(transport.writes[before:])
        await device.disconnect()


@pytest.mark.component
async def test_lite_cold_manual_commands_suppress_replay_and_report_uncertainty() -> None:
    """Cold manual commands suppress stale Lite replay and report uncertainty on failure."""
    for method in ("turn_off", "set_brightness", "set_manual_mode"):
        device, transport = _device()
        await device.replace_settings([_scene()])
        await device.disconnect()
        before = len(transport.writes)
        try:
            await (device.set_brightness(50) if method == "set_brightness" else getattr(device, method)())
            operations = _operations(transport.writes[before:])
            assert operations[0] == (90, 5, bytes.fromhex("0b ff ff"))
            assert [op[1] for op in operations] == ([5] if method == "set_manual_mode" else [5, 7])
        finally:
            await device.disconnect()

    device, transport = _device()
    await device.replace_settings([_scene()])
    await device.disconnect()
    reported: list[bool] = []
    device.add_mode_uncertainty_callback(lambda: reported.append(True))
    before = len(transport.writes)
    transport.expect(90, 5, [11], fail=True)
    try:
        with pytest.raises(BleakError):
            await device.set_manual_mode()
        assert reported == [True]
        assert all(op == (90, 5, bytes.fromhex("0b ff ff")) for op in _operations(transport.writes[before:]))
    finally:
        await device.disconnect()


async def _run_idle_manual_case(method: str) -> None:
    transport = ScriptedTransport(realtime=False, name="DYLITE-test", idle_disconnect_delay=0.005)
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address),
        DeviceModel("Test", (), LedSpec(WHITE_CHANNELS)),
        transport=transport,
    )
    reported: list[bool] = []
    device.add_mode_uncertainty_callback(lambda: reported.append(True))
    hold = transport.pause("disconnect")
    try:
        await device.replace_settings([_scene()])
        await asyncio.wait_for(hold.wait(), 5)
        before = len(transport.writes)
        if method == "failed_manual":
            transport.expect(90, 5, [11], fail=True)
        hold.release.set()
        if method == "failed_manual":
            with pytest.raises(BleakError):
                await device.set_manual_mode()
            assert reported == [True]
        else:
            await (device.set_brightness(50) if method == "set_brightness" else getattr(device, method)())
            assert not reported
        assert transport.connections >= 2
        operations = _operations(transport.writes[before:])
        assert operations[0] == (90, 5, bytes.fromhex("0b ff ff"))
        assert all(m in (5, 7) and (m != 5 or p == bytes.fromhex("0b ff ff")) for _, m, p in operations)
    finally:
        hold.release.set()
        await device.disconnect()


@pytest.mark.component
async def test_lite_manual_command_after_idle_disconnect() -> None:
    """Idle teardown followed by manual control never replays the prior auto schedule."""
    for method in ("turn_off", "set_brightness", "set_manual_mode", "failed_manual"):
        await _run_idle_manual_case(method)


@pytest.mark.component
async def test_all_day_weekdays_mixed_aliases_and_explicit_custom_controller() -> None:
    """All-day masks, mixed-alias Lite detection, and explicit custom controller mode/reset work."""
    for name in ("DYRGB-test", "DYLITE-test"):
        device, transport = _device(name)
        for weekdays in (None, [], [WeekdaySelect.everyday]):
            await device.replace_settings([replace(_scene(), weekdays=weekdays)])
            await device.add_setting(_scene().sunrise, _scene().sunset, weekdays=weekdays)
            await device.remove_setting(_scene().sunrise, _scene().sunset, weekdays=weekdays)
        await device.disconnect()
        assert [p[5] for c, m, p in _operations(transport.writes) if (c, m) == (165, 25)] == [127] * 9

    mixed = DeviceModel("Mixed aliases", ("DYSSD", "DYZSD"), LedSpec(WHITE_CHANNELS))
    for name, weekdays in (("DYSSD-test", True), ("DYZSD-test", False)):
        device, transport = _device(name, model=mixed)
        assert device.supports_weekdays is weekdays
        await device.replace_settings([_scene()])
        await device.disconnect()
        before = len(transport.writes)
        await device.query_status()
        assert _operations(transport.writes[before:]) == []
        before = len(transport.writes)
        await device.enable_auto_mode()
        assert (len(_operations(transport.writes[before:])) > 1) is not weekdays
        await device.disconnect()

    custom, custom_ble = _device("DYRGB-test")
    await custom.enable_auto_mode(controller_mode=LedControllerMode.CUSTOM_CURVE)
    await custom.reset_settings(controller_mode=LedControllerMode.CUSTOM_CURVE)
    await custom.disconnect()
    assert _operations(custom_ble.writes) == [(90, 5, bytes([3, 255, 255])), (90, 5, bytes([5, 255, 255]))]


@pytest.mark.component
async def test_failed_replacement_revokes_stale_replay_authority() -> None:
    """Retries and later reconnects cannot replay an obsolete library schedule."""
    device, transport = _device()
    await device.replace_settings([_scene()])
    transport.expect(165, 25, fail=True)
    with pytest.raises(BleakError):
        await device.replace_settings([_scene()])
    before = len(transport.writes)
    await device.query_status()
    assert not _operations(transport.writes[before:])
    await device.disconnect()


@pytest.mark.component
async def test_cancelled_cleanup_cannot_clear_a_newer_curve() -> None:
    """Finish clearing a partial curve before allowing a replacement to reach GATT."""
    device, ble = _device("DYRGB-test")
    cleanup_armed = asyncio.Event()
    cleanup = None

    def fail_point(_frame: bytes) -> list[bytes]:
        nonlocal cleanup
        if ble.connections == 3:
            cleanup = ble.pause("connect")
            cleanup_armed.set()
        raise BleakError("point write failed")

    ble.expect(90, 6, [0, 16, 90], respond=fail_point)
    failed = asyncio.create_task(device.set_auto_curve([(0, 480, 90)]))
    await asyncio.wait_for(cleanup_armed.wait(), 5)
    assert cleanup is not None
    await cleanup.wait()
    before = len(ble.writes)
    newer = asyncio.create_task(device.set_auto_curve([(0, 720, 30)]))
    failed.cancel()
    try:
        await asyncio.sleep(0)
        assert not failed.done() and len(ble.writes) == before
    finally:
        cleanup.release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(failed, 5)
        await asyncio.wait_for(newer, 5)
        await device.disconnect()
    assert [frame[5:-1].hex(" ") for frame in ble.writes[before:] if frame[5] in (5, 6)] == [
        "05 05 ff ff",
        "05 05 ff ff",
        "05 03 ff ff",
        "06 00 18 1e",
    ]


@pytest.mark.component
async def test_schedule_cleanup_preserves_original_cancellation() -> None:
    """A cancellation during a submitted schedule survives shielded cleanup unchanged."""
    device, transport = _device("DYRGB-test")
    hold = transport.pause("write", mode=6)
    task = asyncio.create_task(device.set_auto_curve([(0, 480, 90)]))
    try:
        await hold.wait()
        task.cancel("original cancellation")
        hold.release.set()
        with pytest.raises(asyncio.CancelledError, match="original cancellation"):
            await asyncio.wait_for(task, 5)
    finally:
        hold.release.set()
        await device.disconnect()


async def _cancel_before_reset(phase: str) -> None:
    device, transport = _device()
    await device.set_auto_curve([(0, 480, 90)])
    expected_replay = _operations(transport.writes)
    before = len(transport.writes)
    if phase != "scene_clock":
        await device.disconnect()
    hold = transport.pause("connect") if phase == "connect" else transport.pause("write", mode=9)
    replacement = (
        device.replace_settings([_scene()]) if phase == "scene_clock" else device.set_auto_curve([(0, 720, 0)])
    )
    task = asyncio.create_task(replacement)
    try:
        await hold.wait()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
    assert _operations(transport.writes[before:]) == []
    assert device.controller_mode is LedControllerMode.CUSTOM_CURVE
    await device.disconnect()
    before = len(transport.writes)
    await device.query_status()
    assert _operations(transport.writes[before:]) == []
    before = len(transport.writes)
    await device.enable_auto_mode()
    assert _operations(transport.writes[before:]) == expected_replay
    await device.disconnect()


@pytest.mark.component
async def test_cancel_before_replacement_reset_never_clears_schedule() -> None:
    """Even after admission, connection and clock writes do not justify a cleanup reset."""
    for phase in ("connect", "prelude", "scene_clock"):
        await _cancel_before_reset(phase)


async def _cancel_while_status_is_in_flight(
    device: ChihirosDevice, transport: ScriptedTransport, operation: Coroutine
) -> None:
    hold = transport.pause("write", mode=4)
    status = asyncio.create_task(device.query_status())
    try:
        await hold.wait()
        before = len(transport.writes)
        pending = asyncio.create_task(operation)
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 5)
        assert len(transport.writes) == before
    finally:
        hold.release.set()
        await asyncio.wait_for(status, 5)


async def _mutate_settings(device: ChihirosDevice, mutation: str) -> None:
    scene = _scene()
    if mutation == "add":
        await device.add_setting(scene.sunrise, scene.sunset, 50)
    elif mutation == "remove":
        await device.remove_setting(scene.sunrise, scene.sunset)
    elif mutation == "reset":
        await device.reset_settings(controller_mode=LedControllerMode.CUSTOM_CURVE)
    else:
        await device.set_auto_point(0, 480, 50)


@pytest.mark.component
async def test_cancelled_queued_operations_preserve_lite_replay() -> None:
    """Queued auto-enable and incremental edits cancelled before admission preserve owned schedules."""
    for target in (None, LedControllerMode.CUSTOM_CURVE):
        device, transport = _device()
        await device.replace_settings([_scene()])
        expected = _operations(transport.writes)
        await _cancel_while_status_is_in_flight(device, transport, device.enable_auto_mode(controller_mode=target))
        before = len(transport.writes)
        assert device.controller_mode is LedControllerMode.SCENE
        await device.disconnect()
        await device.query_status()
        assert _operations(transport.writes[before:]) == []
        before = len(transport.writes)
        await device.enable_auto_mode()
        assert _operations(transport.writes[before:]) == expected
        await device.disconnect()

    for mutation in ("add", "remove", "reset", "point"):
        device, transport = _device()
        if mutation in ("add", "remove"):
            await device.set_auto_curve([(0, 480, 90)])
        else:
            await device.replace_settings([_scene()])
        controller = device.controller_mode
        original = _operations(transport.writes)
        await _cancel_while_status_is_in_flight(device, transport, _mutate_settings(device, mutation))
        before = len(transport.writes)
        await device.disconnect()
        await device.query_status()
        assert _operations(transport.writes[before:]) == []
        before = len(transport.writes)
        await device.enable_auto_mode()
        assert device.controller_mode is controller and _operations(transport.writes[before:]) == original
        await device.disconnect()


@pytest.mark.component
async def test_queued_incremental_edit_revokes_replacement_authority() -> None:
    """Reconnect must not resurrect an owned schedule superseded by a queued edit."""
    for mutation in ("add", "remove", "reset", "point"):
        device, transport = _device()
        hold = transport.pause("write", mode=25)
        replacing = asyncio.create_task(device.replace_settings([_scene()]))
        try:
            await hold.wait()
            editing = asyncio.create_task(_mutate_settings(device, mutation))
            await asyncio.sleep(0)
            assert not editing.done()
            hold.release.set()
            await asyncio.gather(replacing, editing)
            await device.disconnect()
            before = len(transport.writes)
            await device.query_status()
            assert not _operations(transport.writes[before:])
        finally:
            hold.release.set()
            await device.disconnect()
