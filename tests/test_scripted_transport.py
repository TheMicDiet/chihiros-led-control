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


@pytest.mark.parametrize(
    ("endpoints", "subscription"),
    [
        ({HM10_RX_CHAR_UUID: ("write", "notify"), UART_RX_CHAR_UUID: ("write",)}, HM10_RX_CHAR_UUID),
        ({UART_RX_CHAR_UUID: ("write",), UART_TX_CHAR_UUID: ("notify",)}, UART_TX_CHAR_UUID),
        ({HM10_RX_CHAR_UUID: ("write-without-response",)}, None),
    ],
    ids=["ffe1-preferred", "nordic-uart", "write-only"],
)
async def test_status_uses_paired_notification_endpoint(
    endpoints: dict[str, tuple[str, ...]], subscription: str | None
) -> None:
    """DFU is never a control endpoint, even on a write-only device."""
    ble = ScriptedTransport(realtime=False, characteristics={**endpoints, DFU_CHAR_UUID: ("notify",)})
    light = _light(ble)
    seen = []
    light.add_notification_callback(seen.append)

    def reply(_frame: bytes) -> list[bytes]:
        return [] if seen else [RUNTIME_FRAME]

    ble.expect(90, 4, [1], respond=reply)
    await light.query_status()
    await light.disconnect()

    expected = RuntimeNotification(27, 511, RUNTIME_FRAME) if subscription else None
    assert light.last_runtime_notification == expected
    assert seen == ([expected] if subscription else [])
    assert ble.subscriptions == ([subscription] if subscription else [])
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]


@pytest.mark.parametrize("response", [True, False], ids=["acknowledged", "write-only"])
async def test_writes_use_supported_ack_and_do_not_interleave(response: bool) -> None:
    """An outstanding GATT write holds its transaction ahead of the next client command."""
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
    assert ble.write_responses == [response] * 6
    assert ble.connections == 1
    assert _trace(ble)[2:] == ["5a: 05 0b ff ff", "5a: 07 00 64", "5a: 05 0b ff ff", "5a: 07 00 00"]


async def test_no_control_endpoint_closes_session() -> None:
    """A peripheral without a control endpoint fails before writing any frames."""
    ble = ScriptedTransport(realtime=False, characteristics={DFU_CHAR_UUID: ("notify",)})
    with pytest.raises(CharacteristicMissingError, match="Write characteristic missing"):
        await _light(ble).query_status()
    assert ble.writes == []
    assert [client.is_connected for client in ble.clients] == [False]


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


@pytest.mark.parametrize("operation", ["unsubscribe", "disconnect"])
@pytest.mark.parametrize("error", [TimeoutError, EOFError])
async def test_retry_survives_teardown_failure(operation: str, error: type[Exception]) -> None:
    """A teardown error cannot mask the retryable write failure or block a new session."""
    ble = TeardownFailureTransport(operation, error)
    light = _light(ble)

    def fail_once(_frame: bytes) -> list[bytes]:
        if ble.connections == 1:
            raise BleakError("write failed")
        return []

    ble.expect(90, 4, [1], respond=fail_once)
    try:
        await light.query_status()
        assert ble.connections == 2
        assert ble.is_connected
    finally:
        await light.disconnect()


@pytest.mark.parametrize("explicit_disconnect", [False, True])
async def test_idle_disconnect_survives_gc_and_races_explicit_disconnect(explicit_disconnect: bool) -> None:
    """Idle cleanup finishes across GC and an optional simultaneous explicit disconnect."""
    ble = ScriptedTransport(realtime=False, idle_disconnect_delay=0.01)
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
        assert ble.connections == 2
        assert [client.is_connected for client in ble.clients] == [False, True]
    finally:
        hold.release.set()
        await light.disconnect()


async def test_cancelled_idle_disconnect_finishes_cleanup_before_reconnect() -> None:
    """A command racing idle teardown cannot leave the retired client connected."""
    ble = ScriptedTransport(realtime=False, idle_disconnect_delay=0.01)
    light = _light(ble)
    await light.query_status()
    hold = ble.pause("disconnect")
    await asyncio.wait_for(hold.wait(), 5)
    query = asyncio.create_task(light.query_status())
    try:
        await asyncio.sleep(0)
        assert not query.done()
        hold.release.set()
        await asyncio.wait_for(query, 5)
        assert [client.is_connected for client in ble.clients] == [False, True]
    finally:
        hold.release.set()
        await light.disconnect()


async def test_unexpected_write_error_closes_reused_connection() -> None:
    """An ordinary application error must not strand a reused BLE connection."""
    ble = ScriptedTransport(realtime=False)
    light = _light(ble)
    await light.query_status()

    def fail(_frame: bytes) -> list[bytes]:
        raise ValueError("peripheral failure")

    ble.expect(90, 7, respond=fail)
    with pytest.raises(ValueError, match="peripheral failure"):
        await light.set_brightness(20)
    assert not ble.is_connected
    assert not ble.clients[-1].is_connected


async def test_connection_prelude_has_default_interframe_gap() -> None:
    """The first batch frame follows the prelude by the normal BLE pacing interval."""
    ble = ScriptedTransport(realtime=True)
    light = _light(ble)
    times: dict[str, float] = {}

    def record_prelude(_frame: bytes) -> list[bytes]:
        times["prelude"] = time.monotonic()
        return []

    def record_command(_frame: bytes) -> list[bytes]:
        times["command"] = time.monotonic()
        return []

    ble.expect(90, 9, respond=record_prelude)
    ble.expect(90, 5, respond=record_command)
    try:
        await light.set_brightness(20)
        assert times["command"] - times["prelude"] >= 0.025
    finally:
        await light.disconnect()


async def test_retry_reconnects_and_resends_prelude() -> None:
    """Idempotent status can recover from an error during the connection prelude."""
    ble = ScriptedTransport(realtime=False)
    light = _light(ble)

    def reply(_frame: bytes) -> list[bytes]:
        if ble.connections == 1:
            raise BleakError("transient failure")
        return [] if light.last_runtime_notification else [RUNTIME_FRAME]

    ble.expect(90, 4, [1], respond=reply)
    await light.query_status()
    await light.disconnect()

    assert ble.connections == 2
    assert [client.is_connected for client in ble.clients] == [False, False]
    assert [frame[5] for frame in ble.writes] == [4, 4, 9, 4]
    assert light.last_runtime_notification == RuntimeNotification(27, 511, RUNTIME_FRAME)


@pytest.mark.parametrize("stage", ["subscribe", "unsubscribe", "disconnect"])
async def test_cancellation_cannot_orphan_a_connection(stage: str) -> None:
    """Cancel at a pending BLE setup or teardown operation, then reconnect."""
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

    assert [client.is_connected for client in ble.clients] == [False]
    await light.query_status()
    assert ble.connections == 2
    await light.disconnect()


async def test_fan_auto_then_manual_speed() -> None:
    """The VIVID III changes mode in the same connection and clamps manual speed."""
    ble = ScriptedTransport(name="DYVVD3-test", realtime=False)
    light = _light(ble)
    assert not light.fan_auto
    await light.set_fan_auto()
    assert light.fan_auto
    await light.set_fan_speed(10)
    assert not light.fan_auto
    await light.disconnect()

    assert ble.connections == 1
    assert _trace(ble)[2:] == ["5a: 05 11 ff ff", "5a: 0f 19"]


@pytest.mark.parametrize(
    ("method", "state", "on", "off"),
    [("set_temp_protect", "temp_protect", 0x30, 0x31), ("set_bluetooth_led", "bluetooth_led", 0x33, 0x32)],
)
async def test_vivid_switch_polarity_and_failed_write_state(method: str, state: str, on: int, off: int) -> None:
    """Both switches encode their own polarity and only commit successful writes."""
    ble = ScriptedTransport(name="DYVVD3-test", realtime=False)
    light = _light(ble)
    switch = getattr(light, method)
    await switch(True)
    assert getattr(light, state) is True
    await switch(False)
    assert getattr(light, state) is False
    assert _trace(ble)[2:] == [f"5a: 05 {on:02x} ff ff", f"5a: 05 {off:02x} ff ff"]
    ble.expect(90, 5, [on, 255, 255], fail=True)
    with pytest.raises(BleakError, match="scripted write failure"):
        await switch(True)
    assert getattr(light, state) is False
    assert _trace(ble).count(f"5a: 05 {on:02x} ff ff") == 4
    assert not ble.is_connected


async def test_auto_mode_syncs_supplied_local_clock_before_switch() -> None:
    """The command uses the caller's wall clock, not time at the BLE peripheral."""
    ble = ScriptedTransport(name="DYNW60-test", realtime=False)
    light = _light(ble)
    await light.enable_auto_mode(datetime(2026, 6, 16, 20, 30, 45))
    await light.disconnect()
    assert _trace(ble)[2:] == ["5a: 09 1a 06 02 14 1e 2d", "5a: 05 12 ff ff"]


@pytest.mark.parametrize("mode_frame", [False, True], ids=["during-clock-sync", "during-mode-write"])
async def test_cancelled_auto_command_reports_uncertainty_only_after_mode_submission(mode_frame: bool) -> None:
    """Cancelling clock sync cannot change mode, but cancelling a submitted mode write can."""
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


async def test_pump_doses_then_queries_counters_in_order() -> None:
    """Pump auth, dosing, and counter refresh traverse one session."""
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
        "a5: 1b 01 00 02 00 14",
        "a5: 04 04",
        "a5: 04 05",
        "5a: 04 01",
    ]
    assert pump.last_dosing_totals_notification == DosingTotalsNotification((105500, 0), totals)
    ids = [int.from_bytes(frame[3:5]) for frame in ble.writes[2:5]]
    assert ids == list(range(ids[0], ids[0] + 3))


@pytest.mark.parametrize("timed_calibration", [False, True], ids=["manual-dose", "timed-calibration"])
async def test_pump_never_replays_an_ambiguous_run(timed_calibration: bool) -> None:
    """The write may have reached the peripheral before it reported an error."""
    ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    pump = _pump(ble)
    mode, params = (22, [1, 5]) if timed_calibration else (27, [1])
    ble.expect(165, mode, params, fail=True)
    with pytest.raises(BleakError, match="scripted write failure"):
        if timed_calibration:
            await pump.calibrate_channel(1, seconds=5)
        else:
            await pump.dose_ml(1, 2.0)
    assert ble.connections == 1
    assert sum(frame[0] == 165 and frame[5] == mode for frame in ble.writes) == 1
    assert not ble.is_connected


async def test_recording_calibration_volume_can_retry() -> None:
    """A calibration setting, unlike a pump run, is safe to repeat."""
    ble = ScriptedTransport(name="DYDOSE-test", realtime=False)

    def reply(_frame: bytes) -> list[bytes]:
        if ble.connections == 1:
            raise BleakError("transient failure")
        return []

    ble.expect(165, 22, [0, 255], respond=reply)
    pump = _pump(ble)
    await pump.calibrate_channel(0, volume_ml=4.05)
    await pump.disconnect()
    assert ble.connections == 2
    assert _trace(ble).count("a5: 16 00 ff 04 05") == 2


async def test_pump_program_weekdays_require_daily_volume(legacy_pump) -> None:
    """No weekday mask is silently dropped; a valid mask reaches the wire."""
    ble, pump = legacy_pump
    points = [DosingWorkPoint(8, 0, volume_ml=1.0)]
    with pytest.raises(ValueError, match="daily volume"):
        await pump.program_channel(0, active=True, frequency=64, mode=DosingMode.TIMER, points=points)
    assert not ble.writes
    assert ble.connections == 0
    ble.expect(165, 4, [5], respond=[dydose_daily_frame()])
    first_setting = await pump.program_channel(
        0, active=True, frequency=64, dose_per_day_ml=1.0, mode=DosingMode.TIMER, points=points
    )
    assert first_setting is True
    assert _trace(ble)[2:] == ["a5: 04 05", "a5: 20 00 00 01", "a5: 1b 00 40 01 00 00 0a", "a5: 15 00 03 08 00 00 0a"]


@pytest.mark.parametrize(
    "reply",
    [[], [dydose_daily_frame()[:8]], [dydose_daily_frame()[:-1] + b"\x00"]],
    ids=["no-reply", "truncated-zero", "bad-checksum"],
)
async def test_legacy_programming_keeps_cached_counter_without_a_valid_update(legacy_pump, reply: list[bytes]) -> None:
    """Missing or malformed readback leaves the last valid nonzero counter in the model."""
    ble, pump = legacy_pump
    replies = iter([[DYDOSE_CAPTURED_DAILY], reply])
    ble.expect(165, 4, [5], respond=lambda _frame: next(replies))
    await pump.query_dosed_today()
    assert await pump.program_channel(0, active=True, dose_per_day_ml=1.0) is False
    assert _trace(ble)[2:] == ["a5: 04 05", "a5: 04 05", "a5: 1b 00 7f 01 01 00 0a"]


@pytest.mark.parametrize("latest", [0, 5])
async def test_legacy_programming_uses_latest_valid_counter(legacy_pump, latest: int) -> None:
    """The app uses the current model, not consensus across replies."""
    ble, pump = legacy_pump
    ble.expect(165, 4, [5], respond=[dydose_daily_frame(5 - latest), dydose_daily_frame(latest)])
    assert await pump.program_channel(0, active=True, dose_per_day_ml=1.0) is (latest == 0)
    assert ble.writes[-1][9] == int(latest != 0)


async def test_programming_can_use_the_latest_poll_when_its_own_query_has_no_reply(legacy_pump) -> None:
    """Use a concurrent poll's counter, then assign IDs in programming wire order."""
    ble, pump = legacy_pump
    await pump.query_dosed_totals()
    replies = iter([[DYDOSE_CAPTURED_DAILY], []])
    ble.expect(165, 4, [5], respond=lambda _frame: next(replies))
    hold = ble.pause("write", mode=4)
    poll = asyncio.create_task(pump.query_dosed_today())
    await hold.wait()
    settings = {"mode": DosingMode.TIMER, "points": [DosingWorkPoint(8, 0, volume_ml=1)]}
    program = asyncio.create_task(pump.program_channel(0, active=True, dose_per_day_ml=1.0, **settings))
    await asyncio.sleep(0)
    hold.release.set()
    await poll
    assert await program is False
    assert _trace(ble)[2:5] == ["a5: 04 04", "a5: 04 05", "a5: 04 05"]
    assert _trace(ble)[-3:] == ["a5: 20 00 00 01", "a5: 1b 00 7f 01 01 00 0a", "a5: 15 00 03 08 00 00 0a"]
    ids = [int.from_bytes(frame[3:5]) for frame in ble.writes[-4:]]
    assert ids == list(range(ids[0], ids[0] + 4))  # Query, then state, daily settings and slots.


async def test_multiframe_dosing_schedule_uses_unique_wire_ids() -> None:
    """Every transmitted schedule batch gets its own sequential message ID."""
    ble = ScriptedTransport(name="DYTDOS-test", realtime=False)
    pump = _pump(ble)
    points = [DosingWorkPoint(hour, 0, volume_ml=1) for hour in range(14)]
    try:
        await pump.set_schedule(0, DosingMode.TIMER, points)
        frames = [frame for frame in ble.writes if frame[0] == 165 and frame[5] == 21]
        assert len(frames) == 2
        ids = [int.from_bytes(frame[3:5]) for frame in frames]
        assert ids[1] == ids[0] + 1
    finally:
        await pump.disconnect()


async def test_generic_programming_refreshes_the_channel_cache_like_the_app() -> None:
    """Accept counter pairs without an envelope check, retaining unreported channels."""
    ble = ScriptedTransport(name="DYTDOS-test", realtime=False)
    pump = _pump(ble)
    header = bytes.fromhex("5b 10 16 00 01 22")
    # No reply; two populated counters; only channel 1 refreshed; then no reply again.
    replies = iter([[], [header + b"\x00\x05\x00\x06"], [header + b"\x00\x00"], []])
    ble.expect(165, 4, [5], respond=lambda _frame: next(replies))
    for channel, expected in [(0, True), (1, False), (1, False), (0, True)]:
        assert await pump.program_channel(channel, active=True, dose_per_day_ml=1.0) is expected
    assert _trace(ble)[2::3] == ["a5: 04 05"] * 4
    assert [frame[9] for frame in ble.writes[4::3]] == [0, 1, 1, 0]
    await pump.disconnect()


async def test_daily_only_setter_uses_readback_and_preserves_the_null_volume_sentinel(legacy_pump) -> None:
    """The low-level setter follows the same flag policy without touching the schedule."""
    ble, pump = legacy_pump
    replies = iter([[], [DYDOSE_CAPTURED_DAILY]])
    ble.expect(165, 4, [5], respond=lambda _frame: next(replies))
    await pump.apply_dosing_settings(0, 1.0)
    await pump.apply_dosing_settings(0, 1.0)
    await pump.apply_dosing_settings(0, None, is_first_setting=True)
    assert _trace(ble)[2:] == [
        "a5: 04 05",
        "a5: 1b 00 7f 01 00 00 0a",  # Default zero before any reply.
        "a5: 04 05",
        "a5: 1b 00 7f 01 01 00 0a",  # A valid report replaces the default.
        "a5: 1b 00 7f 01 00 ff ff",  # Explicit flag skips the query.
    ]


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


async def test_programming_can_use_a_daily_frame_received_at_connection_setup(legacy_pump) -> None:
    """Valid telemetry updates the cache even before the programming query is sent."""
    ble, pump = legacy_pump
    ble.expect(90, 4, [1], respond=[DYDOSE_CAPTURED_DAILY])
    assert await pump.program_channel(0, active=True, dose_per_day_ml=1.0) is False
    assert [frame[5] for frame in ble.writes] == [4, 9, 4, 27]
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
    dose = asyncio.create_task(pump.dose_ml(0, 0.2))
    await asyncio.sleep(0)
    hold.release.set()
    assert await program is True
    await dose
    assert [frame[5] for frame in ble.writes[3:]] == [4, 27, 4, 4, 27]
    assert ble.writes[4][8:10] == b"\x01\x00"  # Daily settings clear the inhibit before the extra dose.
    assert ble.writes[-1][8] == 2


async def test_programming_stops_when_the_query_cannot_be_sent(legacy_pump) -> None:
    """No telemetry reply is fine, but a failed BLE query must not start programming."""
    ble, pump = legacy_pump
    ble.expect(165, 4, [5], fail=True)
    with pytest.raises(BleakError, match="scripted write failure"):
        await pump.program_channel(0, active=True, dose_per_day_ml=1.0)
    assert [frame[5] for frame in ble.writes if frame[0] == 165] == [4, 4, 4]


async def test_cancelled_programming_query_releases_the_mutation_lock(legacy_pump) -> None:
    """Cancellation prevents the write but does not stop a later programming operation."""
    ble, pump = legacy_pump
    await pump.query_dosed_totals()
    hold = ble.pause("write", mode=4)
    task = asyncio.create_task(pump.program_channel(0, active=True, dose_per_day_ml=1.0))
    await hold.wait()
    ble.notify(DYDOSE_CAPTURED_DAILY)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert await asyncio.wait_for(pump.program_channel(0, active=True, dose_per_day_ml=1.0), 5) is False
    assert [frame[5] for frame in ble.writes if frame[0] == 165] == [4, 4, 4, 27]


async def test_reconnect_after_readback_refuses_to_program_until_reread(legacy_pump) -> None:
    """Do not submit any program frames using a reply from the prior connection."""
    ble, pump = legacy_pump
    await pump.query_dosed_totals()
    replies = iter([[dydose_daily_frame()], [DYDOSE_CAPTURED_DAILY]])
    ble.expect(165, 4, [5], respond=lambda _frame: next(replies))
    hold = ble.pause("write", mode=4)
    program = asyncio.create_task(pump.program_channel(0, active=True, dose_per_day_ml=1.0))
    await hold.wait()
    disconnect = asyncio.create_task(pump.disconnect())
    await asyncio.sleep(0)
    hold.release.set()
    await disconnect
    with pytest.raises(BleakError, match="reconnected after querying today's counter"):
        await program
    assert [frame[5] for frame in ble.writes if frame[0] == 165] == [4, 4]
    assert await pump.program_channel(0, active=True, dose_per_day_ml=1.0) is False
    assert _trace(ble)[-2:] == ["a5: 04 05", "a5: 1b 00 7f 01 01 00 0a"]


@pytest.mark.parametrize("error_type", [BleakError, TimeoutError, EOFError, BrokenPipeError])
async def test_partial_program_write_is_not_replayed(legacy_pump, error_type: type[Exception]) -> None:
    """Report an ambiguous partial write instead of replaying the batch."""
    ble, pump = legacy_pump
    ble.expect(165, 4, [5], respond=[dydose_daily_frame()])

    def fail(_frame: bytes) -> list[bytes]:
        raise error_type("scripted delivery failure")

    ble.expect(165, 27, respond=fail)
    with pytest.raises(BleakError, match="may be partially programmed"):
        await pump.program_channel(
            0, active=True, dose_per_day_ml=1.0, mode=DosingMode.TIMER, points=[DosingWorkPoint(8, 0, volume_ml=1)]
        )
    assert _trace(ble)[2:] == ["a5: 04 05", "a5: 20 00 00 01", "a5: 1b 00 7f 01 00 00 0a"]
    assert ble.connections == 1
    assert not ble.is_connected


async def test_cancelling_a_submitted_program_preserves_cancellation_and_warns(
    legacy_pump, caplog: pytest.LogCaptureFixture
) -> None:
    """An interrupted batch may already have cleared the slots; log the ambiguity."""
    ble, pump = legacy_pump
    ble.expect(165, 4, [5], respond=[dydose_daily_frame()])
    hold = ble.pause("write", mode=27)
    task = asyncio.create_task(
        pump.program_channel(
            0, active=True, dose_per_day_ml=1.0, mode=DosingMode.TIMER, points=[DosingWorkPoint(8, 0, volume_ml=1)]
        )
    )
    await hold.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert "Pump channel may be partially programmed" in caplog.text
    assert _trace(ble)[2:] == ["a5: 04 05", "a5: 20 00 00 01", "a5: 1b 00 7f 01 00 00 0a"]
    assert not ble.is_connected


async def test_invalid_programming_does_not_query_or_clear_slots(legacy_pump) -> None:
    """Validate settings and slots before communicating with the device."""
    ble, pump = legacy_pump
    with pytest.raises(ValueError, match="valid wall-clock time"):
        await pump.program_channel(
            0, active=True, dose_per_day_ml=1.0, mode=DosingMode.TIMER, points=[DosingWorkPoint(25, 0, volume_ml=1)]
        )
    with pytest.raises(ValueError, match="Frequency must be"):
        await pump.program_channel(0, active=True, dose_per_day_ml=1.0, frequency=256)
    assert not ble.writes


@pytest.mark.parametrize("name", ["DYDOSE-test", "DYDOSED-test"])
async def test_legacy_pump_uses_app_clock_and_correct_dose_subtypes(name: str) -> None:
    """Real legacy driver writes Monday-first time and distinguishes extra/test doses."""
    ble = ScriptedTransport(name=name, realtime=False)
    pump = ChihirosDosingPump(
        ScriptedBLEDevice(ble.name, ble.address), transport=ble, clock=lambda: datetime(2026, 11, 23, 7, 59)
    )
    await pump.dose_ml(0, 2.5)
    await pump.dose_ml(0, 4.0, extra=False)
    await pump.disconnect()
    trace = _trace(ble)
    assert trace[1] == "5a: 09 1a 0b 01 07 3b 00"  # My Chihiros uses weekday 1 for Monday.
    assert [line for line in trace if line.startswith("a5: 1b")] == [
        "a5: 1b 00 00 02 00 19",
        "a5: 1b 00 00 00 00 28",
    ]


async def test_legacy_pump_protects_other_channels_and_rejects_unrepresentable_schedules() -> None:
    """Errors are local; an invalid replacement never clears the existing schedule."""
    ble = ScriptedTransport(name="DYDOSE-test", realtime=False)
    pump = ChihirosDosingPump(ScriptedBLEDevice(ble.name, ble.address), DOSING_PUMP, transport=ble)
    with pytest.raises(ValueError, match="between 0 and 3"):
        await pump.reset_total_dosed(4)  # Without this guard, selector 25 resets channel 1.
    with pytest.raises(ValueError, match="between 0 and 3"):
        await pump.reset_channel(4)
    with pytest.raises(ValueError, match="without reprogramming"):
        await pump.set_channel_active(0)
    with pytest.raises(ValueError, match="5-second"):
        await pump.calibrate_channel(0, seconds=10)
    with pytest.raises(ValueError, match="at most 24"):
        await pump.set_schedule(0, DosingMode.TIMER, [DosingWorkPoint(8, i, volume_ml=1) for i in range(25)])
    with pytest.raises(ValueError, match="same day"):
        await pump.set_schedule(0, DosingMode.FREE, [DosingWorkPoint(23, 0, duration_minutes=120)])
    with pytest.raises(ValueError, match="distinct dose minutes"):
        window = DosingWorkPoint(8, 0, duration_minutes=120)
        await pump.set_schedule(0, DosingMode.FREE, [window, window])
    assert not ble.writes
    await pump.set_schedule(0, DosingMode.TIMER, [DosingWorkPoint(8, 0, volume_ml=1)])
    await pump.program_channel(0, active=True, dose_per_day_ml=1.5, is_first_setting=False)
    await pump.disconnect()
    assert _trace(ble)[2:] == ["a5: 20 00 00 01", "a5: 15 00 03 08 00 00 0a", "a5: 1b 00 7f 01 01 00 0f"]


async def test_standalone_stirrer_schedule_rejects_the_pump_flag_override() -> None:
    """Standalone scheduling cannot send a flag reserved for explicit or mirrored pump writes."""
    ble = ScriptedTransport(name="DYMIXR-test", realtime=False)
    stirrer = ChihirosMagStirrer(ScriptedBLEDevice(ble.name, ble.address), MAG_STIRRER, transport=ble)
    with pytest.raises(ValueError, match="Standalone stirrer schedules require first_setting: true"):
        await stirrer.set_stir_schedule(0, [DosingWorkPoint(8, 0, volume_ml=1)], is_first_setting=False)
    assert not ble.writes


async def test_stirrer_status_does_not_contact_peripheral() -> None:
    """Unlike a pump, a stirrer does not expose a counter status query."""
    ble = ScriptedTransport(name="DYMIXR-test", realtime=False)
    stirrer = ChihirosMagStirrer(ScriptedBLEDevice(ble.name, ble.address), MAG_STIRRER, transport=ble)
    await stirrer.query_status()
    assert ble.connections == 0
    assert ble.writes == []


async def test_scene_remove_writes_schedule_key_and_inactive_levels() -> None:
    """Removing a period keeps its time, ramp and weekday selection on the wire."""
    ble = ScriptedTransport(name="DYNW60-test", realtime=False)
    light = _light(ble)
    await light.remove_setting(datetime(2026, 1, 1, 2, 30), datetime(2026, 1, 1, 5, 10), 10, [WeekdaySelect.monday])
    await light.disconnect()
    assert _trace(ble)[-1] == "a5: 19 02 1e 05 0a 0a 40 ff ff ff ff ff ff ff ff"
