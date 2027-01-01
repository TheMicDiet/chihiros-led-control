"""Home Assistant integration journeys for magnetic stirrers and master-pump linking."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from bleak.exc import BleakError  # noqa: E402
from dosing_frames import dydose_daily_frame  # noqa: E402
from ha_harness import (  # noqa: E402
    DOMAIN,
    PUMP,
    STIRRER,
    _add_device,
    _call,
    _entity,
    _payloads,
    _pump,
    _pump_store,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.auth.const import GROUP_ID_USER  # noqa: E402
from homeassistant.config_entries import SOURCE_USER  # noqa: E402
from homeassistant.const import CONF_ADDRESS  # noqa: E402
from homeassistant.core import Context, HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_linked_stirrer_mirrors_program_and_verbatim_dose(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Link replays stored programming, then forwards an actual manual-run frame unchanged."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    stir = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    schedule = {"address": PUMP, "channel": 2, "mode": "timer", "points": [{"start": "08:30", "ml": 2.5}]}
    await _call(
        ha, DOMAIN, "set_dosing_schedule", active=True, compensate=False, **schedule, daily_ml=2.5, weekdays=["monday"]
    )
    assert _payloads(stirrer, 21) == []
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert stir.data["master_address"] == PUMP
    assert _payloads(stirrer, 21) == _payloads(pump, 21) == ["01 03 08 1e 00 19"]
    assert _payloads(pump, 27) == ["01 40 01 01 00 19"]  # Monday; pump reported today's dose.
    assert _payloads(stirrer, 27) == ["01 40 01 00 00 19"]  # Full replay uses ISO Monday and flag 0.
    assert _payloads(stirrer, 5) == ["19 ff ff"]  # Uncovered channel cannot retain a standalone timer.

    stirrer.expect(165, 27, [1], fail=True)
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=2, ml=3.5)
    assert [frame for frame in stirrer.writes if frame[5] == 27][-1] == pump.writes[-1]
    assert _payloads(stirrer, 27).count("01 00 00 00 23") == 1  # No replay after losing the slave's ACK.
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert "master_address" not in stir.data
    before = list(stirrer.writes)
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=2, ml=3.5)
    assert stirrer.writes == before


@pytest.mark.parametrize("pump_name", ["DYDOSE-test", "DYTDOS-test"])
@pytest.mark.parametrize(
    "record",
    [
        {"active": None, "compensate": False},
        {"active": False, "compensate": None},
        {"active": False, "compensate": False, "programming_uncertain": True},
    ],
)
async def test_stirrer_replay_rejects_unknown_records_before_any_write(
    ha: HomeAssistant, proxy: PeripheralProxy, pump_name: str, record: dict
) -> None:
    """A later incomplete channel blocks the entire replay, including earlier resets."""
    proxy.advertise(PUMP, pump_name, ScriptedResponder())
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _pump_store(ha, "programming").async_save({"channels": {"1": record}})
    await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    before = list(stirrer.writes)
    with pytest.raises(ServiceValidationError, match="unknown|uncertain"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert stirrer.writes == before
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    with pytest.raises(ServiceValidationError, match="unknown|uncertain"):
        await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    assert stirrer.writes == before


async def test_stirrer_explicit_replay_requires_admin(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An authenticated non-admin cannot reprogram the linked stirrer."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=False, compensate=True)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    await ha.auth.async_create_user("owner")
    user = await ha.auth.async_create_user("controller", group_ids=[GROUP_ID_USER])
    before = list(stirrer.writes)
    with pytest.raises(Unauthorized):
        await ha.services.async_call(
            DOMAIN, "mirror_stirrer", {"address": STIRRER}, blocking=True, context=Context(user_id=user.id)
        )
    assert stirrer.writes == before
    await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    assert _payloads(stirrer, 32) == ["00 01 00", "01 00 00"]


async def test_stirrer_replay_ignores_records_beyond_master_count(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reducing the master count leaves old records but does not replay their timers."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    entry = await _add_device(ha, PUMP, pump_count=4)
    await _add_device(ha, STIRRER, stirrer_channel_count=4)
    for channel in (2, 3):
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            address=PUMP,
            channel=channel,
            active=True,
            compensate=True,
            mode="timer",
            points=[{"start": "08:30", "ml": 2.5}],
            daily_ml=2.5,
            first_setting=True,
        )
    ha.config_entries.async_update_entry(entry, options={"pump_count": 2})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert _payloads(stirrer, 21) == ["01 03 08 1e 00 19"]
    assert _payloads(stirrer, 5) == ["19 ff ff", "1b ff ff", "1c ff ff"]


async def test_stirrer_channel_reset_broadcast_respects_mapping(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An out-of-range channel reset must stay on the pump."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=4)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    await _call(ha, DOMAIN, "reset_dosing_channel", address=PUMP, channel=2)
    assert _payloads(stirrer, 5)[-1] == "1a ff ff"
    before = list(stirrer.writes)
    await _call(ha, DOMAIN, "reset_dosing_channel", address=PUMP, channel=3)
    assert stirrer.writes == before


async def test_stirrer_links_unprogrammed_pump_but_explicit_sync_reports_missing_program(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Linking an empty master succeeds without pretending a manual replay succeeded."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=0, speed=20)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        address=STIRRER,
        channel=1,
        points=[{"start": "07:00", "seconds": 5}],
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, delay=True)
    assert entry.data["master_address"] == PUMP
    assert _payloads(stirrer, 5)[-2:] == ["19 ff ff", "1a ff ff"]
    assert _payloads(stirrer, 32)[-2:] == ["00 00 00", "01 00 00"]
    assert _payloads(stirrer, 31)[-1] == "01"
    with pytest.raises(HomeAssistantError, match="No channel programming recorded"):
        await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert _payloads(stirrer, 21)[-1] == "00 03 07 00 00 1e"


async def test_stirrer_unlink_restores_standalone_and_rejects_linked_writes(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A master owns slots until unlink restores the saved standalone program."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    standalone = {"address": STIRRER, "channel": 1, "points": [{"start": "07:00", "seconds": 5}]}
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=0, speed=20)
    await _call(ha, DOMAIN, "set_stir_schedule", **standalone, weekdays=["monday"])
    for channel in (1, 2):
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            active=True,
            compensate=False,
            address=PUMP,
            channel=channel,
            mode="timer",
            points=[{"start": "08:30", "ml": 2.5}],
            daily_ml=2.5,
            weekdays=["monday"],
        )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    before = list(stirrer.writes)
    with pytest.raises(HomeAssistantError, match="linked to a master pump"):
        await _call(ha, DOMAIN, "set_stir_schedule", **standalone)
    assert stirrer.writes == before

    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert "master_address" not in entry.data
    assert _payloads(stirrer, 21)[-1] == "00 03 07 00 00 1e"
    assert _payloads(stirrer, 5)[-1] == "1a ff ff"
    assert _payloads(stirrer, 32)[-1] == "01 00 00"
    before = list(stirrer.writes)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert stirrer.writes == before


async def test_stirrer_unlink_serializes_inflight_pump_mirroring(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A pump update waiting behind unlink cannot overwrite restored standalone slots."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=0, speed=20)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        address=STIRRER,
        channel=1,
        points=[{"start": "07:00", "seconds": 5}],
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    pump_written = asyncio.Event()

    def mark_pump_write(_frame: bytes) -> list[bytes]:
        pump_written.set()
        return []

    pump.expect(165, 21, [0], respond=mark_pump_write)
    pause = proxy.pause_write(STIRRER, 32)
    unlink = asyncio.create_task(
        ha.services.async_call(DOMAIN, "set_stirrer_master", {"address": STIRRER}, blocking=True)
    )
    update = None
    try:
        await pause.wait(timeout=2)
        update = asyncio.create_task(
            ha.services.async_call(
                DOMAIN,
                "set_dosing_schedule",
                {
                    "active": True,
                    "compensate": False,
                    "address": PUMP,
                    "channel": 1,
                    "mode": "timer",
                    "points": [{"start": "08:30", "ml": 2.5}],
                    "daily_ml": 2.5,
                    "first_setting": True,
                },
                blocking=True,
            )
        )
        await asyncio.wait_for(pump_written.wait(), timeout=2)
    except BaseException:
        pause.release.set()
        unlink.cancel()
        if update is not None:
            update.cancel()
        await asyncio.gather(unlink, *([update] if update is not None else []), return_exceptions=True)
        raise
    finally:
        pause.release.set()
    await asyncio.gather(unlink, update)
    assert "master_address" not in entry.data
    assert _payloads(stirrer, 21)[-1] == "00 03 07 00 00 1e"
    assert "00 03 08 1e 00 19" not in _payloads(stirrer, 21)


async def test_stirrer_options_unlink_restores_old_channel_count(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reducing the mapped count while unlinking clears previously mirrored channels."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=0, speed=20)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        address=STIRRER,
        channel=1,
        points=[{"start": "07:00", "seconds": 5}],
        active=False,
    )
    for channel in (2, 3):
        await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=channel, pre_seconds=0, speed=20)
        await _call(
            ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=channel, points=[{"start": "07:00", "seconds": 5}]
        )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    stirrer.writes.clear()
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done()
    assert "master_address" not in entry.data
    assert entry.options["stirrer_channel_count"] == 2
    assert _payloads(stirrer, 5) == ["19 ff ff", "1b ff ff", "1c ff ff"]
    assert _payloads(stirrer, 27) == ["00 7f 01 00 00 00", "01 7f 01 00 00 00"]
    assert _payloads(stirrer, 21) == ["01 03 07 00 00 1e"]
    assert _payloads(stirrer, 32)[-2:] == ["02 00 00", "03 00 00"]


async def test_stirrer_unlink_failure_keeps_link_for_retry(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Do not declare an unlink successful when restoring the device fails."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    failing = True

    def reply(_frame: bytes) -> list[bytes]:
        if failing:
            raise BleakError("stirrer unavailable")
        return []

    stirrer.expect(165, 32, [0], respond=reply)
    with pytest.raises(HomeAssistantError, match="master recovery failed"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert entry.data["master_address"] == PUMP
    failing = False
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert "master_address" not in entry.data


async def test_stirrer_unlink_recovers_valid_channel_despite_uncertain_master_record(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An uncertain touched channel must not prevent recovery of a valid one."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=0, speed=20)
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=1, points=[{"start": "07:00", "seconds": 5}])
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        address=PUMP,
        channel=1,
        active=True,
        compensate=False,
        mode="timer",
        points=[{"start": "08:30", "ml": 2.5}],
        daily_ml=2.5,
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    await ha.data[DOMAIN][pump_entry.entry_id].dosing_programming.async_record(1, {"programming_uncertain": True})

    def fail(_frame: bytes) -> list[bytes]:
        raise BleakError("restore failed")

    stirrer.expect(165, 32, [1], respond=fail)
    with pytest.raises(HomeAssistantError, match="uncertain programming"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert entry.data["master_address"] == PUMP
    assert _payloads(stirrer, 21)[-2:] == ["00 03 07 00 00 1e", "00 03 08 1e 00 19"]


async def _assert_stirrer_count_serializes(
    ha: HomeAssistant, proxy: PeripheralProxy, pump_addr: str, stirrer_addr: str, old_count: int, new_count: int
) -> None:
    pump = ScriptedResponder()
    pump.expect(165, 4, [4], respond=[bytes.fromhex("5b 10 10 00 01 1e 00 14 00 b8")])
    pump.expect(165, 4, [5], respond=[dydose_daily_frame(first=100, second=27)])
    proxy.advertise(pump_addr, "DYDOSE-test", pump)
    stirrer = ScriptedResponder()
    proxy.advertise(stirrer_addr, "DYMIXR-test", stirrer)
    await _add_device(ha, pump_addr, pump_count=4)
    entry = await _add_device(ha, stirrer_addr, stirrer_channel_count=old_count)
    await _call(ha, DOMAIN, "set_stirrer_master", address=stirrer_addr, master_address=pump_addr, mirror=False)
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    pause = proxy.pause_write(stirrer_addr, 32)
    pump_written = asyncio.Event()
    pump.expect(165, 21, [2], respond=lambda _f: (pump_written.set(), [])[1])
    change = asyncio.create_task(
        options.async_configure(form["flow_id"], {"stirrer_channel_count": str(new_count), "master_address": pump_addr})
    )
    update = None
    try:
        await pause.wait(timeout=2)
        update = asyncio.create_task(
            ha.services.async_call(
                DOMAIN,
                "set_dosing_schedule",
                {
                    "active": True,
                    "compensate": False,
                    "address": pump_addr,
                    "channel": 3,
                    "mode": "timer",
                    "points": [{"start": "08:30", "ml": 2.5}],
                    "daily_ml": 2.5,
                    "first_setting": True,
                },
                blocking=True,
            )
        )
        await asyncio.wait_for(pump_written.wait(), timeout=2)
    finally:
        pause.release.set()
    result, _ = await asyncio.gather(change, update)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    frames = _payloads(stirrer, 21)
    assert ("02 03 08 1e 00 19" in frames) == (new_count == 4)
    assert new_count != 2 or "1b ff ff" in _payloads(stirrer, 5)


async def test_stirrer_options_count_serializes_pump_write(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A concurrent pump update uses the new mapping after the replay finishes."""
    cases = ((PUMP, STIRRER, 2, 4), ("AA:BB:CC:00:00:24", "AA:BB:CC:00:00:2F", 4, 2))
    for pump_addr, stirrer_addr, old_count, new_count in cases:
        await _assert_stirrer_count_serializes(ha, proxy, pump_addr, stirrer_addr, old_count, new_count)


async def test_stirrer_retirement_blocks_all_writes_during_later_cleanup(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A cleaned channel cannot be restarted while the next channel is being retired."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    third = _entity(ha, entry, "switch", "stir_channel_3")
    fourth = _entity(ha, entry, "switch", "stir_channel_4")
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=3, pre_seconds=0, speed=12)
    await _call(ha, "switch", "turn_on", entity_id=third)
    reset = asyncio.Event()
    ble.expect(165, 5, [27], respond=lambda _frame: (reset.set(), [])[1])
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    data = ha.data[DOMAIN][entry.entry_id]
    await data.stirrer_states[3].lock.acquire()
    change = asyncio.create_task(
        options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    )
    queued = None
    try:
        await asyncio.wait_for(reset.wait(), 2)
        queued = asyncio.create_task(_call(ha, "switch", "turn_on", entity_id=fourth))
        await asyncio.sleep(0)
        assert ha.states.is_state(third, "off")
        before = list(ble.writes)
        with pytest.raises(HomeAssistantError, match="2 stir channels"):
            await _call(ha, "switch", "turn_on", entity_id=third)
        with pytest.raises(HomeAssistantError, match="2 stir channels"):
            await _call(
                ha,
                DOMAIN,
                "set_stir_schedule",
                address=STIRRER,
                channel=3,
                points=[{"start": "08:00", "seconds": 5}],
            )
        assert ble.writes == before
    finally:
        data.stirrer_states[3].lock.release()
    result = await change
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert queued is not None
    with pytest.raises(HomeAssistantError, match="2 stir channels"):
        await queued
    assert not any(payload.startswith("ff ff ff ff ff 01") for payload in _payloads(ble, 20))


@pytest.mark.parametrize("failure", ["stop", "reset"])
async def test_stirrer_retirement_failure_publishes_motor_state_and_releases_channel(
    ha: HomeAssistant, proxy: PeripheralProxy, failure: str
) -> None:
    """A failed retirement keeps controls usable and reports the stop outcome."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    switch = _entity(ha, entry, "switch", "stir_channel_3")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    failing = True

    def reply(_frame: bytes) -> list[bytes]:
        if failing:
            raise BleakError("retirement failed")
        return []

    if failure == "stop":
        ble.expect(165, 20, [255, 255, 255, 255, 0], respond=reply)
    else:
        ble.expect(165, 5, [27], respond=reply)
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    assert result["type"] == FlowResultType.FORM
    assert ha.states.is_state(switch, "unknown" if failure == "stop" else "off")
    failing = False
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert ha.states.is_state(switch, "on")


async def test_stirrer_reduction_requires_retired_slot_cleanup(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A rejected replay must leave channel three reachable through reload and a retry."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    pump = await _add_device(ha, PUMP, pump_count=4)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    schedule = {
        "address": PUMP,
        "mode": "timer",
        "points": [{"start": "08:30", "ml": 2.5}],
        "daily_ml": 2.5,
        "first_setting": True,
        "active": True,
        "compensate": False,
    }
    await _call(ha, DOMAIN, "set_dosing_schedule", channel=3, **schedule)
    assert _payloads(stirrer, 21) == ["02 03 08 1e 00 19"]
    await ha.data[DOMAIN][pump.entry_id].dosing_programming.async_record(0, {"programming_uncertain": True})
    options = ha.config_entries.options
    change = {"stirrer_channel_count": "2", "master_address": PUMP}
    form = await options.async_init(entry.entry_id)
    before = list(stirrer.writes)
    result = await options.async_configure(form["flow_id"], change)
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "schedule_error"}
    assert stirrer.writes == before
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_dosing_schedule", channel=3, **schedule)
    assert _payloads(stirrer, 21) == ["02 03 08 1e 00 19"] * 2
    await _call(ha, DOMAIN, "set_dosing_schedule", channel=1, **schedule)
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], change)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert _payloads(stirrer, 5)[-2:] == ["1b ff ff", "1c ff ff"]
    assert _payloads(stirrer, 20)[-2:] == ["ff ff ff ff 00 ff ff ff ff ff", "ff ff ff ff ff 00 ff ff ff ff"]
    assert entry.options["stirrer_channel_count"] == 2


async def test_stirrer_options_unlink_failure_is_retryable(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A partial restore is rolled back to the master before offering a retry."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=0, speed=20)
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=1, points=[{"start": "07:00", "seconds": 5}])
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        active=True,
        compensate=False,
        address=PUMP,
        channel=1,
        mode="timer",
        points=[{"start": "08:30", "ml": 2.5}],
        daily_ml=2.5,
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    fail = True

    def reply(_frame: bytes) -> list[bytes]:
        if fail:
            raise BleakError("restore failed")
        return []

    stirrer.expect(165, 32, [1], respond=reply)
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "schedule_error"
    assert entry.data["master_address"] == PUMP
    assert _payloads(stirrer, 21)[-2:] == ["00 03 07 00 00 1e", "00 03 08 1e 00 19"]
    fail = False
    result = await options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert "master_address" not in entry.data


async def test_stirrer_service_channels_cap_and_empty_master_delay(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Stirrer enforces configured channels, 48-point cap, standalone flag, and empty-master dose delay."""
    _pump(proxy)
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)

    switch = _entity(ha, entry, "switch", "stir_channel_2")
    speed = _entity(ha, entry, "number", "stir_channel_2_speed")
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=2, pre_seconds=0, speed=16)
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert ha.states.is_state(switch, "on") and float(ha.states.get(speed).state) == 16
    assert _payloads(ble, 42) == ["01 00 00 10"]

    points = [{"start": "08:00", "seconds": 5}]
    too_many = [{"start": f"{minute // 60:02d}:{minute % 60:02d}", "seconds": 1} for minute in range(0, 98, 2)]
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="has 2 stir channels configured"):
        await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=3, points=points)
    with pytest.raises(HomeAssistantError, match="Standalone stirrer schedules require first_setting: true"):
        await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, first_setting=False)
    with pytest.raises(vol.Invalid):
        await _call(ha, DOMAIN, "set_stir_schedule", entry_id=entry.entry_id, channel=1, points=too_many)
    assert ble.writes == before
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, weekdays=["monday"])
    assert _payloads(ble, 21) == ["01 03 08 00 00 1e"]
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, weekdays=["monday"])
    assert _payloads(ble, 27) == ["01 40 01 00 00 00"] * 2

    await _call(ha, DOMAIN, "set_dose_delay", address=PUMP, enabled=True)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    assert _payloads(ble, 31) == []
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert _payloads(ble, 31) == ["01"]


async def test_pre_run_preserves_stir_timer_limits(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reject invalid combinations regardless of which setting was written first."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    pre_run = _entity(ha, entry, "number", "stir_channel_1_pre_run")
    schedule = {"entry_id": entry.entry_id, "channel": 1}
    long_run = [{"start": "08:00", "seconds": 990}]
    close_runs = [{"start": "08:00", "seconds": 60}, {"start": "08:03", "seconds": 60}]
    await _call(ha, DOMAIN, "set_stirrer_settings", **schedule, pre_seconds=0, speed=20)
    await _call(ha, DOMAIN, "set_stir_schedule", **schedule, points=long_run)
    await _call(ha, "number", "set_value", entity_id=pre_run, value=9)
    ble.writes.clear()
    with pytest.raises(ServiceValidationError, match="999"):
        await _call(ha, "number", "set_value", entity_id=pre_run, value=20)
    with pytest.raises(HomeAssistantError, match="overlap"):
        await _call(ha, DOMAIN, "set_stir_schedule", **schedule, points=close_runs)
    assert not ble.writes
    assert float(ha.states.get(pre_run).state) == 9

    await _call(ha, "number", "set_value", entity_id=pre_run, value=0)
    await _call(ha, DOMAIN, "set_stir_schedule", **schedule, points=close_runs)
    ble.writes.clear()
    with pytest.raises(ServiceValidationError, match="overlap"):
        await _call(ha, "number", "set_value", entity_id=pre_run, value=1)
    assert not ble.writes
    assert float(ha.states.get(pre_run).state) == 0


async def test_pre_run_preserves_user_disable_and_migrates_integration_disable(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """User-disabled pre-run stays disabled; integration-disabled migrates; options unlink keeps enabled."""
    _pump(proxy)
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    pre_run_1 = _entity(ha, entry, "number", "stir_channel_1_pre_run")
    pre_run_2 = _entity(ha, entry, "number", "stir_channel_2_pre_run")
    registry = er.async_get(ha)
    registry.async_update_entity(pre_run_1, disabled_by=er.RegistryEntryDisabler.USER)
    registry.async_update_entity(pre_run_2, disabled_by=er.RegistryEntryDisabler.INTEGRATION)

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert registry.async_get(pre_run_1).disabled_by == er.RegistryEntryDisabler.USER
    assert registry.async_get(pre_run_2).disabled_by is None

    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    assert registry.async_get(pre_run_1).disabled_by == er.RegistryEntryDisabler.USER
    assert registry.async_get(pre_run_2).disabled_by is None

    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert registry.async_get(pre_run_1).disabled_by == er.RegistryEntryDisabler.USER
    assert registry.async_get(pre_run_2).disabled_by is None


async def test_linked_pre_run_allowed_and_unlink_validates_standalone_timers(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Linked pre-run ignores dormant standalone timers; unlink validates before restoring."""
    _pump(proxy)
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    pre_run = _entity(ha, entry, "number", "stir_channel_1_pre_run")
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=entry.entry_id, channel=1, pre_seconds=0, speed=20)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=entry.entry_id,
        channel=1,
        points=[{"start": "08:00", "seconds": 990}],
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    await _call(ha, "number", "set_value", entity_id=pre_run, value=20)
    assert float(ha.states.get(pre_run).state) == 20

    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="999"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert not ble.writes
    assert entry.data["master_address"] == PUMP

    await _call(ha, "number", "set_value", entity_id=pre_run, value=9)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert "master_address" not in entry.data


async def test_stirrer_settings_require_both_and_keep_all_channel_metadata(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unknown settings never generate defaults; channels are capped at 4 with full metadata."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    flow = ha.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: STIRRER})
    assert result["step_id"] == "stirrer_config"
    with pytest.raises(InvalidData):
        await flow.async_configure(result["flow_id"], {"stirrer_channel_count": 8})
    result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data["stirrer_channel_count"] == 4
    await ha.async_block_till_done()

    options = ha.config_entries.options
    opt_form = await options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await options.async_configure(opt_form["flow_id"], {"stirrer_channel_count": "8"})
    opt_done = await options.async_configure(opt_form["flow_id"], {"stirrer_channel_count": "4"})
    assert opt_done["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["stirrer_channel_count"] == 4
    await ha.async_block_till_done()

    speed = _entity(ha, entry, "number", "stir_channel_4_speed")
    pre_run = _entity(ha, entry, "number", "stir_channel_4_pre_run")
    switch = _entity(ha, entry, "switch", "stir_channel_4")
    assert ha.states.get(speed).state == "unknown"
    assert ha.states.get(pre_run).state == "unknown"
    assert ha.states.get(switch) is not None
    ble.writes.clear()
    for entity in (speed, pre_run):
        with pytest.raises(ServiceValidationError, match="set_stirrer_settings"):
            await _call(ha, "number", "set_value", entity_id=entity, value=5)
    with pytest.raises(vol.Invalid, match="at most 4"):
        await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=entry.entry_id, channel=5, pre_seconds=7, speed=12)
    with pytest.raises(vol.Invalid, match="at most 4"):
        await _call(
            ha,
            DOMAIN,
            "set_stir_schedule",
            entry_id=entry.entry_id,
            channel=5,
            points=[{"start": "08:00", "seconds": 5}],
        )
    assert not ble.writes
    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=entry.entry_id, channel=4, pre_seconds=7, speed=12)
    assert _payloads(ble, 42) == ["03 00 07 0c"]
    assert float(ha.states.get(speed).state) == 12
    assert float(ha.states.get(pre_run).state) == 7
    await _call(ha, "number", "set_value", entity_id=speed, value=8)
    assert _payloads(ble, 42)[-1] == "03 00 07 08"
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=entry.entry_id,
        channel=4,
        points=[{"start": "08:00", "seconds": 5}],
    )
    assert ha.states.get(switch).attributes["saved_stir_schedule"]["points"] == [{"start": "08:00", "seconds": 5}]
    assert ha.states.get(speed).attributes["saved_stir_schedule"]["points"] == [{"start": "08:00", "seconds": 5}]
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert float(ha.states.get(speed).state) == 8
    assert float(ha.states.get(pre_run).state) == 7
    assert not _payloads(ble, 42)


async def test_unknown_pre_run_rejects_schedule_and_unlink_without_writes(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Legacy standalone timers cannot be programmed or restored with an unknown pre-run."""
    _pump(proxy)
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    before = list(ble.writes)
    with pytest.raises(ServiceValidationError, match="set_stirrer_settings"):
        await _call(
            ha,
            DOMAIN,
            "set_stir_schedule",
            address=STIRRER,
            channel=1,
            points=[{"start": "08:00", "seconds": 990}],
        )
    assert ble.writes == before

    programming = ha.data[DOMAIN][entry.entry_id].dosing_programming
    # Channel 1 must not be cleared before channel 2 fails validation.
    await programming.async_record(
        1,
        {
            "active": True,
            "compensate": False,
            "dose_per_day_ml": 0.0,
            "frequency": 127,
            "mode": "timer",
            "points": [{"start_hour": 8, "start_minute": 0, "volume_ml": 3.0, "duration_minutes": 0, "number": 2}],
            "first_setting": True,
        },
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    before = list(ble.writes)
    with pytest.raises(ServiceValidationError, match="set_stirrer_settings"):
        await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert ble.writes == before
    assert entry.data["master_address"] == PUMP


async def test_disabled_pre_run_survives_reload_and_speed_write(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A disabled pre-run entity must not lose the saved pair across reload."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    pre_run = _entity(ha, entry, "number", "stir_channel_1_pre_run")
    speed = _entity(ha, entry, "number", "stir_channel_1_speed")
    registry = er.async_get(ha)
    registry.async_update_entity(pre_run, disabled_by=er.RegistryEntryDisabler.USER)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=7, speed=12)
    assert _payloads(ble, 42)[-1] == "00 00 07 0c"
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert registry.async_get(pre_run).disabled_by == er.RegistryEntryDisabler.USER
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=speed, value=8)
    assert _payloads(ble, 42) == ["00 00 07 08"]


async def test_restored_stirrer_command_does_not_restart_motor(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Changing speed after reload must not start a motor from a stale on state."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    switch = _entity(ha, entry, "switch", "stir_channel_4")
    speed = _entity(ha, entry, "number", "stir_channel_4_speed")
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=4, pre_seconds=3, speed=12)
    await _call(ha, "switch", "turn_on", entity_id=switch)
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(switch, "on")
    await _call(ha, "number", "set_value", entity_id=speed, value=11)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=4, pre_seconds=4, speed=10)
    assert _payloads(ble, 42) == ["03 00 03 0b", "03 00 04 0a"]
    assert not _payloads(ble, 20)


async def test_cancel_before_stirrer_restart_keeps_switch_unknown_on_reload(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Cancellation before the first stop cannot establish that the motor stopped."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    switch = _entity(ha, entry, "switch", "stir_channel_1")
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=3, speed=12)
    await _call(ha, "switch", "turn_on", entity_id=switch)
    ble.writes.clear()
    pause = proxy.pause_write(STIRRER, 20)
    write = asyncio.create_task(
        _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=3, speed=11)
    )
    try:
        await pause.wait(timeout=2)
        write.cancel()
        with pytest.raises(asyncio.CancelledError):
            await write
    finally:
        pause.release.set()
    assert ha.states.is_state(switch, "unknown")
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(switch, "unknown")
    assert not _payloads(ble, 20)
    await _call(ha, "switch", "turn_off", entity_id=switch)
    assert ha.states.is_state(switch, "off")


@pytest.mark.parametrize("interrupted", ["stop", "number", "action", "restart_stop", "restart_start"])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_interrupted_stirrer_command_requires_new_start(
    ha: HomeAssistant, proxy: PeripheralProxy, interrupted: str, cancelled: bool
) -> None:
    """An ambiguous stop or restart cannot authorize a later implicit motor start."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    switch = _entity(ha, entry, "switch", "stir_channel_1")
    speed = _entity(ha, entry, "number", "stir_channel_1_speed")
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=3, speed=12)
    await _call(ha, "switch", "turn_on", entity_id=switch)
    failing = True

    def fail_write(_frame: bytes) -> list[bytes]:
        if failing:
            if cancelled:
                raise asyncio.CancelledError
            raise BleakError("ambiguous write")
        return []

    ble.writes.clear()
    if interrupted.startswith("restart_"):
        ble.expect(165, 20, [255, 255, int(interrupted == "restart_start")], respond=fail_write)
    else:
        ble.expect(165, 20 if interrupted == "stop" else 42, respond=fail_write)
    with pytest.raises(asyncio.CancelledError if cancelled else HomeAssistantError):
        if interrupted == "stop":
            await _call(ha, "switch", "turn_off", entity_id=switch)
        elif interrupted == "number":
            await _call(ha, "number", "set_value", entity_id=speed, value=11)
        else:
            await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=3, speed=11)
    failing = False
    if interrupted != "stop":
        assert ha.states.is_state(switch, "unknown")
        expected = {"restart_stop": [20], "restart_start": [20, 42, 20]}.get(interrupted, [20, 42])
        assert [frame[5] for frame in ble.writes if frame[5] in (20, 42)] == expected
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=speed, value=10)
    await _call(ha, DOMAIN, "set_stirrer_settings", address=STIRRER, channel=1, pre_seconds=3, speed=9)
    assert not _payloads(ble, 20)
    await _call(ha, "switch", "turn_on", entity_id=switch)
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=speed, value=8)
    assert len(_payloads(ble, 20)) == 2


async def test_stirrer_removes_legacy_and_excess_channel_entities(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Upgrade clamps stale 8-channel stirrers to 4 and drops all channel 5–8 entities."""
    _pump(proxy)
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=4)
    registry = er.async_get(ha)
    obsolete = [
        registry.async_get_or_create("switch", DOMAIN, f"{STIRRER}_stir_channel_5", config_entry=entry),
        registry.async_get_or_create("number", DOMAIN, f"{STIRRER}_stir_channel_5_speed", config_entry=entry),
        registry.async_get_or_create("number", DOMAIN, f"{STIRRER}_stir_channel_5_pre_run", config_entry=entry),
        registry.async_get_or_create("text", DOMAIN, f"{STIRRER}_stir_channel_5_name", config_entry=entry),
    ]
    valid = _entity(ha, entry, "switch", "stir_channel_4")
    ha.config_entries.async_update_entry(entry, options={"stirrer_channel_count": 8})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert len(ha.data[DOMAIN][entry.entry_id].stirrer_states) == 4
    assert all(registry.async_get(item.entity_id) is None for item in obsolete)
    assert registry.async_get(valid) is not None

    # A stale standalone record for channel index 4 must not break pump linking.
    ha.data[DOMAIN][entry.entry_id].dosing_programming.channels[4] = {"active": False, "mode": "timer", "points": []}
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=True)
    assert max(frame[6] for frame in ble.writes if frame[0] == 165 and frame[5] == 5) < 29


async def test_stirrer_saved_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Stirrer exposes saved_stir_schedule in seconds, channel names, standalone pre-run, and reset."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    stir_entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    stir_sw = _entity(ha, stir_entry, "switch", "stir_channel_1")
    pre_run = _entity(ha, stir_entry, "number", "stir_channel_1_pre_run")
    name_entity = _entity(ha, stir_entry, "text", "stir_channel_1_name")
    assert ha.states.get(pre_run).state == "unknown"
    assert ha.states.get(name_entity).state == ""

    await _call(ha, "text", "set_value", entity_id=name_entity, value="  Macro Mix  ")
    assert ha.states.get(name_entity).state == "Macro Mix"
    assert await ha.config_entries.async_reload(stir_entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(name_entity).state == "Macro Mix"

    await _call(ha, DOMAIN, "set_stirrer_settings", entry_id=stir_entry.entry_id, channel=1, pre_seconds=0, speed=20)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=stir_entry.entry_id,
        channel=1,
        active=True,
        frequency=64,
        points=[{"start": "08:30", "seconds": 60}],
    )
    saved = ha.states.get(stir_sw).attributes["saved_stir_schedule"]
    assert saved == {"active": True, "frequency": 64, "points": [{"start": "08:30", "seconds": 60}]}

    ble.writes.clear()
    await _call(ha, DOMAIN, "reset_stir_channel", entry_id=stir_entry.entry_id, channel=1)
    assert _payloads(ble, 5) == ["19 ff ff"]
    assert ha.states.get(stir_sw).attributes["saved_stir_schedule"] is None

    _pump(proxy)
    await _add_device(ha, PUMP, pump_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    with pytest.raises(HomeAssistantError, match="linked to a master pump"):
        await _call(ha, DOMAIN, "reset_stir_channel", entry_id=stir_entry.entry_id, channel=1)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert ha.states.get(pre_run) is not None and ha.states.get(pre_run).state != "unavailable"
