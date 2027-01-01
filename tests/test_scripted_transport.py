"""Public device operations against an in-memory BLE peripheral."""

from __future__ import annotations

import asyncio
import gc
import time
from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from bleak_retry_connector import BleakError
from dosing_frames import DYDOSE_CAPTURED_DAILY, dydose_daily_frame

from chihiros_led_control.const import DFU_CHAR_UUID, HM10_RX_CHAR_UUID, UART_RX_CHAR_UUID, UART_TX_CHAR_UUID
from chihiros_led_control.devices import ChihirosDevice, ChihirosDosingPump, ChihirosMagStirrer
from chihiros_led_control.exceptions import CharacteristicMissingError
from chihiros_led_control.protocol.dosing import DosingMode, DosingWorkPoint
from chihiros_led_control.protocol.notifications import DosingTotalsNotification, RuntimeNotification
from chihiros_led_control.registry import DOSING_PUMP, MAG_STIRRER, detect_model
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport
from chihiros_led_control.weekday_encoding import WeekdaySelect

pytestmark = pytest.mark.component
RUNTIME_FRAME = bytes.fromhex("5b 1b 0a 00 01 0a 01 ff")


def _light(ble: ScriptedTransport) -> ChihirosDevice:
    return ChihirosDevice(ScriptedBLEDevice(ble.name, ble.address), detect_model(ble.name), transport=ble)


def _pump(ble: ScriptedTransport) -> ChihirosDosingPump:
    return ChihirosDosingPump(ScriptedBLEDevice(ble.name, ble.address), DOSING_PUMP, transport=ble)


@pytest.fixture
async def legacy_pump() -> AsyncIterator[tuple[ScriptedTransport, ChihirosDosingPump]]:
    """Use a DYDOSE peripheral and disconnect it after each test."""
    ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    pump = _pump(ble)
    yield ble, pump
    await pump.disconnect()


def _trace(ble: ScriptedTransport) -> list[str]:
    """Observe commands in order, omitting length, sequence IDs and checksums."""
    return [f"{frame[0]:02x}: {frame[5:-1].hex(' ')}" for frame in ble.writes]


async def test_status_uses_paired_notification_endpoint_and_rejects_missing_control() -> None:
    """DFU is never a control endpoint, write-only works, and missing write endpoint closes cleanly."""
    cases: tuple[tuple[dict[str, tuple[str, ...]], str | None], ...] = (
        ({HM10_RX_CHAR_UUID: ("write", "notify"), UART_RX_CHAR_UUID: ("write",)}, HM10_RX_CHAR_UUID),
        ({UART_RX_CHAR_UUID: ("write",), UART_TX_CHAR_UUID: ("notify",)}, UART_TX_CHAR_UUID),
        ({HM10_RX_CHAR_UUID: ("write-without-response",)}, None),
    )
    for endpoints, subscription in cases:
        ble = ScriptedTransport(realtime=False, characteristics={**endpoints, DFU_CHAR_UUID: ("notify",)})
        light = _light(ble)
        seen: list[object] = []
        light.add_notification_callback(seen.append)
        ble.expect(90, 4, [1], respond=lambda _frame, s=seen: [] if s else [RUNTIME_FRAME])
        await light.query_status()
        await light.disconnect()
        expected = RuntimeNotification(27, 511, RUNTIME_FRAME) if subscription else None
        assert light.last_runtime_notification == expected
        assert seen == ([expected] if expected else [])
        assert ble.subscriptions == ([subscription] if subscription else [])
        assert [frame[5] for frame in ble.writes] == [4, 9, 4]

    missing = ScriptedTransport(realtime=False, characteristics={DFU_CHAR_UUID: ("notify",)})
    with pytest.raises(CharacteristicMissingError, match="Write characteristic missing"):
        await _light(missing).query_status()
    assert missing.writes == [] and [client.is_connected for client in missing.clients] == [False]


async def test_writes_use_supported_ack_and_do_not_interleave() -> None:
    """An outstanding GATT write holds its transaction ahead of the next client command."""
    for response in (True, False):
        props = ("write", "write-without-response") if response else ("write-without-response",)
        ble = ScriptedTransport(realtime=False, characteristics={HM10_RX_CHAR_UUID: props})
        light = _light(ble)
        hold = ble.pause("write", mode=5)
        turning_on = asyncio.create_task(light.turn_on())
        await hold.wait()
        turning_off = asyncio.create_task(light.turn_off())
        try:
            await asyncio.sleep(0)
            assert _trace(ble)[2:] == ["5a: 05 0b ff ff"]
        finally:
            hold.release.set()
            await asyncio.gather(turning_on, turning_off)
            await light.disconnect()
        assert ble.write_responses == [response] * 6 and ble.connections == 1
        assert _trace(ble)[2:] == ["5a: 05 0b ff ff", "5a: 07 00 64", "5a: 05 0b ff ff", "5a: 07 00 00"]


class TeardownFailureTransport(ScriptedTransport):
    """Simulate a peripheral that fails one teardown operation."""

    def __init__(self, operation: str, error: type[Exception]) -> None:
        """Fail the selected operation once, then allow teardown to proceed normally."""
        super().__init__(realtime=False)
        self.operation = operation
        self.error = error

    async def _wait_at(self, operation: str, mode: int | None = None) -> None:
        if operation == self.operation:
            self.operation = ""
            raise self.error("scripted teardown failure")
        await super()._wait_at(operation, mode)


async def test_retry_survives_teardown_failure_and_resends_prelude() -> None:
    """Teardown errors cannot block retry, and prelude errors reconnect and resend the prelude."""
    for operation in ("unsubscribe", "disconnect"):
        for error in (TimeoutError, EOFError):
            ble = TeardownFailureTransport(operation, error)
            light = _light(ble)
            ble.expect(
                90,
                4,
                [1],
                respond=lambda _f, t=ble: (
                    (_ for _ in ()).throw(BleakError("write failed")) if t.connections == 1 else []
                ),
            )
            try:
                await light.query_status()
                assert ble.connections == 2 and ble.is_connected
            finally:
                await light.disconnect()

    prelude_ble = ScriptedTransport(realtime=False)
    light = _light(prelude_ble)

    def reply(_frame: bytes) -> list[bytes]:
        if prelude_ble.connections == 1:
            raise BleakError("transient failure")
        return [] if light.last_runtime_notification else [RUNTIME_FRAME]

    prelude_ble.expect(90, 4, [1], respond=reply)
    await light.query_status()
    await light.disconnect()
    assert prelude_ble.connections == 2 and [c.is_connected for c in prelude_ble.clients] == [False, False]
    assert [frame[5] for frame in prelude_ble.writes] == [4, 4, 9, 4]
    assert light.last_runtime_notification == RuntimeNotification(27, 511, RUNTIME_FRAME)


async def test_idle_disconnect_races_gc_explicit_disconnect_and_reconnect() -> None:
    """Idle cleanup survives GC, simultaneous explicit disconnect, and racing commands."""
    for explicit_disconnect in (False, True):
        ble = ScriptedTransport(realtime=False, idle_disconnect_delay=0.005)
        light = _light(ble)
        await light.query_status()
        hold = ble.pause("disconnect")
        await hold.wait()
        gc.collect()
        explicit = asyncio.create_task(light.disconnect()) if explicit_disconnect else None
        if explicit is not None:
            await asyncio.sleep(0)
            assert not explicit.done()
        try:
            hold.release.set()
            if explicit is not None:
                await asyncio.wait_for(explicit, 5)
            await asyncio.wait_for(light.query_status(), 5)
            assert ble.connections == 2 and [c.is_connected for c in ble.clients] == [False, True]
        finally:
            hold.release.set()
            await light.disconnect()

    race_ble = ScriptedTransport(realtime=False, idle_disconnect_delay=0.005)
    light = _light(race_ble)
    await light.query_status()
    hold = race_ble.pause("disconnect")
    await asyncio.wait_for(hold.wait(), 5)
    query = asyncio.create_task(light.query_status())
    try:
        await asyncio.sleep(0)
        assert not query.done()
        hold.release.set()
        await asyncio.wait_for(query, 5)
        assert [c.is_connected for c in race_ble.clients] == [False, True]
    finally:
        hold.release.set()
        await light.disconnect()


async def test_unexpected_write_error_closes_reused_connection() -> None:
    """An ordinary application error must not strand a reused BLE connection."""
    ble = ScriptedTransport(realtime=False)
    light = _light(ble)
    await light.query_status()
    ble.expect(90, 7, respond=lambda _f: (_ for _ in ()).throw(ValueError("peripheral failure")))
    with pytest.raises(ValueError, match="peripheral failure"):
        await light.set_brightness(20)
    assert not ble.is_connected and not ble.clients[-1].is_connected


async def test_connection_prelude_has_default_interframe_gap() -> None:
    """The first batch frame follows the prelude by the normal BLE pacing interval."""
    ble = ScriptedTransport(realtime=True)
    _light(ble)
    times: dict[str, float] = {}

    def record(key: str):
        def _handler(_frame: bytes) -> list[bytes]:
            times[key] = time.monotonic()
            return []

        return _handler

    ble.expect(90, 9, respond=record("prelude"))
    ble.expect(90, 5, respond=record("command"))
    try:
        await ble.send([bytes.fromhex("5a 01 08 00 03 05 0b ff ff 04")], attempts=1, notification_wait=0)
        assert times["command"] - times["prelude"] >= 0.025
    finally:
        await ble.disconnect()


async def test_cancellation_cannot_orphan_a_connection() -> None:
    """Cancel at pending BLE setup or teardown operations, then reconnect cleanly."""
    for stage in ("subscribe", "unsubscribe", "disconnect"):
        ble = ScriptedTransport(realtime=False)
        light = _light(ble)
        if stage != "subscribe":
            await light.query_status()
        hold = ble.pause(stage)
        task = asyncio.create_task(light.query_status() if stage == "subscribe" else light.disconnect())
        try:
            await hold.wait()
            task.cancel()
            await asyncio.sleep(0)
            if stage != "subscribe":
                task.cancel()
                await asyncio.sleep(0)
        finally:
            hold.release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        assert [c.is_connected for c in ble.clients] == [False]
        await light.query_status()
        assert ble.connections == 2
        await light.disconnect()


async def test_vivid_fan_switches_and_led_auto_clock_and_remove() -> None:
    """VIVID fan/switches, supplied auto clock, and scene remove encode expected wire frames."""
    ble = ScriptedTransport(name="DYVVD3-test", realtime=False)
    light = _light(ble)
    assert not light.fan_auto
    await light.set_fan_auto()
    assert light.fan_auto
    await light.set_fan_speed(10)
    assert not light.fan_auto and ble.connections == 1
    assert _trace(ble)[2:] == ["5a: 05 11 ff ff", "5a: 0f 19"]
    await light.disconnect()

    for method, state, on, off in (
        ("set_temp_protect", "temp_protect", 0x30, 0x31),
        ("set_bluetooth_led", "bluetooth_led", 0x33, 0x32),
    ):
        sw_ble = ScriptedTransport(name="DYVVD3-test", realtime=False)
        sw_light = _light(sw_ble)
        switch = getattr(sw_light, method)
        await switch(True)
        assert getattr(sw_light, state) is True
        await switch(False)
        assert getattr(sw_light, state) is False
        assert _trace(sw_ble)[2:] == [f"5a: 05 {on:02x} ff ff", f"5a: 05 {off:02x} ff ff"]
        sw_ble.expect(90, 5, [on, 255, 255], fail=True)
        with pytest.raises(BleakError, match="scripted write failure"):
            await switch(True)
        assert getattr(sw_light, state) is False and not sw_ble.is_connected
        assert _trace(sw_ble).count(f"5a: 05 {on:02x} ff ff") == 4

    nw_ble = ScriptedTransport(name="DYNW60-test", realtime=False)
    nw = _light(nw_ble)
    await nw.enable_auto_mode(datetime(2026, 6, 16, 20, 30, 45))
    await nw.remove_setting(datetime(2026, 1, 1, 2, 30), datetime(2026, 1, 1, 5, 10), 10, [WeekdaySelect.monday])
    await nw.disconnect()
    assert _trace(nw_ble)[2:] == [
        "5a: 09 1a 06 02 14 1e 2d",
        "5a: 05 12 ff ff",
        "a5: 19 02 1e 05 0a 0a 40 ff ff ff ff ff ff ff ff",
    ]


async def test_cancelled_auto_command_reports_uncertainty_only_after_mode_submission() -> None:
    """Cancelling clock sync cannot change mode, but cancelling a submitted mode write can."""
    for mode_frame in (False, True):
        ble = ScriptedTransport(name="DYNW60-test", realtime=False)
        light = _light(ble)
        await light.query_status()
        notified = asyncio.Event()
        unsubscribe = light.add_mode_uncertainty_callback(notified.set)
        hold = ble.pause("write", mode=5 if mode_frame else 9)
        task = asyncio.create_task(light.enable_auto_mode())
        try:
            await hold.wait()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            unsubscribe()
            await light.disconnect()
        assert notified.is_set() is mode_frame


async def test_pump_dose_status_and_retry_boundaries() -> None:
    """Dosing/status share a session, ambiguous runs never repeat, and calibration volume retries."""
    ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    pump = _pump(ble)
    totals = bytes.fromhex("5b 10 10 00 01 1e 04 1f 00 00")
    ble.expect(165, 4, [4], respond=[totals])
    await pump.dose_ml(1, 2.0)
    await pump.query_status()
    await pump.disconnect()
    assert ble.connections == 1
    assert _trace(ble)[2:] == [
        "a5: 04 04",
        "a5: 04 05",
        "a5: 1b 01 00 00 00 14",
        "a5: 04 04",
        "a5: 04 05",
        "5a: 04 01",
    ]
    assert pump.last_dosing_totals_notification == DosingTotalsNotification((105500, 0), totals)
    ids = [int.from_bytes(frame[3:5]) for frame in ble.writes[2:5]]
    assert ids == list(range(ids[0], ids[0] + 3))

    for timed_calibration in (False, True):
        run_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
        run_pump = _pump(run_ble)
        mode, params = (22, [1, 5]) if timed_calibration else (27, [1])
        run_ble.expect(165, mode, params, fail=True)
        with pytest.raises(BleakError, match="scripted write failure"):
            await (run_pump.calibrate_channel(1, seconds=5) if timed_calibration else run_pump.dose_ml(1, 2.0))
        assert run_ble.connections == 1 and not run_ble.is_connected
        assert sum(frame[0] == 165 and frame[5] == mode for frame in run_ble.writes) == 1

    cal_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    cal_ble.expect(
        165,
        22,
        [0, 255],
        respond=lambda _f: (_ for _ in ()).throw(BleakError("transient failure")) if cal_ble.connections == 1 else [],
    )
    cal_pump = _pump(cal_ble)
    await cal_pump.calibrate_channel(0, volume_ml=4.05)
    await cal_pump.disconnect()
    assert cal_ble.connections == 2 and _trace(cal_ble).count("a5: 16 00 ff 04 05") == 2


async def test_pump_programming_readback_caching_and_edge_cases(legacy_pump) -> None:
    """Legacy and generic programming handle weekday guards, cached/latest counters, and null sentinels."""
    ble, pump = legacy_pump
    points = [DosingWorkPoint(8, 0, volume_ml=1.0)]
    with pytest.raises(ValueError, match="daily volume"):
        await pump.program_channel(0, active=True, compensate=False, frequency=64, mode=DosingMode.TIMER, points=points)
    assert not ble.writes and ble.connections == 0

    ble.expect(165, 4, [5], respond=[dydose_daily_frame()])
    assert await pump.program_channel(
        0, active=True, compensate=False, frequency=64, dose_per_day_ml=1.0, mode=DosingMode.TIMER, points=points
    )
    assert _trace(ble)[2:] == ["a5: 04 05", "a5: 20 00 00 01", "a5: 1b 00 40 01 00 00 0a", "a5: 15 00 03 08 00 00 0a"]

    for reply in ([], [dydose_daily_frame()[:8]], [dydose_daily_frame()[:-1] + b"\x00"]):
        r_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
        r_pump = _pump(r_ble)
        replies = iter([[DYDOSE_CAPTURED_DAILY], reply])
        r_ble.expect(165, 4, [5], respond=lambda _f, it=replies: next(it))
        await r_pump.query_dosed_today()
        assert await r_pump.program_channel(0, active=True, dose_per_day_ml=1.0) is False
        assert _trace(r_ble)[2:] == ["a5: 04 05", "a5: 04 05", "a5: 1b 00 7f 01 01 00 0a"]
        await r_pump.disconnect()

    for latest in (0, 5):
        l_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
        l_pump = _pump(l_ble)
        l_ble.expect(165, 4, [5], respond=[dydose_daily_frame(5 - latest), dydose_daily_frame(latest)])
        assert await l_pump.program_channel(0, active=True, dose_per_day_ml=1.0) is (latest == 0)
        assert l_ble.writes[-1][9] == int(latest != 0)
        await l_pump.disconnect()


async def test_generic_programming_multiframe_and_daily_setter(legacy_pump) -> None:
    """Generic counter cache, multiframe schedule IDs, and apply_dosing_settings sentinel work."""
    g_ble = ScriptedTransport(name="DYTDOS-test", realtime=False)
    g_pump = _pump(g_ble)
    header = bytes.fromhex("5b 10 16 00 01 22")
    replies = iter([[], [header + b"\x00\x05\x00\x06"], [header + b"\x00\x00"], []])
    g_ble.expect(165, 4, [5], respond=lambda _f: next(replies))
    for channel, expected in ((0, True), (1, False), (1, False), (0, True)):
        result = await g_pump.program_channel(channel, active=True, compensate=False, dose_per_day_ml=1.0)
        assert result is expected
    assert _trace(g_ble)[2::3] == ["a5: 04 05"] * 4 and [f[9] for f in g_ble.writes[4::3]] == [0, 1, 1, 0]

    await g_pump.set_schedule(0, DosingMode.TIMER, [DosingWorkPoint(hour, 0, volume_ml=1) for hour in range(14)])
    sched_frames = [frame for frame in g_ble.writes if frame[0] == 165 and frame[5] == 21]
    assert len(sched_frames) == 2
    assert int.from_bytes(sched_frames[1][3:5]) == int.from_bytes(sched_frames[0][3:5]) + 1
    await g_pump.disconnect()

    ble, pump = legacy_pump
    daily_replies = iter([[], [DYDOSE_CAPTURED_DAILY]])
    ble.expect(165, 4, [5], respond=lambda _f: next(daily_replies))
    await pump.apply_dosing_settings(0, 1.0)
    await pump.apply_dosing_settings(0, 1.0)
    await pump.apply_dosing_settings(0, None, is_first_setting=True)
    assert _trace(ble)[2:] == [
        "a5: 04 05",
        "a5: 1b 00 7f 01 00 00 0a",
        "a5: 04 05",
        "a5: 1b 00 7f 01 01 00 0a",
        "a5: 1b 00 7f 01 00 ff ff",
    ]


async def test_programming_uses_concurrent_poll_and_connection_setup_replies(legacy_pump) -> None:
    """Programming uses a concurrent poll's reply or connection-setup daily telemetry."""
    ble, pump = legacy_pump
    await pump.query_dosed_totals()
    replies = iter([[DYDOSE_CAPTURED_DAILY], []])
    ble.expect(165, 4, [5], respond=lambda _f: next(replies))
    hold = ble.pause("write", mode=4)
    poll = asyncio.create_task(pump.query_dosed_today())
    await hold.wait()
    settings = {"compensate": False, "mode": DosingMode.TIMER, "points": [DosingWorkPoint(8, 0, volume_ml=1)]}
    program = asyncio.create_task(pump.program_channel(0, active=True, dose_per_day_ml=1.0, **settings))
    await asyncio.sleep(0)
    hold.release.set()
    await poll
    assert await program is False
    assert _trace(ble)[2:5] == ["a5: 04 04", "a5: 04 05", "a5: 04 05"]
    assert _trace(ble)[-3:] == ["a5: 20 00 00 01", "a5: 1b 00 7f 01 01 00 0a", "a5: 15 00 03 08 00 00 0a"]
    ids = [int.from_bytes(frame[3:5]) for frame in ble.writes[-4:]]
    assert ids == list(range(ids[0], ids[0] + 4))

    setup_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    setup_pump = _pump(setup_ble)
    setup_ble.expect(90, 4, [1], respond=[DYDOSE_CAPTURED_DAILY])
    assert await setup_pump.program_channel(0, active=True, dose_per_day_ml=1.0) is False
    assert [frame[5] for frame in setup_ble.writes] == [4, 9, 4, 27]
    assert setup_pump.last_dosing_daily_notification is not None
    await setup_pump.disconnect()


async def test_notifications_from_a_retired_connection_are_ignored(legacy_pump) -> None:
    """Queued callbacks cannot publish telemetry after the transport retires the client."""
    ble, pump = legacy_pump
    await pump.query_dosed_totals()
    hold = ble.pause("unsubscribe")
    disconnect = asyncio.create_task(pump.disconnect())
    await hold.wait()
    try:
        ble.notify(DYDOSE_CAPTURED_DAILY)
        assert pump.last_dosing_daily_notification is None
    finally:
        hold.release.set()
        await disconnect
    ble.expect(165, 4, [5], respond=[DYDOSE_CAPTURED_DAILY])
    await pump.query_dosed_today()
    assert pump.last_dosing_daily_notification is not None
    assert pump.last_dosing_daily_notification.raw == DYDOSE_CAPTURED_DAILY


async def test_extra_dose_waits_until_counter_based_programming_finishes(legacy_pump) -> None:
    """A queued extra dose cannot change today's count between readback and the write."""
    ble, pump = legacy_pump
    await pump.query_dosed_totals()
    ble.expect(165, 4, [5], respond=[dydose_daily_frame()])
    hold = ble.pause("write", mode=4)
    program = asyncio.create_task(pump.program_channel(0, active=True, dose_per_day_ml=1.0))
    await hold.wait()
    dose = asyncio.create_task(pump.dose_ml(0, 0.2, extra=True))
    await asyncio.sleep(0)
    hold.release.set()
    assert await program is True
    await dose
    assert [frame[5] for frame in ble.writes[3:]] == [4, 27, 4, 4, 27]
    assert ble.writes[4][8:10] == b"\x01\x00" and ble.writes[-1][8] == 2


async def test_programming_query_failures_and_reconnect_guards(legacy_pump) -> None:
    """Failed queries stop programming, cancelled queries release locks, and reconnect requires reread."""
    ble, pump = legacy_pump
    ble.expect(165, 4, [5], fail=True)
    with pytest.raises(BleakError, match="scripted write failure"):
        await pump.program_channel(0, active=True, dose_per_day_ml=1.0)
    assert [frame[5] for frame in ble.writes if frame[0] == 165] == [4, 4, 4]

    c_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    c_pump = _pump(c_ble)
    await c_pump.query_dosed_totals()
    hold = c_ble.pause("write", mode=4)
    task = asyncio.create_task(c_pump.program_channel(0, active=True, dose_per_day_ml=1.0))
    await hold.wait()
    c_ble.notify(DYDOSE_CAPTURED_DAILY)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert await asyncio.wait_for(c_pump.program_channel(0, active=True, dose_per_day_ml=1.0), 5) is False
    assert [frame[5] for frame in c_ble.writes if frame[0] == 165] == [4, 4, 4, 27]
    await c_pump.disconnect()

    r_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    r_pump = _pump(r_ble)
    await r_pump.query_dosed_totals()
    replies = iter([[dydose_daily_frame()], [DYDOSE_CAPTURED_DAILY]])
    r_ble.expect(165, 4, [5], respond=lambda _f: next(replies))
    r_hold = r_ble.pause("write", mode=4)
    program = asyncio.create_task(r_pump.program_channel(0, active=True, dose_per_day_ml=1.0))
    await r_hold.wait()
    disconnect = asyncio.create_task(r_pump.disconnect())
    await asyncio.sleep(0)
    r_hold.release.set()
    await disconnect
    with pytest.raises(BleakError, match="reconnected after querying today's counter"):
        await program
    assert [frame[5] for frame in r_ble.writes if frame[0] == 165] == [4, 4]
    assert await r_pump.program_channel(0, active=True, dose_per_day_ml=1.0) is False
    assert _trace(r_ble)[-2:] == ["a5: 04 05", "a5: 1b 00 7f 01 01 00 0a"]
    await r_pump.disconnect()


async def test_partial_program_write_and_cancellation_are_not_replayed(caplog: pytest.LogCaptureFixture) -> None:
    """Ambiguous partial writes and cancellations never replay the batch and warn on cancellation."""
    for error_type in (BleakError, TimeoutError, EOFError, BrokenPipeError):
        ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
        pump = _pump(ble)
        ble.expect(165, 4, [5], respond=[dydose_daily_frame()])
        ble.expect(165, 27, respond=lambda _f, et=error_type: (_ for _ in ()).throw(et("scripted delivery failure")))
        with pytest.raises(BleakError, match="may be partially programmed"):
            await pump.program_channel(
                0,
                active=True,
                compensate=False,
                dose_per_day_ml=1.0,
                mode=DosingMode.TIMER,
                points=[DosingWorkPoint(8, 0, volume_ml=1)],
            )
        assert _trace(ble)[2:] == ["a5: 04 05", "a5: 20 00 00 01", "a5: 1b 00 7f 01 00 00 0a"]
        assert ble.connections == 1 and not ble.is_connected

    c_ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    c_pump = _pump(c_ble)
    c_ble.expect(165, 4, [5], respond=[dydose_daily_frame()])
    hold = c_ble.pause("write", mode=27)
    task = asyncio.create_task(
        c_pump.program_channel(
            0,
            active=True,
            compensate=False,
            dose_per_day_ml=1.0,
            mode=DosingMode.TIMER,
            points=[DosingWorkPoint(8, 0, volume_ml=1)],
        )
    )
    await hold.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert "Pump channel may be partially programmed" in caplog.text
    assert _trace(c_ble)[2:] == ["a5: 04 05", "a5: 20 00 00 01", "a5: 1b 00 7f 01 00 00 0a"]
    assert not c_ble.is_connected


async def test_legacy_pump_clock_subtypes_and_validation_guards(legacy_pump) -> None:
    """Legacy pump writes Monday-first clock, distinguishes subtypes, and validates locally."""
    for name in ("DYDOSE-test", "DYDOSED-test", "DYNDOS-test"):
        ble = ScriptedTransport(name=name, realtime=False)
        pump = ChihirosDosingPump(
            ScriptedBLEDevice(ble.name, ble.address), transport=ble, clock=lambda: datetime(2026, 11, 23, 7, 59)
        )
        await pump.dose_ml(0, 2.5)
        await pump.dose_ml(0, 4.0, extra=True)
        await pump.disconnect()
        trace = _trace(ble)
        assert trace[1] == "5a: 09 1a 0b 01 07 3b 00"
        assert [line for line in trace if line.startswith("a5: 1b")] == [
            "a5: 1b 00 00 00 00 19",
            "a5: 1b 00 00 02 00 28",
        ]

    ble, pump = legacy_pump
    with pytest.raises(ValueError, match="valid wall-clock time"):
        await pump.program_channel(
            0,
            active=True,
            compensate=False,
            dose_per_day_ml=1.0,
            mode=DosingMode.TIMER,
            points=[DosingWorkPoint(25, 0, volume_ml=1)],
        )
    with pytest.raises(ValueError, match="Frequency must be"):
        await pump.program_channel(0, active=True, dose_per_day_ml=1.0, frequency=256)
    with pytest.raises(ValueError, match="between 0 and 3"):
        await pump.reset_total_dosed(4)
    with pytest.raises(ValueError, match="between 0 and 3"):
        await pump.reset_channel(4)
    with pytest.raises(ValueError, match="without reprogramming"):
        await pump.set_channel_active(0, active=True, compensate=False)
    with pytest.raises(ValueError, match="5-second"):
        await pump.calibrate_channel(0, seconds=10)
    with pytest.raises(ValueError, match="not both"):
        await pump.calibrate_channel(0, seconds=5, volume_ml=4.0)
    with pytest.raises(ValueError, match="reprogramming its schedule"):
        await pump.program_channel(0, active=True, compensate=False, dose_per_day_ml=1.5, is_first_setting=False)
    with pytest.raises(ValueError, match="at most 24"):
        await pump.set_schedule(
            0, DosingMode.TIMER, [DosingWorkPoint(8, i, volume_ml=1) for i in range(25)], compensate=False
        )
    with pytest.raises(ValueError, match="same day"):
        await pump.set_schedule(0, DosingMode.FREE, [DosingWorkPoint(23, 0, duration_minutes=120)], compensate=False)
    with pytest.raises(ValueError, match="distinct dose minutes"):
        window = DosingWorkPoint(8, 0, duration_minutes=120)
        await pump.set_schedule(0, DosingMode.FREE, [window, window], compensate=False)
    assert not ble.writes
    await pump.set_schedule(0, DosingMode.TIMER, [DosingWorkPoint(8, 0, volume_ml=1)], compensate=False)
    await pump.program_channel(0, active=True, dose_per_day_ml=1.5, is_first_setting=False)
    assert _trace(ble)[2:] == ["a5: 20 00 00 01", "a5: 15 00 03 08 00 00 0a", "a5: 1b 00 7f 01 01 00 0f"]


async def test_stirrer_flag_guard_and_noop_status() -> None:
    """Standalone stirrer rejects first_setting=False and query_status does no BLE I/O."""
    ble = ScriptedTransport(name="DYMIXR-test", realtime=False)
    stirrer = ChihirosMagStirrer(ScriptedBLEDevice(ble.name, ble.address), MAG_STIRRER, transport=ble)
    with pytest.raises(ValueError, match="Standalone stirrer schedules require first_setting: true"):
        await stirrer.set_stir_schedule(0, [DosingWorkPoint(8, 0, volume_ml=1)], is_first_setting=False)
    await stirrer.query_status()
    assert ble.connections == 0 and ble.writes == []
