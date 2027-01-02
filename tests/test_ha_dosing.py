"""Home Assistant integration journeys for dosing pumps, containers, and calibration."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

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
    _running_ha,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER  # noqa: E402
from homeassistant.components.repairs import repairs_flow_manager  # noqa: E402
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.const import CONF_ADDRESS  # noqa: E402
from homeassistant.core import Context, HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers import issue_registry as ir  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_dosing_local_totals_reported_volume_and_schedule_modes(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Local doses, reported counters, and DYDOSE device-info schedule modes stay distinct across reload."""
    ble = _pump(proxy)
    info = bytearray(50)
    info[:6] = bytes.fromhex("5b 08 30 00 01 fe")
    info[9:37:9] = bytes([4, 2, 3, 255])
    ble.expect(90, 4, [1], respond=[bytes(info), bytes(info[:20])])
    entry = await _add_device(ha, PUMP, pump_count=4)
    await ha.async_block_till_done(wait_background_tasks=True)

    modes = [_entity(ha, entry, "sensor", f"dosing_pump_{i}_schedule_mode") for i in range(1, 5)]
    assert [ha.states.get(entity).state for entity in modes] == ["inactive", "timer", "free", "unknown"]
    assert ha.states.get(modes[0]).attributes["options"] == ["single", "auto", "timer", "free", "inactive"]

    local = _entity(ha, entry, "sensor", "dosing_pump_2_dosed_today")
    reported = _entity(ha, entry, "sensor", "dosing_pump_2_dosing_daily_ul")
    selector = {"entry_id": entry.entry_id}
    assert not ha.services.has_service(DOMAIN, "set_schedule")
    with pytest.raises(vol.Invalid, match="at most 4"):
        await _call(ha, DOMAIN, "dose_ml", **selector, pump=5, ml=2.5)
    assert _payloads(ble, 27) == []
    await _call(ha, DOMAIN, "dose_ml", **selector, pump=2, ml=2.56)
    assert _payloads(ble, 27) == ["01 00 00 00 1a"]
    assert (ha.states.get(local).state, ha.states.get(reported).state) == ("2.6", "2.7")

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert (ha.states.get(local).state, ha.states.get(reported).state) == ("2.6", "2.7")
    assert _payloads(ble, 27) == ["01 00 00 00 1a"]


@pytest.mark.parametrize("legacy", [True, False])
async def test_schedule_wire_precision_and_reload(ha: HomeAssistant, proxy: PeripheralProxy, legacy: bool) -> None:
    """Saved schedules and BLE writes agree even for sub-tenth caller inputs."""
    if legacy:
        pump = _pump(proxy)
    else:
        pump = ScriptedResponder()
        proxy.advertise(PUMP, "DYTDOS-test", pump)
    entry = await _add_device(ha, PUMP, pump_count=2)
    target = {"entry_id": entry.entry_id, "channel": 1}
    request = {
        **target,
        "mode": "auto",
        "points": [{"start": "00:00", "ml": 0.29}],
        "daily_ml": 7.19,
        "frequency": 127,
        "active": True,
        "compensate": False,
        "first_setting": True,
    }
    before = list(pump.writes)
    with pytest.raises(vol.Invalid):
        await _call(ha, DOMAIN, "set_dosing_schedule", **{**request, "daily_ml": 6553.5})
    assert pump.writes == before
    await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    assert _payloads(pump, 27)[-1][-5:] == "00 47"
    assert _payloads(pump, 21)[-1][-5:] == "00 02"
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    for _ in range(2):
        record = ha.data[DOMAIN][entry.entry_id].dosing_programming.channel_record(0)
        assert record["dose_per_day_ml"] == 7.1
        assert record["points"][0]["volume_ml"] == 0.2
        assert ha.states.get(switch).attributes["schedule_editable"]
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("active", [True, False])
async def test_pump_schedule_requires_explicit_compensation_and_preserves_known_value(
    ha: HomeAssistant, proxy: PeripheralProxy, legacy: bool, active: bool
) -> None:
    """Unknown compensation cannot result in a device write or a saved schedule."""
    if legacy:
        pump = _pump(proxy)
    else:
        pump = ScriptedResponder()
        proxy.advertise(PUMP, "DYTDOS-test", pump)
    entry = await _add_device(ha, PUMP, pump_count=2)
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    request = {
        "address": PUMP,
        "channel": 1,
        "mode": "single",
        "points": [{"start": "08:00", "ml": 2}],
        "daily_ml": 2,
        "first_setting": True,
        "active": active,
    }
    before = list(pump.writes)
    with pytest.raises(ServiceValidationError, match="compensate"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    assert pump.writes == before
    assert ha.states.get(switch).attributes["compensate"] is None
    assert ha.states.get(switch).attributes["saved_schedule"] is None
    without_active = {key: value for key, value in request.items() if key != "active"}
    with pytest.raises(ServiceValidationError, match="Set active"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **without_active, compensate=True)
    assert pump.writes == before

    for enabled in (True, False):
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, compensate=enabled)
        expected = f"00 {int(enabled):02x} {int(active):02x}"
        assert _payloads(pump, 32)[-1] == expected
        assert ha.states.get(switch).attributes["compensate"] is enabled
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done()
        await _call(ha, DOMAIN, "set_dosing_schedule", **without_active)
        assert _payloads(pump, 32)[-1] == expected
        assert ha.states.get(switch).attributes["compensate"] is enabled


@pytest.mark.parametrize("name", ["DYDOSE-test", "DYTDOS-test"])
async def test_partial_pump_write_forgets_activation_and_program(
    ha: HomeAssistant, proxy: PeripheralProxy, name: str
) -> None:
    """A failed counter query preserves the record; a failed slot write invalidates it across reload."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, name, ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    request = {
        "address": PUMP,
        "channel": 1,
        "mode": "single",
        "points": [{"start": "08:00", "ml": 2}],
        "daily_ml": 2,
    }
    await _call(ha, DOMAIN, "set_dosing_schedule", **request, active=True, compensate=True, first_setting=True)
    fail_mode = 4

    def fail(_frame: bytes) -> list[bytes]:
        if _frame[5] == fail_mode:
            raise BleakError("program interrupted")
        return []

    ble.expect(165, 4, [5], respond=fail)
    ble.expect(165, 21, [0], respond=fail)
    previous = list(_payloads(ble, 32))
    with pytest.raises(BleakError, match="program interrupted"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, compensate=False)
    assert _payloads(ble, 32) == previous
    assert ha.states.get(switch).attributes["compensate"] is True

    fail_mode = 21
    with pytest.raises(BleakError, match="partially programmed"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, compensate=False)
    assert _payloads(ble, 32)[-1] == "00 00 01"
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    attrs = ha.states.get(switch).attributes
    assert (attrs["saved_schedule"], attrs["active"], attrs["compensate"]) == (None, None, None)
    assert ha.states.is_state(switch, "unknown")
    assert attrs["interruption_count"] == 1

    before = list(ble.writes)
    stale = {"schedule": None, "active": None, "compensate": None, "interruption_count": 0}
    with pytest.raises(HomeAssistantError) as error:
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, active=False, compensate=True, expected=stale)
    assert error.value.translation_key == "pump_schedule_stale"
    slot_only = {key: value for key, value in request.items() if key != "daily_ml"}
    with pytest.raises(ServiceValidationError, match="uncertain programming.*daily_ml"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **slot_only, active=False, compensate=True)
    with pytest.raises(ServiceValidationError, match="compensate"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, active=False)
    with pytest.raises(ServiceValidationError, match="before enabling"):
        await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True, compensate=True)
    assert ble.writes == before

    fail_mode = 0
    await _call(ha, DOMAIN, "set_dosing_schedule", **request, active=False, compensate=True)
    assert _payloads(ble, 32)[-1] == "00 01 00"
    assert ha.states.get(switch).attributes["saved_schedule"]["type"] == "single"
    assert ha.states.is_state(switch, "off")


@pytest.mark.parametrize("name", ["DYDOSE-test", "DYTDOS-test"])
async def test_restart_during_pump_replacement_rejects_stale_activation(
    ha: HomeAssistant, proxy: PeripheralProxy, name: str
) -> None:
    """Restart from the disk image between the daily frame and the first slot."""
    pump = ScriptedResponder()
    proxy.advertise(PUMP, name, pump)
    entry = await _add_device(ha, PUMP, pump_count=2)
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    request = {
        "address": PUMP,
        "channel": 1,
        "mode": "single",
        "active": True,
        "compensate": False,
        "first_setting": True,
        "daily_ml": 2,
        "points": [{"start": "08:00", "ml": 2}],
    }
    await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    request.update(daily_ml=3, points=[{"start": "09:00", "ml": 3}])
    store = _pump_store(ha, "programming")
    pause = proxy.pause_write(PUMP, 21)
    write = asyncio.create_task(ha.services.async_call(DOMAIN, "set_dosing_schedule", request, blocking=True))
    try:
        await pause.wait(timeout=2)
        assert _payloads(pump, 27)[-1] == "00 7f 01 00 00 1e"
        # Another channel's save must not restore the old program on disk.
        await ha.services.async_call(
            DOMAIN, "set_volume_alert", {"address": PUMP, "channel": 2, "enabled": False}, blocking=True
        )
        interrupted = json.loads(Path(store.path).read_text())["data"]
    finally:
        pause.release.set()
        await write
    assert await ha.config_entries.async_unload(entry.entry_id)
    await store.async_save(interrupted)
    pump.writes.clear()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    attrs = ha.states.get(switch).attributes
    assert attrs["programming_uncertain"] and attrs["saved_schedule"] is None
    assert attrs["active"] is None and attrs["compensate"] is None
    with pytest.raises(ServiceValidationError, match="before enabling"):
        await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True, compensate=False)
    assert not any(_payloads(pump, mode) for mode in (32, 27, 21))
    await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    assert _payloads(pump, 21) == ["00 00 09 00 00 1e"]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(switch).attributes["saved_schedule"]["daily_ml"] == 3


async def test_active_legacy_compensation_requires_reprogramming_confirmation(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Confirmation is required before a same-day inhibit can be written."""
    ble = _pump(proxy)
    ble.expect(165, 4, [5], respond=[dydose_daily_frame(first=50)])
    await _add_device(ha, PUMP, pump_count=2)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        address=PUMP,
        channel=1,
        active=True,
        compensate=True,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
        first_setting=True,
    )
    before = list(ble.writes)
    target = {"address": PUMP, "channel": 1, "compensate": False}
    with pytest.raises(ServiceValidationError, match="confirm_legacy_reprogram"):
        await _call(ha, DOMAIN, "set_channel_active", **target)
    assert ble.writes == before

    await _call(ha, DOMAIN, "set_channel_active", **target, confirm_legacy_reprogram=True)
    assert _payloads(ble, 32)[-1] == "00 00 01"
    assert _payloads(ble, 27)[-1] == "00 7f 01 01 00 14"

    daily_count = len(_payloads(ble, 27))
    await _call(ha, DOMAIN, "set_channel_active", **target, first_setting=True)
    assert len(_payloads(ble, 27)) == daily_count + 1
    assert _payloads(ble, 27)[-1] == "00 7f 01 00 00 14"


async def test_unchanged_compensation_does_not_hide_invalid_first_setting(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An explicit first_setting is validated even when compensation is unchanged."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    await _add_device(ha, PUMP, pump_count=2)
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True, compensate=False)
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="first_setting only applies"):
        await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, compensate=False, first_setting=True)
    assert ble.writes == before


async def test_pump_schedule_attributes_track_saved_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Schedule switch attributes expose the saved schedule metadata and editability."""
    _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
        weekdays=["monday"],
        active=False,
    )
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    attrs = ha.states.get(switch).attributes
    assert "schedule_dirty" not in attrs
    assert attrs["schedule_editable"] is True
    assert attrs["saved_schedule"]["type"] == "single"
    assert attrs["saved_schedule"]["frequency"] == 0x40
    assert attrs["saved_schedule"]["daily_ml"] == 2
    assert attrs["saved_schedule"]["points"][0]["start_hour"] == 8

    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 3}],
        daily_ml=3,
        weekdays=["tuesday"],
        active=False,
    )
    attrs = ha.states.get(switch).attributes
    assert ha.states.is_state(switch, "off")
    assert attrs["saved_schedule"]["frequency"] == 0x20
    assert attrs["saved_schedule"]["daily_ml"] == 3


async def test_pump_schedule_snapshot_rejects_stale_schedule_and_activation(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Optional snapshots protect both empty and existing schedules without changing legacy callers."""
    pump = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    request = {
        "address": PUMP,
        "channel": 1,
        "mode": "single",
        "points": [{"start": "08:00", "ml": 2}],
        "daily_ml": 2,
        "active": False,
    }
    empty = {"schedule": None, "active": None, "compensate": None}
    await _call(ha, DOMAIN, "set_dosing_schedule", compensate=False, **request, expected=empty)
    snapshot = {
        "schedule": dict(ha.states.get(switch).attributes["saved_schedule"]),
        "active": False,
        "compensate": False,
    }
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError) as error:
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, expected=empty)
    assert error.value.translation_key == "pump_schedule_stale"
    assert pump.writes == before

    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True)
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError) as error:
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, expected=snapshot)
    assert error.value.translation_key == "pump_schedule_stale"
    assert pump.writes == before

    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=False)
    await _call(
        ha, DOMAIN, "set_dosing_schedule", **{**request, "daily_ml": 3, "points": [{"start": "09:00", "ml": 3}]}
    )
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError) as error:
        await _call(ha, DOMAIN, "set_dosing_schedule", **request, expected=snapshot)
    assert error.value.translation_key == "pump_schedule_stale"
    assert pump.writes == before


@pytest.mark.parametrize("initial", [None, False])
async def test_pump_schedule_snapshot_rejects_compensation_only_change(
    ha: HomeAssistant, proxy: PeripheralProxy, initial: bool | None
) -> None:
    """A competing compensation edit makes a draft stale without changing schedule or activation."""
    pump = _pump(proxy)
    await _add_device(ha, PUMP, pump_count=2)
    if initial is not None:
        await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=False, compensate=initial)
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=False, compensate=True)
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError) as error:
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            address=PUMP,
            channel=1,
            mode="single",
            points=[{"start": "08:00", "ml": 2}],
            daily_ml=2,
            active=False,
            compensate=False,
            expected={"schedule": None, "active": None if initial is None else False, "compensate": initial},
        )
    assert error.value.translation_key == "pump_schedule_stale"
    assert pump.writes == before


async def test_direct_pump_services_respect_control_permissions(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Read-only users cannot actuate a pump; ordinary users with control can."""
    pump = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await ha.auth.async_create_user("owner")
    reader = await ha.auth.async_create_user("observer", group_ids=[GROUP_ID_READ_ONLY])
    controller = await ha.auth.async_create_user("aquarist", group_ids=[GROUP_ID_USER])
    target = {"entry_id": entry.entry_id}
    dose = {**target, "pump": 1, "ml": 1}
    schedule = {
        **target,
        "channel": 1,
        "mode": "single",
        "points": [{"start": "08:00", "ml": 2}],
        "daily_ml": 2,
        "active": False,
        "compensate": True,
        "first_setting": True,
    }
    before = list(pump.writes)
    for service, payload in (
        ("dose_ml", dose),
        ("set_dosing_schedule", schedule),
        ("set_channel_active", {**target, "channel": 1, "enable": False, "compensate": True}),
        ("reset_dosing_channel", {**target, "channel": 1}),
        ("set_dose_delay", {**target, "enabled": True}),
    ):
        with pytest.raises(Unauthorized):
            await ha.services.async_call(DOMAIN, service, payload, blocking=True, context=Context(user_id=reader.id))
        assert pump.writes == before

    for service, payload in (("dose_ml", dose), ("set_dosing_schedule", schedule)):
        await ha.services.async_call(DOMAIN, service, payload, blocking=True, context=Context(user_id=controller.id))
    assert _payloads(pump, 27)[-2:] == ["00 00 00 00 0a", "00 7f 01 00 00 14"]
    assert _payloads(pump, 32)[-1] == "00 01 00"


async def test_pump_schedule_snapshot_is_checked_under_channel_lock(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A queued save must see a change made before it acquires the channel lock."""
    pump = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    programming = ha.data[DOMAIN][entry.entry_id].dosing_programming
    lock = programming.channel_lock(0)
    async with lock:
        task = asyncio.create_task(
            _call(
                ha,
                DOMAIN,
                "set_dosing_schedule",
                compensate=False,
                address=PUMP,
                channel=1,
                mode="single",
                points=[{"start": "08:00", "ml": 2}],
                daily_ml=2,
                active=False,
                expected={"schedule": None, "active": None, "compensate": None},
            )
        )
        await asyncio.sleep(0)
        await programming.async_record(0, {"active": True})
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError) as error:
        await task
    assert error.value.translation_key == "pump_schedule_stale"
    assert pump.writes == before


@pytest.mark.parametrize("with_snapshot", [False, True])
async def test_pump_editor_retries_only_failed_mirror_and_preserves_compensation(
    ha: HomeAssistant, proxy: PeripheralProxy, with_snapshot: bool
) -> None:
    """A failed slave replay is retried without repeating the accepted pump or other slave writes."""
    pump = ScriptedResponder()
    failed, healthy = ScriptedResponder(), ScriptedResponder()
    other = "AA:BB:CC:00:00:12"
    proxy.advertise(PUMP, "DYTDOS-test", pump)
    proxy.advertise(STIRRER, "DYMIXR-test", failed)
    proxy.advertise(other, "DYMIXR-test", healthy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _add_device(ha, other, stirrer_channel_count=2)
    for address in (STIRRER, other):
        await _call(ha, DOMAIN, "set_stirrer_master", address=address, master_address=PUMP, mirror=False)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
        active=True,
    )
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, compensate=True)
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    failing = True

    def reply(_frame: bytes) -> list[bytes]:
        if failing:
            raise BleakError("stirrer unavailable")
        return []

    request = {
        "address": PUMP,
        "channel": 1,
        "mode": "single",
        "points": [{"start": "08:00" if with_snapshot else "09:00", "ml": 2}],
        "daily_ml": 2,
    }
    if with_snapshot:
        request.update(
            compensate=False,
            expected={
                "schedule": ha.states.get(switch).attributes["saved_schedule"],
                "active": True,
                "compensate": True,
            },
        )
    failed.expect(165, 32, [0], respond=reply)
    with pytest.raises(HomeAssistantError, match="linked stirrers"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    assert ha.states.is_state(switch, "on")
    expected_frame = "00 00 01" if with_snapshot else "00 01 01"
    assert _payloads(pump, 32)[-1] == expected_frame
    assert _payloads(healthy, 32)[-1] == expected_frame
    pump_before, healthy_before, failed_before = list(pump.writes), list(healthy.writes), list(failed.writes)
    failing = False
    if with_snapshot:
        with pytest.raises(HomeAssistantError) as error:
            await _call(ha, DOMAIN, "set_dosing_schedule", **{**request, "compensate": True})
        assert error.value.translation_key == "pump_schedule_stale"
        assert pump.writes == pump_before
        assert failed.writes == failed_before
    await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    assert pump.writes == pump_before
    assert healthy.writes == healthy_before
    assert failed.writes != failed_before
    assert _payloads(failed, 32)[-1] == expected_frame
    assert _payloads(failed, 21)[-1] == _payloads(pump, 21)[-1]

    failing = True
    with pytest.raises(HomeAssistantError, match="linked stirrers"):
        await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=False)
    assert ha.states.is_state(switch, "off")
    failing = False
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, enable=True)
    failed.expect(165, 5, [25], fail=True)
    with pytest.raises(HomeAssistantError, match="linked stirrers"):
        await _call(ha, DOMAIN, "reset_dosing_channel", address=PUMP, channel=1)
    assert ha.states.is_state(switch, "off")


async def test_pump_storage_failure_publishes_and_retries_only_storage(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Accepted programs and resets publish despite disk failure; retrying the same schedule persists only."""
    pump, stirrer = ScriptedResponder(), ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", pump)
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
        active=True,
    )
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    request = {
        "address": PUMP,
        "channel": 1,
        "mode": "single",
        "points": [{"start": "08:00", "ml": 2}],
        "daily_ml": 2,
        "first_setting": True,
        "compensate": True,
        "expected": {
            "schedule": ha.states.get(schedule).attributes["saved_schedule"],
            "active": True,
            "compensate": False,
        },
    }
    path = Path(_pump_store(ha, "programming").path)
    pump_before, stirrer_before = list(pump.writes), list(stirrer.writes)
    backup = path.rename(path.with_suffix(".backup"))
    path.mkdir()
    try:
        with pytest.raises(HomeAssistantError, match="local storage"):
            await _call(ha, DOMAIN, "set_dosing_schedule", **request)
        assert pump.writes == pump_before and stirrer.writes == stirrer_before
        assert ha.states.get(schedule).attributes["compensate"] is False
    finally:
        path.rmdir()
        backup.rename(path)

    def block_commit(_frame: bytes) -> list[bytes]:
        path.unlink()
        path.mkdir()
        return []

    pump.expect(165, 21, [0], respond=block_commit)
    try:
        with pytest.raises(HomeAssistantError, match="local storage"):
            await _call(ha, DOMAIN, "set_dosing_schedule", **request)
        assert ha.states.get(schedule).attributes["compensate"] is True
        pump_before, stirrer_before = list(pump.writes), list(stirrer.writes)
    finally:
        path.rmdir()
    await _call(ha, DOMAIN, "set_dosing_schedule", **request)
    assert pump.writes == pump_before
    assert stirrer.writes == stirrer_before
    assert json.loads(path.read_text())["data"]["channels"]["0"]["compensate"] is True

    pump.expect(165, 5, [25], respond=block_commit)
    try:
        with pytest.raises(HomeAssistantError, match="local storage"):
            await _call(ha, DOMAIN, "reset_dosing_channel", address=PUMP, channel=1)
        assert ha.states.is_state(schedule, "off")
        assert _payloads(stirrer, 5)[-1] == "19 ff ff"
    finally:
        path.rmdir()


async def test_legacy_pump_stages_and_resumes_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Disabled schedules stay dormant on both devices and survive a reload."""
    daily = [dydose_daily_frame(second=27)]
    pump, stirrer = _pump(proxy, daily), ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    selector = {"address": PUMP, "channel": 2}
    before = [list(ble.writes) for ble in (pump, stirrer)]
    with pytest.raises(HomeAssistantError, match="No stored schedule"):
        await _call(ha, DOMAIN, "set_channel_active", **selector, enable=True, compensate=False)
    assert [ble.writes for ble in (pump, stirrer)] == before

    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        **selector,
        mode="timer",
        points=[{"start": "08:30", "ml": 2.5}],
        active=False,
        daily_ml=2.5,
        weekdays=["sunday", "monday"],
    )
    assert _payloads(pump, 32) == _payloads(stirrer, 32) == ["01 00 00"]
    await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == []
    assert _payloads(pump, 27) == ["01 41 01 01 00 19"]  # Daily settings don't install runnable slots.
    assert _payloads(stirrer, 27) == ["01 41 01 01 00 19", "01 41 01 00 00 19"]  # Live vs. full replay.

    assert not _payloads(stirrer, 31)
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=True, compensate=True)
    assert _payloads(pump, 32)[-1] == _payloads(stirrer, 32)[-1] == "01 01 01"
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"]
    assert _payloads(pump, 27)[-1] == _payloads(stirrer, 27)[-1] == "01 41 01 01 00 19"

    before = [len(ble.writes) for ble in (pump, stirrer)]
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=False)
    for ble, start in zip((pump, stirrer), before, strict=True):
        assert [(frame[5], frame[6:-1].hex(" ")) for frame in ble.writes[start:] if frame[0] == 165] == [
            (32, "01 01 00")
        ]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    daily.clear()
    with pytest.raises(HomeAssistantError, match="only applies when enabling a legacy pump"):
        await _call(ha, DOMAIN, "set_channel_active", **selector, enable=False, first_setting=True)
    before_pump = len(pump.writes)
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=True)
    assert [frame[5] for frame in pump.writes[before_pump:] if frame[0] == 165] == [4, 32, 27, 21]
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"] * 2
    # Use the counter from the startup poll.
    assert _payloads(pump, 27)[-1] == _payloads(stirrer, 27)[-1] == "01 41 01 01 00 19"

    before_pump = len(pump.writes)
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=True, first_setting=True)
    assert [frame[5] for frame in pump.writes[before_pump:] if frame[0] == 165] == [32, 27, 21]
    assert _payloads(pump, 27)[-1] == _payloads(stirrer, 27)[-1] == "01 41 01 00 00 19"

    # An explicit flag can clear the latch. A raw frequency can include bit 7.
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        **selector,
        mode="free",
        points=[{"start": "10:00", "end": "12:00"}],
        daily_ml=4,
        frequency=0xA0,
        first_setting=True,
    )
    assert _payloads(pump, 27)[-1] == _payloads(stirrer, 27)[-1] == "01 a0 01 00 00 28"
    assert _payloads(pump, 23) == _payloads(stirrer, 23) == ["01 0a 00 0c 00 02"]
    switch = _entity(ha, entry, "switch", "dosing_pump_2_schedule")
    attrs = ha.states.get(switch).attributes
    assert attrs["schedule_editable"] is False
    assert attrs["saved_schedule"]["type"] == "free"
    assert attrs["saved_schedule"]["frequency"] == 0xA0
    assert attrs["saved_schedule"]["points"][0]["duration_minutes"] == 120

    before = [len(ble.writes) for ble in (pump, stirrer)]
    await _call(ha, DOMAIN, "set_dosing_schedule", **selector, mode="timer", points=[{"start": "11:00", "ml": 1}])
    for ble, start in zip((pump, stirrer), before, strict=True):
        assert [frame[5] for frame in ble.writes[start:] if frame[0] == 165] == [32, 21]


async def _assert_same_day_rewrite(ha: HomeAssistant, proxy: PeripheralProxy, address: str, name: str) -> None:
    dosed = [100, 0]
    ble = ScriptedResponder()

    def reply(_frame: bytes) -> list[bytes]:
        if name.startswith("DYDOSE"):
            return [dydose_daily_frame(*dosed)]
        return [bytes.fromhex("5b 10 16 00 01 22") + bytes([0, dosed[0], 0, dosed[1]]) + bytes(12)]

    ble.expect(165, 4, [5], respond=reply)
    proxy.advertise(address, name, ble)
    entry = await _add_device(ha, address, pump_count=2)

    async def program(at: str, channel: int = 2) -> int:
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            compensate=False,
            entry_id=entry.entry_id,
            channel=channel,
            mode="single",
            points=[{"start": at, "ml": 10}],
            daily_ml=10,
            active=True,
        )
        return [frame for frame in ble.writes if frame[5] == 27][-1][9]

    assert await program("09:00", channel=1) == 1
    assert await program("09:00") == 0
    assert await program("12:35") == 0
    dosed[1] = 100
    assert await program("18:00") == 1


async def test_same_day_rewrite_inhibits_only_after_todays_dose(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Today's pump volume decides the flag, regardless of earlier HA writes."""
    for address, name in ((PUMP, "DYTDOS-test"), ("AA:BB:CC:00:00:24", "DYDOSE-test")):
        await _assert_same_day_rewrite(ha, proxy, address, name)


async def _assert_legacy_pump_weekdays_required(
    ha: HomeAssistant, proxy: PeripheralProxy, pump_addr: str, stirrer_addr: str, old_mask: int | None
) -> None:
    pump = ScriptedResponder()
    pump.expect(165, 4, [4], respond=[bytes.fromhex("5b 10 10 00 01 1e 00 14 00 b8")])
    pump.expect(165, 4, [5], respond=[dydose_daily_frame(first=100, second=27)])
    proxy.advertise(pump_addr, "DYDOSE-test", pump)
    stirrer = ScriptedResponder()
    proxy.advertise(stirrer_addr, "DYMIXR-test", stirrer)
    key = f"{DOMAIN}_dosing_programming_{pump_addr.lower().replace(':', '_')}"
    old_daily = (
        {} if old_mask is None else {"dose_per_day_ml": 2.5, "frequency": old_mask, "frequency_sunday_first": True}
    )
    await Store(ha, 1, key).async_save(
        {
            "channels": {
                "1": {
                    "active": True,
                    "mode": "timer",
                    "points": [{"start_hour": 8, "start_minute": 30, "volume_ml": 2.5}],
                    **old_daily,
                }
            }
        }
    )
    entry = await _add_device(ha, pump_addr, pump_count=2)
    await _add_device(ha, stirrer_addr, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=stirrer_addr, master_address=pump_addr, mirror=False)
    selector = {"address": pump_addr, "channel": 2}
    schedule = {"mode": "timer", "points": [{"start": "08:30", "ml": 2.5}]}
    before = [list(ble.writes) for ble in (pump, stirrer)]
    with pytest.raises(HomeAssistantError, match="needs a Monday-first weekday mask"):
        await _call(ha, DOMAIN, "set_channel_active", **selector, enable=True, compensate=False)
    with pytest.raises(HomeAssistantError, match="needs a Monday-first weekday mask"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **selector, **schedule)
    with pytest.raises(HomeAssistantError, match="needs a Monday-first weekday mask"):
        await _call(ha, DOMAIN, "mirror_stirrer", address=stirrer_addr)
    assert [ble.writes for ble in (pump, stirrer)] == before

    await _call(ha, DOMAIN, "set_dosing_schedule", compensate=False, **selector, **schedule, active=False)
    await _call(ha, DOMAIN, "mirror_stirrer", address=stirrer_addr)
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == []
    assert _payloads(pump, 27) == _payloads(stirrer, 27) == []

    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        **selector,
        **schedule,
        active=True,
        daily_ml=2.5,
        weekdays=["monday"],
        first_setting=True,
    )
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_dosing_schedule", **selector, **schedule)
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"] * 2
    assert _payloads(pump, 27) == _payloads(stirrer, 27) == ["01 40 01 00 00 19"]


async def test_legacy_pump_requires_new_weekdays_before_reusing_old_slots(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unknown and old masks cannot activate slots on either device under a Monday-first clock."""
    for pump_addr, stirrer_addr, old_mask in ((PUMP, STIRRER, None), ("AA:BB:CC:00:00:24", "AA:BB:CC:00:00:2F", 0x20)):
        await _assert_legacy_pump_weekdays_required(ha, proxy, pump_addr, stirrer_addr, old_mask)


async def _assert_legacy_pump_limits(ha: HomeAssistant, proxy: PeripheralProxy, address: str, prefix: str) -> None:
    pump = ScriptedResponder()
    proxy.advertise(address, f"{prefix}-test", pump)
    flow = ha.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: address})
    assert result["step_id"] == "dosing_config"
    with pytest.raises(InvalidData):
        await flow.async_configure(result["flow_id"], {"pump_count": 8})
    result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data["pump_count"] == 4
    await ha.async_block_till_done()

    ha.config_entries.async_update_entry(entry, options={"pump_count": 8})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    with pytest.raises(vol.Invalid, match="at most 4"):
        await _call(ha, DOMAIN, "dose_ml", address=address, pump=5, ml=4)
    assert _payloads(pump, 27) == []
    options = ha.config_entries.options
    result = await options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await options.async_configure(result["flow_id"], {"pump_count": "8"})
    result = await options.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["pump_count"] == 4
    await ha.async_block_till_done()


async def test_legacy_pump_limits_channel_options_and_stale_entries(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Real legacy pumps reject eight-channel config and clamp older entries at setup."""
    for address, prefix in ((PUMP, "DYDOSE"), ("AA:BB:CC:00:00:24", "DYDOSED")):
        await _assert_legacy_pump_limits(ha, proxy, address, prefix)


async def test_generic_pump_limits_to_four_channels_and_iso_programming(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Generic pumps reject 8 channels, clamp stale entries, drop 5–8 entities, and program channel 4."""
    pump = ScriptedResponder()
    pump.expect(165, 4, [5], respond=[bytes.fromhex("5b 10 16 00 01 22") + bytes(16)])
    proxy.advertise(PUMP, "DYNDOS-test", pump)
    flow = ha.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: PUMP})
    assert result["step_id"] == "dosing_config"
    with pytest.raises(InvalidData):
        await flow.async_configure(result["flow_id"], {"pump_count": 8})
    result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data["pump_count"] == 4
    await ha.async_block_till_done()

    registry = er.async_get(ha)
    stale_entity = registry.async_get_or_create("switch", DOMAIN, f"{PUMP}_dosing_pump_5_schedule", config_entry=entry)
    ha.config_entries.async_update_entry(entry, options={"pump_count": 8})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.data[DOMAIN][entry.entry_id].dosing_totals.pump_count == 4
    assert registry.async_get(stale_entity.entity_id) is None

    options = ha.config_entries.options
    opt_form = await options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await options.async_configure(opt_form["flow_id"], {"pump_count": "8"})
    opt_done = await options.async_configure(opt_form["flow_id"], {})
    assert opt_done["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["pump_count"] == 4
    await ha.async_block_till_done()

    mode_uid = f"{entry.unique_id}_dosing_pump_1_schedule_mode"
    assert registry.async_get_entity_id("sensor", DOMAIN, mode_uid) is None
    with pytest.raises(vol.Invalid, match="at most 4"):
        await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=5, ml=2.5)
    with pytest.raises(vol.Invalid, match="at most 4"):
        await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=5, enable=True, compensate=False)

    selector = {"address": PUMP, "channel": 4}
    for partial in ({"enable": True}, {"compensate": True}, {}):
        with pytest.raises(ServiceValidationError, match="enable and compensate"):
            await _call(ha, DOMAIN, "set_channel_active", **selector, **partial)
    assert not _payloads(pump, 32)
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=True, compensate=False)
    assert _payloads(pump, 32) == ["03 00 01"]
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        **selector,
        mode="timer",
        points=[{"start": "08:30", "ml": 2.5}],
        active=False,
        daily_ml=2.5,
        weekdays=["monday"],
    )
    assert _payloads(pump, 32)[-1] == "03 00 00"
    assert _payloads(pump, 21) == ["03 03 08 1e 00 19"]
    assert _payloads(pump, 27) == ["03 40 01 00 00 19"]
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=4, ml=2.5)
    assert _payloads(pump, 27)[-1] == "03 00 00 00 19"


async def _assert_calibration_decision(ha: HomeAssistant, proxy: PeripheralProxy, address: str, decision: str) -> None:
    ble = ScriptedResponder()
    ble.expect(165, 4, [4], respond=[bytes.fromhex("5b 10 10 00 01 1e 00 14 00 b8")])
    ble.expect(165, 4, [5], respond=[dydose_daily_frame(first=100, second=27)])
    proxy.advertise(address, "DYDOSE-test", ble)
    entry = await _add_device(ha, address, pump_count=2)
    manager = repairs_flow_manager(ha)
    assert manager is not None
    await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_calibrate"))
    issue_id = f"chihiros_calibrate_{entry.entry_id}"
    assert ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    flow_id = result["flow_id"]
    assert (await manager.async_configure(flow_id, {"pump": "2"}))["step_id"] == "calibrate_run"

    timed = "01 05 ff ff"
    ble.expect(
        165,
        22,
        [1, 5],
        respond=lambda _f: (
            (_ for _ in ()).throw(BleakError("acknowledgement lost")) if _payloads(ble, 22).count(timed) == 1 else []
        ),
    )
    assert (await manager.async_configure(flow_id, {}))["step_id"] == "calibrate_dose_unclear"
    assert _payloads(ble, 22) == [timed]
    result = await manager.async_configure(flow_id, {"dose_choice": decision})
    assert _payloads(ble, 22) == [timed]
    if decision == "retry":
        assert result["step_id"] == "calibrate_run"
        result = await manager.async_configure(flow_id, {})
        assert _payloads(ble, 22) == [timed, timed]
    assert result["step_id"] == "calibrate_measure"

    assert (await manager.async_configure(flow_id, {"volume_ml": 4.05}))["step_id"] == "calibrate_test"
    assert _payloads(ble, 22)[-1] == "01 ff 04 05"
    test_dose_fails = decision == "continue"
    if test_dose_fails:
        ble.expect(165, 27, [1], fail=True)
        assert (await manager.async_configure(flow_id, {}))["step_id"] == "calibrate_dose_unclear"
        result = await manager.async_configure(flow_id, {"dose_choice": "continue"})
    else:
        result = await manager.async_configure(flow_id, {})
    assert result["step_id"] == "calibrate_accuracy" and _payloads(ble, 27) == ["01 00 00 00 28"]
    result = await manager.async_configure(flow_id, {"accurate": "yes"})
    await ha.async_block_till_done()
    assert result["reason"] == "calibration_complete" and ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is None
    assert ha.states.is_state(
        _entity(ha, entry, "sensor", "dosing_pump_2_dosed_today"), "0.0" if test_dose_fails else "4.0"
    )


async def test_calibration_requires_decision_after_ambiguous_timed_run(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A possibly delivered dose is not resent without another explicit user submission."""
    assert await async_setup_component(ha, "repairs", {})
    for address, decision in ((PUMP, "retry"), ("AA:BB:CC:00:00:24", "continue")):
        await _assert_calibration_decision(ha, proxy, address, decision)


async def test_linked_manual_dose_and_calibration_stop_at_configured_stirrer_count(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Channel two mirrors normally, while channel three acts only on the four-channel master."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    entry = await _add_device(ha, PUMP, pump_count=4)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    assert await async_setup_component(ha, "repairs", {})
    manager = repairs_flow_manager(ha)
    assert manager is not None

    for channel in (2, 3):
        await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=channel, ml=1)
        await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_calibrate"))
        result = await manager.async_init(DOMAIN, data={"issue_id": f"chihiros_calibrate_{entry.entry_id}"})
        flow_id = result["flow_id"]
        await manager.async_configure(flow_id, {"pump": str(channel)})
        assert (await manager.async_configure(flow_id, {}))["step_id"] == "calibrate_measure"
        assert (await manager.async_configure(flow_id, {"volume_ml": 2.5}))["step_id"] == "calibrate_test"
        manager.async_abort(flow_id)

    assert _payloads(pump, 27) == ["01 00 00 00 0a", "02 00 00 00 0a"]
    assert _payloads(stirrer, 27) == ["01 00 00 00 0a"]
    assert _payloads(pump, 22) == ["01 05 ff ff", "01 ff 02 32", "02 05 ff ff", "02 ff 02 32"]
    assert _payloads(stirrer, 22) == ["01 05 ff ff", "01 ff 02 32"]


async def test_calibration_issue_cleared_on_unload_and_mid_flow_abort(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unloading a pump clears its repair issue and aborts any open calibration flow without BLE writes."""
    assert await async_setup_component(ha, "repairs", {})
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    manager = repairs_flow_manager(ha)
    assert manager is not None

    await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_calibrate"))
    issue_id = f"chihiros_calibrate_{entry.entry_id}"
    assert ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is not None

    result = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    flow_id = result["flow_id"]
    assert (await manager.async_configure(flow_id, {"pump": "1"}))["step_id"] == "calibrate_run"

    assert await ha.config_entries.async_unload(entry.entry_id)
    assert ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is None

    ble.writes.clear()
    aborted = await manager.async_configure(flow_id, {})
    assert aborted["type"] == "abort" and aborted["reason"] == "not_dosing_pump"
    assert ble.writes == []


async def test_calibration_aborts_if_reload_reduces_pump_count(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reducing pump_count mid-calibration aborts before dosing an out-of-range channel."""
    assert await async_setup_component(ha, "repairs", {})
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=4)
    manager = repairs_flow_manager(ha)
    assert manager is not None

    await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_calibrate"))
    issue_id = f"chihiros_calibrate_{entry.entry_id}"
    result = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    flow_id = result["flow_id"]
    assert (await manager.async_configure(flow_id, {"pump": "4"}))["step_id"] == "calibrate_run"

    ha.config_entries.async_update_entry(entry, options={"pump_count": 2})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()

    ble.writes.clear()
    aborted = await manager.async_configure(flow_id, {})
    assert aborted["type"] == "abort" and aborted["reason"] == "not_dosing_pump"
    assert ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is None
    assert ble.writes == []


async def test_pump_registry_cleanup_on_count_reduction_and_legacy_migration(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Lowering pump count removes excess entities and obsolete draft/legacy entities migrate cleanly."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=4)
    assert _entity(ha, entry, "button", "dosing_pump_4_dose")
    registry = er.async_get(ha)
    rem_uid = f"{entry.unique_id}_dosing_pump_1_container_remaining"
    mode_uid = f"{entry.unique_id}_dosing_pump_1_mode"
    obsolete = [
        ("sensor", rem_uid),
        ("select", mode_uid),
        ("button", f"{entry.unique_id}_dosing_pump_1_schedule_save"),
        ("select", f"{entry.unique_id}_dosing_pump_1_schedule_type"),
        ("select", f"{entry.unique_id}_dosing_pump_1_schedule_days"),
        ("time", f"{entry.unique_id}_dosing_pump_1_dose_time"),
        ("number", f"{entry.unique_id}_dosing_pump_1_daily_dose"),
        ("number", f"{entry.unique_id}_dosing_pump_1_hourly_minute"),
        ("time", f"{entry.unique_id}_dosing_pump_1_timer_1_time"),
        ("number", f"{entry.unique_id}_dosing_pump_1_timer_1_ml"),
        ("time", f"{entry.unique_id}_dosing_pump_1_window_1_start"),
        ("time", f"{entry.unique_id}_dosing_pump_1_window_1_end"),
        ("number", f"{entry.unique_id}_dosing_pump_1_window_1_count"),
    ]
    for domain, uid in obsolete:
        registry.async_get_or_create(domain, DOMAIN, uid, config_entry=entry)

    ha.config_entries.async_update_entry(entry, options={"pump_count": 2})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()

    for domain, uid in obsolete:
        assert registry.async_get_entity_id(domain, DOMAIN, uid) is None
    assert registry.async_get_entity_id("number", DOMAIN, rem_uid)
    unique_ids = {item.unique_id for item in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert f"{entry.unique_id}_dosing_pump_2_dose" in unique_ids
    assert f"{entry.unique_id}_dosing_pump_calibrate" in unique_ids
    assert not [
        uid
        for uid in unique_ids
        if uid.startswith((f"{entry.unique_id}_dosing_pump_3_", f"{entry.unique_id}_dosing_pump_4_"))
    ]


async def test_fake_legacy_pump_offers_only_supported_channel_counts(tmp_path: Path) -> None:
    """The fake DYDOSE picker rejects eight channels and loads four."""
    old_value = os.environ.get("CHIHIROS_FAKE_DEVICES")
    os.environ["CHIHIROS_FAKE_DEVICES"] = "1"
    try:
        async with _running_ha(tmp_path) as hass:
            from custom_components.chihiros.fake import FAKE_DEVICES

            address = next(info.address for info in FAKE_DEVICES if info.name == "DYDOSE-fake")
            flow = hass.config_entries.flow
            result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
            result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: address})
            assert result["step_id"] == "dosing_config"
            with pytest.raises(InvalidData):
                await flow.async_configure(result["flow_id"], {"pump_count": 8})
            result = await flow.async_configure(result["flow_id"], {"pump_count": 4})
            assert result["type"] == FlowResultType.CREATE_ENTRY
            await hass.async_block_till_done()
            entry = result["result"]
            assert entry.state is ConfigEntryState.LOADED
            hass.config_entries.async_update_entry(entry, options={"pump_count": 8})
            assert await hass.config_entries.async_reload(entry.entry_id)
            runtime = hass.data[DOMAIN][entry.entry_id]
            assert runtime.device.model.spec.channel_limit == runtime.dosing_totals.pump_count == 4
    finally:
        if old_value is None:
            os.environ.pop("CHIHIROS_FAKE_DEVICES", None)
        else:
            os.environ["CHIHIROS_FAKE_DEVICES"] = old_value


def _totals_frame(*tenths_ml: int) -> bytes:
    """Build a pump's lifetime counter notification, in 0.1 mL per channel."""
    return bytes([0x5B, 0x10, 6 + 2 * len(tenths_ml), 0x00, 0x01, 0x1E]) + b"".join(
        value.to_bytes(2, "big") for value in tenths_ml
    )


async def test_container_level_counts_down_without_resetting_the_pump(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """The container level follows the pump's lifetime counter, survives reloads and counter resets."""
    counters = [1000, 500]  # 100.0 mL and 50.0 mL dosed in the pump's lifetime
    ble = ScriptedResponder()
    ble.expect(165, 4, [4], respond=lambda _frame: [_totals_frame(*counters)])
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    size = _entity(ha, entry, "number", "dosing_pump_1_container_size")
    refilled = _entity(ha, entry, "button", "dosing_pump_1_container_refilled")
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    days_left = _entity(ha, entry, "sensor", "dosing_pump_1_container_days_left")

    async def report(*values: int) -> None:
        counters[:] = values
        await ha.data[DOMAIN][entry.entry_id].coordinator.async_request_status()
        await ha.async_block_till_done()

    await report(1000, 500)
    assert ha.states.is_state(remaining, "unknown")
    with pytest.raises(HomeAssistantError, match="size first"):
        await _call(ha, "button", "press", entity_id=refilled)

    await _call(ha, "number", "set_value", entity_id=size, value=500)
    assert ha.states.is_state(remaining, "500.0")
    assert ha.states.get(remaining).attributes["percent"] == 100

    await report(1000, 500)  # Establish the post-fill baseline.
    await report(1250, 500)  # 25 mL dosed
    assert ha.states.is_state(remaining, "475.0")
    assert ha.states.is_state(days_left, "unknown")

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await report(1300, 500)  # 5 mL more, counted across the reload
    assert ha.states.is_state(remaining, "470.0")

    await report(40, 500)  # counter reset in the app: 4 mL counted from zero
    assert ha.states.is_state(remaining, "466.0")
    assert ha.states.get(remaining).attributes["percent"] == 93

    await _call(ha, "button", "press", entity_id=refilled)
    assert ha.states.is_state(remaining, "500.0")
    await _call(ha, "number", "set_value", entity_id=remaining, value=120)
    assert ha.states.is_state(remaining, "120.0")
    await _call(ha, "number", "set_value", entity_id=remaining, value=300)  # set by hand
    assert ha.states.is_state(remaining, "300.0")
    assert ha.states.get(remaining).attributes["percent"] == 60
    await report(100, 500)  # The pre-refill reading was stale; establish a new baseline.
    assert ha.states.is_state(remaining, "300.0")
    await report(110, 500)
    assert ha.states.is_state(remaining, "299.0")
    assert not [frame for frame in ble.writes if frame[5] == 5], "the pump's counters are never reset"


@pytest.fixture
def local_midnight() -> Iterator[datetime]:
    """Use a non-UTC timezone where today is already well underway."""
    original_zone = dt_util.get_default_time_zone()
    offset = "Etc/GMT-6" if dt_util.utcnow().hour < 12 else "Etc/GMT+6"
    dt_util.set_default_time_zone(ZoneInfo(offset))
    try:
        yield dt_util.start_of_local_day()
    finally:
        dt_util.set_default_time_zone(original_zone)


async def _assert_estimated_schedule_inhibit(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime, address: str, name: str
) -> None:
    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(address, name, ScriptedResponder())
    entry = await _add_device(ha, address, pump_count=2)
    target = {"entry_id": entry.entry_id, "channel": 1}
    points = [{"start": "00:00", "ml": 1}, {"start": "20:00", "ml": 2}]
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        **target,
        mode="timer",
        points=points,
        daily_ml=3,
        active=True,
        first_setting=False,
    )

    today_evening = local_midnight + timedelta(hours=20)
    rollover = local_midnight + timedelta(days=1)
    tomorrow_evening = rollover + timedelta(hours=20)

    def releases() -> list[tuple[datetime, float]]:
        data = ha.data[DOMAIN][entry.entry_id]
        return [(dose.at, dose.volume_ml) for dose in scheduled_doses(data, local_midnight, tomorrow_evening)]

    if name == "DYTDOS-test":
        assert releases() == [(today_evening, 2), (rollover, 1), (tomorrow_evening, 2)]
        return

    assert releases() == [(tomorrow_evening, 2)]
    points[1]["ml"] = 3
    await _call(ha, DOMAIN, "set_dosing_schedule", **target, mode="timer", points=points)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert releases() == [(tomorrow_evening, 3)]
    await _call(ha, DOMAIN, "set_channel_active", **target, enable=True, first_setting=True)
    assert releases() == [(today_evening, 3), (rollover, 1), (tomorrow_evening, 3)]


async def test_estimated_schedule_respects_legacy_inhibit(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """Only legacy estimates honor the daily-write latch, including after reload and slot edits."""
    for address, name in ((PUMP, "DYDOSE-test"), ("AA:BB:CC:00:00:24", "DYTDOS-test")):
        await _assert_estimated_schedule_inhibit(ha, proxy, local_midnight, address, name)


async def test_inhibited_pump_catch_up_does_not_reduce_container(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """A restart across rollover counts the first runnable slot, not the inhibited slots."""
    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(PUMP, "DYDOSE-test", ScriptedResponder())
    yesterday = local_midnight - timedelta(days=1)
    since = yesterday + timedelta(hours=1)
    await _pump_store(ha, "programming").async_save(
        {
            "channels": {
                "0": {
                    "active": True,
                    "mode": "timer",
                    "frequency": 127,
                    "dose_per_day_ml": 9,
                    "monday_first_settings_written": True,
                    "first_setting": False,
                    "dose_inhibited_through": local_midnight.timestamp(),
                    "points": [
                        {"start_hour": 0, "start_minute": 0, "volume_ml": 2},
                        {"start_hour": 0, "start_minute": 1, "volume_ml": 3},
                        {"start_hour": 23, "start_minute": 0, "volume_ml": 4},
                    ],
                },
            },
            "schedule_started": {"0": since.timestamp()},
        }
    )
    await _pump_store(ha, "daily_totals").async_save({"estimated_until": since.isoformat()})
    await _pump_store(ha, "containers").async_save(
        {"channels": [{"size_ml": 100, "filled_ml": 100, "refilled": since.isoformat()}]}
    )

    entry = await _add_device(ha, PUMP, pump_count=2)
    await ha.async_block_till_done(wait_background_tasks=True)
    total = _entity(ha, entry, "sensor", "dosing_pump_1_estimated_total")
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    assert ha.states.is_state(total, "3.0")
    assert ha.states.is_state(remaining, "97.0")

    # Clearing the latch must not turn earlier inhibited slots into past doses.
    await _call(
        ha,
        DOMAIN,
        "set_channel_active",
        entry_id=entry.entry_id,
        channel=1,
        enable=True,
        compensate=False,
        first_setting=True,
        confirm_legacy_reprogram=True,
    )
    data = ha.data[DOMAIN][entry.entry_id]
    assert [dose.volume_ml for dose in scheduled_doses(data, since, dt_util.now())] == [3]


def _midnight_program(volume_ml: float, frequency: int = 127, *, active: bool = True) -> dict:
    """Build an accepted single-dose program at midnight."""
    return {
        "active": active,
        "mode": "single",
        "frequency": frequency,
        "dose_per_day_ml": volume_ml,
        "points": [{"start_hour": 0, "start_minute": 0, "volume_ml": volume_ml}],
    }


async def test_upgrade_with_undated_daily_write(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """Only legacy pumps may still be inhibited through the next midnight slot."""
    from custom_components.chihiros.dose_estimate import scheduled_doses

    tomorrow = local_midnight + timedelta(days=1)
    end = tomorrow + timedelta(hours=20)
    for address, name in ((PUMP, "DYDOSE-test"), ("AA:BB:CC:00:00:24", "DYTDOS-test")):
        proxy.advertise(address, name, ScriptedResponder())
        record = _midnight_program(1)
        record.update(first_setting=False, monday_first_settings_written=True, mode="timer")
        record["points"].append({"start_hour": 20, "start_minute": 0, "volume_ml": 2})
        await _pump_store(ha, "programming", address).async_save({"channels": {"0": record}})
        entry = await _add_device(ha, address, pump_count=2)
        assert await ha.config_entries.async_reload(entry.entry_id)
        doses = scheduled_doses(ha.data[DOMAIN][entry.entry_id], local_midnight, end)
        expected = [end] if name == "DYDOSE-test" else [local_midnight + timedelta(hours=20), tomorrow, end]
        assert [dose.at for dose in doses] == expected


async def _assert_saved_schedule_estimates(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime, address: str, name: str, legacy: bool
) -> None:
    from custom_components.chihiros.dose_estimate import planned_daily_ml, scheduled_doses

    proxy.advertise(address, name, ScriptedResponder())
    start = local_midnight - timedelta(minutes=1)
    change = local_midnight + timedelta(hours=1)
    record = _midnight_program(5.19)
    record.update(
        mode="free",
        points=[
            {"start_hour": 0, "start_minute": 0, "duration_minutes": 31, "number": 3},
            {"start_hour": 0, "start_minute": 40, "duration_minutes": 30, "number": 1},
        ],
    )
    current = _midnight_program(5.19)
    current.update(mode="auto", points=[{"start_hour": 0, "start_minute": 5, "volume_ml": 0.22}])
    await _pump_store(ha, "programming", address).async_save(
        {
            "channels": {"0": current},
            "schedule_started": {"0": change.timestamp()},
            "schedule_history": [[0, start.timestamp(), change.timestamp(), record]],
        }
    )
    await _pump_store(ha, "containers", address).async_save(
        {"channels": [{"size_ml": 100, "filled_ml": 100, "refilled": start.isoformat()}]}
    )
    entry = await _add_device(ha, address, pump_count=2)
    assert await ha.config_entries.async_reload(entry.entry_id)
    data = ha.data[DOMAIN][entry.entry_id]
    doses = list(scheduled_doses(data, start, change + timedelta(minutes=6)))
    assert [dose.at for dose in doses] == [
        local_midnight + timedelta(minutes=minute)
        for minute in ([0, 15, 30, 40, 65] if legacy else [0, 10, 20, 40, 65])
    ]
    assert [dose.volume_ml for dose in doses] == pytest.approx([1.2] * 4 + [0.2] if legacy else [5.1 / 4] * 4 + [0.2])
    assert planned_daily_ml(record, legacy) == pytest.approx(4.8 if legacy else 5.1)
    assert planned_daily_ml(current, legacy) == pytest.approx(4.8)
    days = _entity(ha, entry, "sensor", "dosing_pump_1_container_days_left")
    assert float(ha.states.get(days).state) == pytest.approx(20.8)
    card = importlib.import_module(f"custom_components.{DOMAIN}.frontend")
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    assert card.device_entities(ha, er.async_get(ha).async_get(schedule).device_id)["legacy_pump"] is legacy


async def test_saved_schedule_estimates_use_pump_profile(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """Historical and current programs use the device's actual schedule arithmetic after reload."""
    for address, name, legacy in ((PUMP, "DYDOSE-test", True), ("AA:BB:CC:00:00:24", "DYTDOS-test", False)):
        await _assert_saved_schedule_estimates(ha, proxy, local_midnight, address, name, legacy)


def test_dosing_arithmetic_and_hacs_metadata() -> None:
    """Wire-tenths planned volumes, editability checks, and HACS min HA version hold."""
    from custom_components.chihiros.dose_estimate import planned_daily_ml
    from custom_components.chihiros.pump_schedule import _is_schedule_editable

    points = [{"start_hour": 8, "start_minute": 0, "volume_ml": 1.99}]
    for mode, expected in (("single", 3.1), ("timer", 1.9)):
        record = {"active": True, "frequency": 127, "mode": mode, "points": points, "dose_per_day_ml": 3.19}
        assert planned_daily_ml(record, True) == pytest.approx(expected)
        assert planned_daily_ml(record, False) == pytest.approx(1.9)

    assert not _is_schedule_editable(
        {"mode": "auto", "dose_per_day_ml": 4.7, "points": [{"start_hour": 0, "start_minute": 0}]}, 127
    )
    assert _is_schedule_editable(
        {"mode": "auto", "dose_per_day_ml": 4.8, "points": [{"start_hour": 0, "start_minute": 0, "volume_ml": 0.2}]},
        127,
    )
    assert _is_schedule_editable(
        {"mode": "auto", "dose_per_day_ml": 7.1, "points": [{"start_hour": 0, "start_minute": 0, "volume_ml": 0.2}]},
        127,
    )
    assert not _is_schedule_editable(
        {"mode": "auto", "dose_per_day_ml": 7.1, "points": [{"start_hour": 0, "start_minute": 0, "volume_ml": 0.3}]},
        127,
    )
    assert _is_schedule_editable(
        {
            "mode": "free",
            "dose_per_day_ml": 0.6,
            "points": [{"start_hour": 8, "start_minute": 0, "duration_minutes": 60, "number": 3}],
        },
        127,
    )

    hacs = json.loads((Path(__file__).resolve().parents[1] / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["homeassistant"] == "2025.11.0"


async def test_legacy_paused_schedule_rejects_duplicate_expanded_minutes(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Reject duplicate free slots before writing a paused schedule, but allow interleaving."""
    pump = ScriptedResponder()
    proxy.advertise(PUMP, "DYDOSE-test", pump)
    await _add_device(ha, PUMP, pump_count=2)
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError, match="distinct dose minutes"):
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            compensate=False,
            address=PUMP,
            channel=1,
            mode="free",
            daily_ml=4,
            active=False,
            points=[
                {"start": "08:00", "end": "09:00", "count": 3},
                {"start": "08:30", "end": "09:30", "count": 3},
            ],
        )
    assert pump.writes == before
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        address=PUMP,
        channel=1,
        mode="free",
        daily_ml=4,
        active=False,
        points=[
            {"start": "08:00", "end": "09:00", "count": 3},
            {"start": "08:32", "end": "09:30", "count": 3},
        ],
    )


async def test_fractional_custom_doses_survive_reload(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """Splitting 5.1 mL into 24 releases must not lose volume at each slot."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    since = local_midnight - timedelta(minutes=1)
    record = _midnight_program(5.1)
    record.update(
        mode="free",
        points=[{"start_hour": 0, "start_minute": 0, "duration_minutes": 240, "number": 24}],
    )
    await _pump_store(ha, "programming").async_save(
        {"channels": {"0": record}, "schedule_started": {"0": since.timestamp()}}
    )
    await _pump_store(ha, "daily_totals").async_save({"estimated_until": since.isoformat()})
    entry = await _add_device(ha, PUMP, pump_count=2)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    for suffix in ("dosing_daily_ul", "estimated_total"):
        assert ha.states.is_state(_entity(ha, entry, "sensor", f"dosing_pump_1_{suffix}"), "5.1")


async def test_migrate_split_container_before_catch_up(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """Preserve post-refill consumption once, even if the old refill write preceded the totals write."""
    since = local_midnight - timedelta(hours=2)
    for address, estimated_ul, expected in ((PUMP, 0, "97.5"), ("AA:BB:CC:00:00:24", 4000, "96.0")):
        proxy.advertise(address, "DYTDOS-test", ScriptedResponder())
        await _pump_store(ha, "programming", address).async_save(
            {"channels": {"0": _midnight_program(2.5)}, "schedule_started": {"0": since.timestamp()}}
        )
        await _pump_store(ha, "daily_totals", address).async_save(
            {"estimated_until": since.isoformat(), "container_estimated_ul": [estimated_ul]}
        )
        await _pump_store(ha, "containers", address).async_save(
            {
                "channels": [
                    {
                        "size_ml": 100,
                        "filled_ml": 100,
                        "estimate_baseline_ul": 2500,
                        "refilled": (since + timedelta(hours=1)).isoformat(),
                    }
                ]
            }
        )
        entry = await _add_device(ha, address, pump_count=2)
        await ha.async_block_till_done(wait_background_tasks=True)
        remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
        assert ha.states.is_state(remaining, expected)
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ha.states.is_state(remaining, expected)


async def test_pump_counts_only_programs_active_when_doses_were_due(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A replacement, a resume and a reset must preserve only releases from active intervals."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    yesterday = dt_util.start_of_local_day() - timedelta(days=1)
    since = yesterday - timedelta(minutes=1)
    frequency = 64 >> yesterday.weekday()
    await _pump_store(ha, "programming").async_save(
        {
            "channels": {
                "0": _midnight_program(2.5, frequency),
                "1": {**_midnight_program(3.0, frequency, active=False), "compensate": False},
                "2": _midnight_program(4.0, frequency),
            },
            "schedule_started": {"0": since.timestamp(), "2": since.timestamp()},
        }
    )
    totals_store = _pump_store(ha, "daily_totals")
    await totals_store.async_save({"estimated_until": dt_util.utcnow().isoformat()})
    entry = await _add_device(ha, PUMP, pump_count=4)

    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        entry_id=entry.entry_id,
        channel=1,
        mode="single",
        active=True,
        points=[{"start": "00:00", "ml": 9}],
        daily_ml=9,
        frequency=frequency,
        first_setting=True,
    )
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "dosing_pump_2_schedule"))
    await _call(ha, DOMAIN, "reset_dosing_channel", entry_id=entry.entry_id, channel=3)
    assert await ha.config_entries.async_unload(entry.entry_id)
    # Replay from a checkpoint predating all three accepted changes.
    await totals_store.async_save({"estimated_until": since.isoformat()})
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)

    for pump, expected in ((1, "2.5"), (2, "0.0"), (3, "4.0")):
        total = _entity(ha, entry, "sensor", f"dosing_pump_{pump}_estimated_total")
        today = _entity(ha, entry, "sensor", f"dosing_pump_{pump}_dosing_daily_ul")
        assert ha.states.is_state(total, expected)
        assert ha.states.is_state(today, "0.0")


async def test_pump_catch_up_separates_dates_and_keeps_container_progress(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime
) -> None:
    """Recover both dates in the estimate, only today's dose in the refilled container, and neither twice."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    yesterday = local_midnight - timedelta(days=1)
    since = yesterday - timedelta(minutes=1)
    await _pump_store(ha, "programming").async_save(
        {"channels": {"0": _midnight_program(2.5)}, "schedule_started": {"0": since.timestamp()}}
    )
    await _pump_store(ha, "daily_totals").async_save({"estimated_until": since.isoformat()})
    container_store = _pump_store(ha, "containers")
    refill = {
        "channels": [{"size_ml": 100, "filled_ml": 100, "refilled": (yesterday + timedelta(hours=1)).isoformat()}]
    }
    await container_store.async_save(refill)

    entry = await _add_device(ha, PUMP, pump_count=2)
    await ha.async_block_till_done(wait_background_tasks=True)
    today = _entity(ha, entry, "sensor", "dosing_pump_1_dosing_daily_ul")
    total = _entity(ha, entry, "sensor", "dosing_pump_1_estimated_total")
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    days_left = _entity(ha, entry, "sensor", "dosing_pump_1_container_days_left")
    assert ha.states.is_state(today, "2.5")
    assert ha.states.is_state(total, "5.0")
    assert ha.states.is_state(remaining, "97.5")
    assert ha.states.is_state(days_left, "39.0")

    assert await ha.config_entries.async_unload(entry.entry_id)
    # A stale pre-upgrade container file must not overwrite the newer atomic checkpoint.
    await container_store.async_save(refill)
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(today, "2.5")
    assert ha.states.is_state(total, "5.0")
    assert ha.states.is_state(remaining, "97.5")

    await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_1_container_refilled"))
    await _call(ha, DOMAIN, "dose_ml", entry_id=entry.entry_id, pump=1, ml=1)
    assert ha.states.is_state(today, "3.5")
    assert ha.states.is_state(total, "6.0")
    assert ha.states.is_state(remaining, "99.0")
    assert ha.states.is_state(days_left, "39.6")


async def test_pump_lifetime_counters_never_switch_sources(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The first hardware report starts a separate series without moving HA's estimate."""
    replies: list[bytes] = []
    ble = ScriptedResponder()
    ble.expect(165, 4, [4], respond=lambda _frame: replies)
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    today = _entity(ha, entry, "sensor", "dosing_pump_1_dosing_daily_ul")
    reported = _entity(ha, entry, "sensor", "dosing_pump_1_dosing_lifetime_ul")
    estimated = _entity(ha, entry, "sensor", "dosing_pump_1_estimated_total")
    await _call(ha, DOMAIN, "dose_ml", entry_id=entry.entry_id, pump=1, ml=1)
    assert ha.states.is_state(today, "1.0")
    assert ha.states.get(today).attributes["source"] == "home_assistant"
    assert ha.states.is_state(reported, "unknown")
    assert ha.states.is_state(estimated, "1.0")

    replies.append(_totals_frame(1000, 0))
    await ha.data[DOMAIN][entry.entry_id].coordinator.async_request_status()
    await ha.async_block_till_done()
    assert ha.states.is_state(reported, "100.0")
    assert ha.states.get(reported).attributes["source"] == "pump"
    assert ha.states.is_state(estimated, "1.0")


async def test_hidden_pump_container_survives_count_changes(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reducing the visible channel count must not erase hidden channel container data."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=4)
    liquid = _entity(ha, entry, "text", "dosing_pump_4_liquid")
    size = _entity(ha, entry, "number", "dosing_pump_4_container_size")
    remaining = _entity(ha, entry, "number", "dosing_pump_4_container_remaining")
    await _call(ha, "text", "set_value", entity_id=liquid, value="Iron")
    await _call(ha, "number", "set_value", entity_id=size, value=500)
    await _call(ha, "number", "set_value", entity_id=remaining, value=120)

    ha.config_entries.async_update_entry(entry, options={"pump_count": 2})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(
        ha,
        "number",
        "set_value",
        entity_id=_entity(ha, entry, "number", "dosing_pump_1_container_remaining"),
        value=20,
    )
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()

    ha.config_entries.async_update_entry(entry, options={"pump_count": 4})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    liquid = _entity(ha, entry, "text", "dosing_pump_4_liquid")
    size = _entity(ha, entry, "number", "dosing_pump_4_container_size")
    remaining = _entity(ha, entry, "number", "dosing_pump_4_container_remaining")
    assert ha.states.is_state(liquid, "Iron")
    assert ha.states.is_state(size, "500.0")
    assert ha.states.is_state(remaining, "120.0")


async def test_container_remaining_rejects_fractional_pump_and_sets_valid_size(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Fractional identifiers cannot select a channel; small initial amounts do not invent capacity."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    size = _entity(ha, entry, "number", "dosing_pump_1_container_size")
    with pytest.raises(vol.Invalid, match="whole number"):
        await _call(ha, DOMAIN, "dose_ml", entry_id=entry.entry_id, pump=1.5, ml=10)
    assert ha.states.is_state(remaining, "unknown")

    await _call(ha, "number", "set_value", entity_id=remaining, value=0)
    assert ha.states.is_state(remaining, "0.0")
    assert ha.states.is_state(size, "unknown")
    with pytest.raises(HomeAssistantError, match="Set the container size first"):
        await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_1_container_refilled"))
    remaining_2 = _entity(ha, entry, "number", "dosing_pump_2_container_remaining")
    await _call(ha, "number", "set_value", entity_id=remaining_2, value=0.5)
    assert ha.states.is_state(_entity(ha, entry, "number", "dosing_pump_2_container_size"), "unknown")
    assert ha.states.is_state(remaining_2, "0.5")


async def test_pump_channel_liquid_name_and_daily_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The liquid name is its own ``Pump N`` entity; schedules are set via ``set_dosing_schedule``."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    liquid = _entity(ha, entry, "text", "dosing_pump_1_liquid")
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    registry = er.async_get(ha)
    for domain, suffix in (
        ("button", "schedule_save"),
        ("select", "schedule_type"),
        ("select", "schedule_days"),
        ("time", "dose_time"),
        ("number", "daily_dose"),
        ("time", "timer_1_time"),
    ):
        assert registry.async_get_entity_id(domain, DOMAIN, f"{entry.unique_id}_dosing_pump_1_{suffix}") is None

    programming = ha.data[DOMAIN][entry.entry_id].dosing_programming

    await _call(ha, "text", "set_value", entity_id=liquid, value="P. Carbo")
    assert ha.states.is_state(liquid, "P. Carbo")
    assert ha.states.get(liquid).attributes["friendly_name"].endswith("Pump 1")
    assert ha.states.get(remaining).attributes["friendly_name"].endswith("Pump 1 container remaining")
    assert ha.states.is_state(schedule, "off")
    assert "assumed_state" not in ha.states.get(schedule).attributes

    writes_before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="Save the pump schedule"):
        await _call(ha, "switch", "turn_on", entity_id=schedule)
    assert ble.writes == writes_before
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:30", "ml": 2.5}],
        daily_ml=2.5,
        active=False,
    )
    assert ha.states.is_state(schedule, "off")
    await _call(ha, "switch", "turn_on", entity_id=schedule)
    record = programming.channels[0]
    assert (record["active"], record["mode"], record["dose_per_day_ml"]) == (True, "single", 2.5)
    assert (record["points"][0]["start_hour"], record["points"][0]["start_minute"]) == (8, 30)
    assert ha.states.is_state(schedule, "on")
    assert registry.async_get(schedule).entity_category is None

    await _call(ha, "switch", "turn_off", entity_id=schedule)
    assert programming.channels[0]["active"] is False
    await _call(ha, "switch", "turn_on", entity_id=schedule)
    assert programming.channels[0]["mode"] == "single"


async def test_container_units_under_us_customary_and_extra_slot_retention(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Container units stay in mL under US Customary and oversized service schedules are not editable."""
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    ha.config.units = US_CUSTOMARY_SYSTEM
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    size = _entity(ha, entry, "number", "dosing_pump_1_container_size")
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    days_left = _entity(ha, entry, "sensor", "dosing_pump_1_container_days_left")
    await _call(ha, "number", "set_value", entity_id=size, value=500)
    await _call(ha, "number", "set_value", entity_id=remaining, value=250)
    assert ha.states.get(size).attributes["unit_of_measurement"] == "mL"
    assert ha.states.get(remaining).attributes["unit_of_measurement"] == "mL"
    assert ha.states.get(remaining).attributes["percent"] == 50
    await _call(ha, "number", "set_value", entity_id=remaining, value=0)
    assert ha.states.is_state(days_left, "0.0")

    points = [{"start": f"{hour:02d}:00", "ml": 1.0} for hour in range(5)]
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        address=PUMP,
        channel=1,
        mode="timer",
        points=points,
        daily_ml=5,
        active=True,
    )
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    assert ha.states.get(schedule).attributes["schedule_editable"] is False
    assert len(ha.data[DOMAIN][entry.entry_id].dosing_programming.channels[0]["points"]) == 5


async def test_legacy_sunday_first_upgrade_seeds_monday_and_estimates_on_monday(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unmigrated v0.19.4 DYDOSE Sunday-first masks map Mon (0x20) to Mon, not Tue."""
    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(PUMP, "DYDOSE-test", ScriptedResponder())
    await _pump_store(ha, "programming").async_save(
        {
            "channels": {
                "0": {
                    "active": True,
                    "mode": "single",
                    "frequency": 0x20,
                    "frequency_sunday_first": True,
                    "dose_per_day_ml": 2.0,
                    "points": [{"start_hour": 9, "start_minute": 0, "volume_ml": 2.0}],
                }
            }
        }
    )
    entry = await _add_device(ha, PUMP, pump_count=2)
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    assert ha.states.get(switch).attributes["saved_schedule"]["frequency"] == 0x40
    data = ha.data[DOMAIN][entry.entry_id]
    # 2026-01-05 is a Monday in UTC.
    mon_start = datetime(2026, 1, 5, 0, 0, tzinfo=dt_util.UTC)
    tue_end = datetime(2026, 1, 6, 23, 59, tzinfo=dt_util.UTC)
    period_start = mon_start.timestamp()
    data.dosing_programming.history._started[0] = period_start
    doses = list(scheduled_doses(data, mon_start, tue_end))
    assert [dose.at.date().isoformat() for dose in doses] == ["2026-01-05"]


async def test_overnight_free_window_counts_post_midnight_dose(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Overnight free-mode windows still count doses after 00:00 when catch-up starts at midnight."""
    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        compensate=False,
        entry_id=entry.entry_id,
        channel=1,
        mode="free",
        daily_ml=3.0,
        active=True,
        points=[{"start": "23:00", "end": "02:00", "count": 3}],
    )
    data = ha.data[DOMAIN][entry.entry_id]
    tz = dt_util.DEFAULT_TIME_ZONE
    day1_start = datetime(2026, 1, 5, 22, 0, tzinfo=tz)
    midnight = datetime(2026, 1, 6, 0, 0, tzinfo=tz)
    day2_end = datetime(2026, 1, 6, 3, 0, tzinfo=tz)
    data.dosing_programming.history._started[0] = day1_start.timestamp()
    doses = list(scheduled_doses(data, midnight, day2_end))
    assert [dose.at.strftime("%Y-%m-%d %H:%M") for dose in doses] == ["2026-01-06 01:00"]


async def test_dosing_volume_alert_compensate_color_and_reset_total(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Volume alerts stay separate from programming; compensate and channel color guards behave correctly."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")

    with pytest.raises(HomeAssistantError):
        await _call(ha, DOMAIN, "set_volume_alert", entry_id=entry.entry_id, channel=4, enabled=False)
    await _call(ha, DOMAIN, "set_volume_alert", entry_id=entry.entry_id, channel=1, enabled=False)
    assert ha.states.get(schedule).attributes["volume_alert"] is False
    assert 0 not in ha.data[DOMAIN][entry.entry_id].dosing_programming.channels

    await _call(ha, DOMAIN, "set_channel_active", entry_id=entry.entry_id, channel=1, enable=False, compensate=True)
    assert ha.states.get(schedule).attributes["compensate"] is True
    await _call(ha, DOMAIN, "set_channel_active", entry_id=entry.entry_id, channel=1, compensate=False)
    assert _payloads(ble, 32)[-1] == "00 00 00"
    assert ha.states.is_state(schedule, "off")

    await _call(ha, DOMAIN, "reset_dosing_channel", entry_id=entry.entry_id, channel=1)
    assert ha.states.get(schedule).attributes["volume_alert"] is False

    assert ha.states.get(schedule).attributes["last_sent_color"] is None
    await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=entry.entry_id, channel=1, color=14)
    assert any(frame[5] == 59 and frame[6:8] == bytes([0, 14]) for frame in ble.writes)
    assert ha.states.get(schedule).attributes["last_sent_color"] == 14
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(schedule).attributes["last_sent_color"] == 14
    ble.writes.clear()
    await _call(ha, DOMAIN, "reset_total_dosed", entry_id=entry.entry_id, channel=1)
    assert any((frame[0], frame[5], frame[6]) == (0xA5, 5, 21) for frame in ble.writes)
    assert any((frame[0], frame[5], frame[6]) == (0xA5, 4, 4) for frame in ble.writes)

    legacy_addr = "AA:BB:CC:00:00:14"
    proxy.advertise(legacy_addr, "DYDOSE-test", ScriptedResponder())
    legacy_entry = await _add_device(ha, legacy_addr, pump_count=2)
    with pytest.raises(HomeAssistantError, match="DYDOSE"):
        await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=legacy_entry.entry_id, channel=1, color=1)


async def _assert_dosing_color_storage_retry(
    ha: HomeAssistant, proxy: PeripheralProxy, address: str, intervening_save: bool
) -> None:
    ble = ScriptedResponder()
    proxy.advertise(address, "DYTDOS-test", ble)
    entry = await _add_device(ha, address, pump_count=2)
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    path = Path(_pump_store(ha, "programming", address).path)
    path.parent.mkdir(exist_ok=True)
    path.unlink(missing_ok=True)
    path.mkdir()
    try:
        with pytest.raises(HomeAssistantError) as failure:
            await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=entry.entry_id, channel=1, color=14)
        assert failure.value.translation_key == "pump_color_not_saved"
        assert any(frame[5] == 59 and frame[6:8] == bytes([0, 14]) for frame in ble.writes)
        assert ha.states.get(schedule).attributes["last_sent_color"] == 14
    finally:
        path.rmdir()

    if intervening_save:
        await _call(ha, DOMAIN, "set_volume_alert", entry_id=entry.entry_id, channel=2, enabled=False)
    ble.writes.clear()
    await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=entry.entry_id, channel=1, color=14)
    assert not any(frame[5] == 59 for frame in ble.writes)
    await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=entry.entry_id, channel=1, color=14)
    assert any(frame[5] == 59 and frame[6:8] == bytes([0, 14]) for frame in ble.writes)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(schedule).attributes["last_sent_color"] == 14


async def test_dosing_color_retries_failed_storage_without_sending_again(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A failed save is distinct from a failed pump command, and retry only writes storage."""
    for address, intervening_save in ((PUMP, False), ("AA:BB:CC:00:00:24", True)):
        await _assert_dosing_color_storage_retry(ha, proxy, address, intervening_save)


async def test_malformed_dosing_channel_colors_ignored_on_load(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Malformed channel_colors entries in dosing programming storage are safely ignored on load."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    schedule_1 = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    schedule_2 = _entity(ha, entry, "switch", "dosing_pump_2_schedule")
    cases = (
        ("invalid", None, None),
        (["0", 14], None, None),
        ({"bad": 1, "-1": 2, "0": True, "1": "14"}, None, None),
        ({"0": 1.5, "1": None}, None, None),
        ({"0": 14, "bad": 1, "1": False, "2": "red", "3": 7.0}, 14, None),
    )
    for raw_colors, expected_ch1, expected_ch2 in cases:
        await _pump_store(ha, "programming").async_save({"channel_colors": raw_colors})
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done()
        assert ha.states.get(schedule_1).attributes["last_sent_color"] == expected_ch1
        assert ha.states.get(schedule_2).attributes["last_sent_color"] == expected_ch2


async def test_fake_dosing_responder_ignores_dosing_set_frames_for_counters() -> None:
    """DosingFakeResponder counts 5-byte manual doses, not 6-byte dosingSet frames."""
    from custom_components.chihiros.fake import create_fake_device

    pump = create_fake_device("FA:CE:C0:00:00:04", pump_count=2)
    await pump.apply_dosing_settings(0, 5.0, 127, is_first_setting=False)
    await pump.query_dosed_totals()
    await pump.query_dosed_today()
    assert pump.last_dosing_totals_notification.total_dosed_ul[0] == 0
    assert pump.last_dosing_daily_notification.dose_use_in_day_ul[0] == 0

    await pump.dose_ml(0, 1.5, extra=True)
    await pump.query_dosed_totals()
    await pump.query_dosed_today()
    assert pump.last_dosing_totals_notification.total_dosed_ul[0] == 1500
    assert pump.last_dosing_daily_notification.dose_use_in_day_ul[0] == 1500


async def test_container_malformed_refilled_timestamp_is_normalized_to_none(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Unparseable persisted container refill timestamps are not exposed verbatim."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    await _pump_store(ha, "daily_totals").async_save(
        {
            "date": dt_util.now().date().isoformat(),
            "containers": {"channels": [{"size_ml": 250, "filled_ml": 250, "refilled": "not-a-timestamp"}]},
        }
    )
    entry = await _add_device(ha, PUMP, pump_count=2)
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    assert float(ha.states.get(remaining).state) == 250.0
    assert ha.states.get(remaining).attributes["refilled"] is None


async def test_scheduled_doses_bisect_and_dst_fallback_boundaries(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Normal 24-hour days (bisect fast path) and DST transition days yield exact slot boundaries."""
    from zoneinfo import ZoneInfo

    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    data = ha.data[DOMAIN][entry.entry_id]
    berlin = ZoneInfo("Europe/Berlin")
    original_tz = dt_util.DEFAULT_TIME_ZONE
    try:
        dt_util.set_default_time_zone(berlin)
        await data.dosing_programming.async_record(
            0,
            {
                "active": True,
                "mode": "timer",
                "frequency": 127,
                "points": [
                    {"start_hour": 1, "start_minute": 30, "volume_ml": 1.0},
                    {"start_hour": 3, "start_minute": 30, "volume_ml": 2.0},
                    {"start_hour": 8, "start_minute": 0, "volume_ml": 3.0},
                ],
            },
        )
        # Standard 24h day: interval (01:30, 08:00] excludes 01:30 and includes 03:30 and 08:00.
        normal_start = datetime(2026, 3, 28, 1, 30, tzinfo=berlin)
        normal_end = datetime(2026, 3, 28, 8, 0, tzinfo=berlin)
        data.dosing_programming.history._started[0] = (normal_start - timedelta(hours=2)).timestamp()
        normal_doses = list(scheduled_doses(data, normal_start, normal_end))
        assert [(d.at.hour, d.at.minute, d.volume_ml) for d in normal_doses] == [(3, 30, 2.0), (8, 0, 3.0)]

        # Spring-forward DST day in Europe/Berlin (2026-03-29, 23-hour day): fallback path runs accurately.
        dst_start = datetime(2026, 3, 29, 1, 0, tzinfo=berlin)
        dst_end = datetime(2026, 3, 29, 8, 0, tzinfo=berlin)
        data.dosing_programming.history._started[0] = (dst_start - timedelta(hours=2)).timestamp()
        dst_doses = list(scheduled_doses(data, dst_start, dst_end))
        assert [(d.at.hour, d.at.minute, d.volume_ml) for d in dst_doses] == [
            (1, 30, 1.0),
            (3, 30, 2.0),
            (8, 0, 3.0),
        ]
    finally:
        dt_util.set_default_time_zone(original_tz)
