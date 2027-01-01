"""Home Assistant integration journeys for CO2 controllers, overrides, and light linking."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event as ThreadEvent

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from bleak.exc import BleakError  # noqa: E402
from ha_harness import (  # noqa: E402
    APRO_CO2,
    CO2,
    DOMAIN,
    LIGHT,
    _add_device,
    _call,
    _entity,
    _payloads,
    _running_ha,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.components.bluetooth import async_register_scanner  # noqa: E402
from homeassistant.config_entries import ConfigEntry, ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant, callback  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers.event import async_track_state_change_event  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402
from custom_components.chihiros.const import PERIODIC_SYNC_RECONNECT_MIN_OUTAGE  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_fake_co2_schedule_through_device_picker(tmp_path: Path) -> None:
    """All simulated controllers expose a single schedule switch backed by set_co2_schedule."""
    old_value = os.environ.get("CHIHIROS_FAKE_DEVICES")
    os.environ["CHIHIROS_FAKE_DEVICES"] = "1"
    try:
        async with _running_ha(tmp_path) as hass:
            for address in ("FA:CE:C0:00:00:11", "FA:CE:C0:00:00:12", "FA:CE:C0:00:00:13"):
                entry = await _add_device(hass, address)
                switch = _entity(hass, entry, "switch", "co2_schedule")
                assert hass.states.is_state(switch, "off")
                await _replace_co2(
                    hass,
                    entry,
                    [_co2_row(1, "09:00", "17:00", False)],
                    [_co2_row(1, "12:30", "18:45", False)],
                )
                await _call(hass, "switch", "turn_on", entity_id=switch)
                assert hass.states.is_state(switch, "on")

                assert await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                assert hass.states.is_state(switch, "on")
                assert hass.states.get(switch).attributes["periods"] == [_co2_row(1, "12:30", "18:45", True)]
                await _call(hass, "switch", "turn_off", entity_id=switch)
                assert hass.states.is_state(switch, "off")
    finally:
        if old_value is None:
            os.environ.pop("CHIHIROS_FAKE_DEVICES", None)
        else:
            os.environ["CHIHIROS_FAKE_DEVICES"] = old_value


async def _enable_co2_sync(ha: HomeAssistant, entry, mode: str = "both") -> None:
    ha.config_entries.async_update_entry(entry, options={**entry.options, "periodic_sync": mode})


async def _assert_co2_schedule_switch_lifecycle(
    ha: HomeAssistant, proxy: PeripheralProxy, address: str, prefix: str, replays: bool
) -> None:
    ble = ScriptedResponder()
    proxy.advertise(address, f"{prefix}-test", ble)
    entry = await _add_device(ha, address)
    await _enable_co2_sync(ha, entry)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    assert ha.states.is_state(switch, "off") and ble.writes == []

    await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], [_co2_row(1, "12:30", "19:00", False)])
    assert ble.writes == []
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["0c 1e 64", "13 00 00"]
    assert _payloads(ble, 1) == ["0c 1e 13 00 01"]
    assert ha.states.is_state(switch, "on") and "assumed_state" not in ha.states.get(switch).attributes

    await _call(ha, "switch", "turn_off", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 64", "13 00 00", "0c 1e 6f", "13 00 6f"]
    ble.writes.clear()
    await _replace_co2(ha, entry, [_co2_row(1, "12:30", "19:00", False)], [_co2_row(1, "12:30", "18:45", False)])
    assert ha.states.is_state(switch, "off")
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "12:30", "18:45", False)]
    assert ble.writes == []
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 64", "12 2d 00"] and _payloads(ble, 1) == ["0c 1e 12 2d 01"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "12:30", "18:45", True)]
    # Reloading an already-started entry does not trigger an unexpected write.
    assert ble.writes == []

    # A real outage (>= 2 min) replays on volatile controllers and syncs only the clock on DYCO2.
    proxy.expire(address, f"{prefix}-test")
    scheduler = ha.data[DOMAIN][entry.entry_id].periodic_sync
    scheduler._unavailable_since = dt_util.utcnow() - datetime.timedelta(minutes=2)
    proxy.advertise(address, f"{prefix}-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert len(_payloads(ble, 9)) == 1
    if replays:
        assert _payloads(ble, 5) == ["07 ff ff"] and _payloads(ble, 22) == ["0c 1e 64", "12 2d 00"]
        assert _payloads(ble, 1) == ["0c 1e 12 2d 01"]
    else:
        assert _payloads(ble, 22) == []

    ble.writes.clear()
    await _call(ha, "switch", "toggle", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 6f", "12 2d 6f"] and _payloads(ble, 1) == ["0c 1e 12 2d 00"]
    assert ha.states.is_state(switch, "off")
    ble.writes.clear()
    for invalid_start in ("18:45", "21:00"):
        with pytest.raises(HomeAssistantError, match="Start Time must be before End Time"):
            await _replace_co2(
                ha,
                entry,
                [_co2_row(1, "12:30", "18:45", False)],
                [_co2_row(1, invalid_start, "18:45", False)],
            )
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "12:30", "18:45", False)] and ble.writes == []


async def test_co2_schedule_switch_writes_restores_and_resyncs(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Restore the saved setting for all models without rewriting unverified slots on startup."""
    cases = ((CO2, "DYPCO2", True), ("AA:BB:CC:00:00:21", "DYAPRCO2", True), ("AA:BB:CC:00:00:22", "DYCO2", False))
    for address, prefix, replays in cases:
        await _assert_co2_schedule_switch_lifecycle(ha, proxy, address, prefix, replays)


async def test_co2_schedule_survives_restart_while_unreachable(tmp_path: Path) -> None:
    """A saved active schedule survives an unavailable shutdown and returns when the controller does."""
    ble = ScriptedResponder()
    name = "DYPCO2-test"
    async with _running_ha(tmp_path) as ha:
        adapter = PeripheralProxy()
        cancel = async_register_scanner(ha, adapter)
        try:
            adapter.advertise(CO2, name, ble)
            entry = await _add_device(ha, CO2)
            await _enable_co2_sync(ha, entry)
            entry_id = entry.entry_id
            switch = _entity(ha, entry, "switch", "co2_schedule")
            await _replace_co2(
                ha,
                entry,
                [_co2_row(1, "09:00", "17:00", False)],
                [_co2_row(1, "11:30", "19:30", False)],
            )
            await _call(ha, "switch", "turn_on", entity_id=switch)
            adapter.expire(CO2, name)
            assert ha.states.is_state(switch, "unavailable")
        finally:
            cancel()

    ble.writes.clear()
    async with _running_ha(tmp_path) as ha:
        entry = ha.config_entries.async_get_entry(entry_id)
        assert entry.state is not ConfigEntryState.LOADED
        saved = await Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry_id}", atomic_writes=True).async_load()
        assert saved["rows"]["1"] == {"enabled": True, "start": "11:30", "end": "19:30"}
        assert ble.writes == []
        adapter = PeripheralProxy()
        cancel = async_register_scanner(ha, adapter)
        try:
            adapter.advertise(CO2, name, ble)
            await ha.async_block_till_done(wait_background_tasks=True)
            if entry.state is not ConfigEntryState.LOADED:
                assert await ha.config_entries.async_setup(entry_id)
                await ha.async_block_till_done(wait_background_tasks=True)
            assert ha.states.is_state(switch, "on")
            assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "11:30", "19:30", True)]
            assert len(_payloads(ble, 9)) == 1
            assert _payloads(ble, 22) == ["0b 1e 64", "13 1e 00"]
        finally:
            cancel()


async def test_co2_manage_multiple_schedule_rows(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Migrate a single window, manage rows via service, drop obsolete entities, and expose options."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    registry = er.async_get(ha)
    obsolete = [
        ("time", f"{entry.unique_id}_co2_start"),
        ("time", f"{entry.unique_id}_co2_end"),
        ("switch", f"{entry.unique_id}_co2_schedule_2"),
        ("time", f"{entry.unique_id}_co2_start_2"),
        ("time", f"{entry.unique_id}_co2_end_2"),
    ]
    for domain, uid in obsolete:
        registry.async_get_or_create(domain, DOMAIN, uid, config_entry=entry)

    saved = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    await saved.async_save({"enabled": True, "start": "09:00", "end": "11:00", "needs_clear": False})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    for domain, uid in obsolete:
        assert registry.async_get_entity_id(domain, DOMAIN, uid) is None
    assert ha.states.is_state(switch, "on")
    assert ble.writes == []

    options_result = await ha.config_entries.options.async_init(entry.entry_id)
    assert options_result["type"] is FlowResultType.FORM
    assert options_result["step_id"] == "periodic_sync"
    assert options_result["data_schema"]({}) == {
        "periodic_sync": "full",
        "periodic_sync_triggers": ["daily", "reconnect"],
        "periodic_sync_time": "03:17",
        "periodic_sync_min_outage_minutes": 2,
    }

    ble.writes.clear()
    await _replace_co2(
        ha,
        entry,
        [_co2_row(1, "09:00", "11:00", True)],
        [_co2_row(1, "09:00", "11:00", True), {"start": "11:00", "end": "14:00", "enabled": False}],
    )
    assert ha.states.get(switch).attributes["friendly_name"].endswith("CO2 schedule")
    assert ha.states.get(switch).attributes["periods"] == [
        _co2_row(1, "09:00", "11:00", True),
        _co2_row(2, "11:00", "14:00", False),
    ]
    with pytest.raises(HomeAssistantError, match="must not overlap or share endpoints"):
        await _call(ha, "switch", "turn_on", entity_id=switch)
    assert ble.writes == []

    await _replace_co2(
        ha,
        entry,
        [_co2_row(1, "09:00", "11:00", True), _co2_row(2, "11:00", "14:00", False)],
        [_co2_row(1, "09:00", "11:00", True), _co2_row(2, "13:00", "14:00", True)],
    )
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 64", "0b 00 00", "0d 00 64", "0e 00 00"]
    assert ha.states.is_state(switch, "on")

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "on")
    assert len(ha.states.get(switch).attributes["periods"]) == 2
    assert ble.writes == []
    await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 64", "0b 00 00", "0d 00 64", "0e 00 00"]

    ble.writes.clear()
    await _replace_co2(
        ha,
        entry,
        [_co2_row(1, "09:00", "11:00", True), _co2_row(2, "13:00", "14:00", True)],
        [_co2_row(2, "13:00", "14:00", True)],
    )
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(2, "13:00", "14:00", True)]
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 6f", "0b 00 6f", "0d 00 64", "0e 00 00"]


async def _replace_co2(ha: HomeAssistant, entry: ConfigEntry, expected: list[dict], periods: list[dict]) -> None:
    await _call(ha, DOMAIN, "set_co2_schedule", entry_id=entry.entry_id, expected=expected, periods=periods)


def _co2_row(row_id: int, start: str, end: str, enabled: bool) -> dict:
    return {"row_id": row_id, "start": start, "end": end, "enabled": enabled}


async def test_co2_service_replaces_active_rows_and_preserves_ids(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Replace active windows once, retaining the single switch identity and monotonic row IDs."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    original = _co2_row(1, "09:00", "17:00", True)
    edited = _co2_row(1, "10:00", "12:00", True)
    second = _co2_row(2, "14:00", "16:00", True)
    ble.writes.clear()

    await _replace_co2(ha, entry, [original], [edited, {k: v for k, v in second.items() if k != "row_id"}])
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f", "0a 00 64", "0c 00 00", "0e 00 64", "10 00 00"]
    assert _entity(ha, entry, "switch", "co2_schedule") == switch
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [edited, second]

    store = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    saved = await store.async_load()
    assert saved["rows"] == {
        "1": {"start": "10:00", "end": "12:00", "enabled": True},
        "2": {"start": "14:00", "end": "16:00", "enabled": True},
    }
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert _entity(ha, entry, "switch", "co2_schedule") == switch
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [edited, second]

    ble.writes.clear()
    await _replace_co2(ha, entry, [second, edited], [second])
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [second]
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert "0a 00 6f" in _payloads(ble, 22)
    assert "0c 00 6f" in _payloads(ble, 22)

    ble.writes.clear()
    third = _co2_row(3, "18:00", "19:00", False)
    await _replace_co2(ha, entry, [second], [second, {k: v for k, v in third.items() if k != "row_id"}])
    assert ble.writes == []
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [second, third]
    assert set((await store.async_load())["rows"]) == {"2", "3"}

    await _replace_co2(ha, entry, [third, second], [])
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert "0e 00 6f" in _payloads(ble, 22)
    assert "10 00 6f" in _payloads(ble, 22)
    assert ha.states.is_state(switch, "off")
    assert ha.states.get(switch).attributes["periods"] == []
    with pytest.raises(HomeAssistantError, match="Add at least one CO2 period"):
        await _call(ha, "switch", "turn_on", entity_id=switch)
    assert (await store.async_load())["rows"] == {}
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert (await store.async_load())["rows"] == {}
    ble.writes.clear()
    await _replace_co2(ha, entry, [], [{"start": "08:00", "end": "09:00", "enabled": False}])
    assert ble.writes == []
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(4, "08:00", "09:00", False)]
    assert ha.states.is_state(switch, "off")


async def test_co2_service_stages_disabled_rows_without_ble(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Disabled edits, including overlap with active windows, only change local state."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    active = _co2_row(1, "09:00", "17:00", True)
    draft = _co2_row(2, "10:00", "11:00", False)
    ble.writes.clear()
    await _replace_co2(ha, entry, [active], [active])
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 64", "11 00 00"]
    ble.writes.clear()
    await _replace_co2(ha, entry, [active], [active, {"start": "10:00", "end": "11:00", "enabled": False}])
    changed = _co2_row(2, "12:00", "13:00", False)
    await _replace_co2(ha, entry, [draft, active], [changed, active])
    assert ble.writes == []
    assert ha.states.get(switch).attributes["periods"] == [active, changed]
    assert ha.states.is_state(switch, "on")
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.get(switch).attributes["periods"] == [active, changed]
    assert ha.states.is_state(switch, "on")


async def test_co2_service_rejects_invalid_and_stale_replacements(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reject invalid desired rows and stale expected snapshots without touching entities or BLE."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    before = ha.states.get(switch).attributes["periods"]
    ble.writes.clear()

    invalid_periods = (
        [_co2_row(1, "09:00", "12:00", True), {"start": "11:00", "end": "13:00", "enabled": True}],
        [_co2_row(1, "09:00", "12:00", True), {"start": "12:00", "end": "13:00", "enabled": True}],
        [_co2_row(1, "09:00", "09:00", False)],
        [_co2_row(1, "21:00", "02:00", False)],
        [_co2_row(1, "24:00", "25:00", False)],
        [_co2_row(1, "09:00", "17:00", False)] + [{"start": "10:00", "end": "11:00", "enabled": False}] * 5,
        [_co2_row(99, "09:00", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", False), _co2_row(1, "18:00", "19:00", False)],
    )
    for periods in invalid_periods:
        with pytest.raises((HomeAssistantError, vol.Invalid)):
            await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], periods)

    stale_expected = (
        [],
        [_co2_row(1, "09:01", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", True)],
        [_co2_row(2, "09:00", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", False)] * 2,
    )
    for expected in stale_expected:
        with pytest.raises((HomeAssistantError, vol.Invalid)):
            await _replace_co2(ha, entry, expected, [_co2_row(1, "10:00", "11:00", True)])

    assert ble.writes == [] and ha.states.get(switch).attributes["periods"] == before


async def test_co2_service_storage_failure_preserves_active_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed journal save cannot touch the controller or publish an edit."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    path = Path(ha.config.path(".storage", f"{DOMAIN}.co2_schedule.{entry.entry_id}"))
    backup = path.with_suffix(".backup")
    path.rename(backup)
    path.mkdir()
    ble.writes.clear()
    try:
        with pytest.raises(HomeAssistantError):
            await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", True)], [_co2_row(1, "10:00", "12:00", True)])
        assert ble.writes == []
        assert ha.states.is_state(switch, "on")
        assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "09:00", "17:00", True)]
    finally:
        path.rmdir()
        backup.rename(path)


async def test_co2_service_interrupted_replace_recovers_all_windows(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An uncertain replace blocks further edits until every old and attempted window is cleared."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    first = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=first)
    old = _co2_row(1, "09:00", "17:00", True)
    changed = _co2_row(1, "10:00", "12:00", True)
    clear_available = False
    interrupted = False

    def fail_second(_frame: bytes) -> list[bytes]:
        nonlocal interrupted
        interrupted = True
        raise BleakError("interrupted replacement")

    def clear_old(_frame: bytes) -> list[bytes]:
        if interrupted and not clear_available:
            raise BleakError("cleanup unavailable")
        return []

    ble.expect(90, 22, [14, 0, 0x64], respond=fail_second)
    ble.expect(90, 22, [9, 0, 0x6F], respond=clear_old)
    ble.writes.clear()
    with pytest.raises(HomeAssistantError):
        await _replace_co2(ha, entry, [old], [changed, {"start": "14:00", "end": "16:00", "enabled": True}])
    store = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    saved = await store.async_load()
    assert {tuple(window) for window in saved["pending_clear"]} == {
        ("09:00", "17:00"),
        ("10:00", "12:00"),
        ("14:00", "16:00"),
    }
    assert ha.states.is_state(first, "unknown")
    assert ha.states.get(first).attributes["needs_recovery"] is True
    ble.writes.clear()
    with pytest.raises((HomeAssistantError, vol.Invalid)):
        await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], [])
    assert ble.writes == []
    assert (await store.async_load())["pending_clear"] == saved["pending_clear"]

    clear_available = True
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert set(_payloads(ble, 1)) == {"09 00 11 00 00", "0a 00 0c 00 00", "0e 00 10 00 00"}
    assert (await store.async_load())["pending_clear"] is None
    assert ha.states.is_state(first, "off")
    assert ha.states.get(first).attributes["needs_recovery"] is False


async def test_co2_service_accepts_legacy_excess_in_expected(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A legacy six-row snapshot can be reduced to the current five-row limit."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    rows = [_co2_row(i, f"{i:02}:00", f"{i:02}:30", False) for i in range(1, 7)]
    store = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    await store.async_save(
        {
            "rows": {str(row["row_id"]): {k: v for k, v in row.items() if k != "row_id"} for row in rows},
            "next_row": 7,
            "pending_clear": None,
        }
    )
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    ble.writes.clear()
    await _replace_co2(ha, entry, list(reversed(rows)), rows[:5])
    assert ble.writes == []
    assert set((await store.async_load())["rows"]) == {"1", "2", "3", "4", "5"}


async def _assert_co2_resync(
    ha: HomeAssistant, proxy: PeripheralProxy, address: str, prefix: str, replays: bool
) -> None:
    name = f"{prefix}-test"
    ble = ScriptedResponder()
    proxy.advertise(address, name, ble)
    entry = await _add_device(ha, address)
    await _enable_co2_sync(ha, entry)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)

    ble.writes.clear()
    proxy.expire(address, name)
    assert ha.states.is_state(switch, "unavailable")
    if replays:
        # Short Bluetooth blip (< 2 min) does not replay.
        proxy.advertise(address, name, ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ble.writes == []
        # Outage >= 2 min replays enabled windows.
        proxy.expire(address, name)
        ha.data[DOMAIN][entry.entry_id].periodic_sync._unavailable_since = (
            dt_util.utcnow() - PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
        )
        proxy.advertise(address, name, ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ha.states.is_state(switch, "on") and len(_payloads(ble, 9)) == 1
        assert _payloads(ble, 5) == ["07 ff ff"] and _payloads(ble, 22) == ["09 00 64", "11 00 00"]
    else:
        # DYCO2 offers only off/clock, so legacy on_reconnect normalizes to clock-only.
        proxy.advertise(address, name, ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ha.states.is_state(switch, "on") and ble.writes == []
        proxy.expire(address, name)
        ha.data[DOMAIN][entry.entry_id].periodic_sync._unavailable_since = (
            dt_util.utcnow() - PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
        )
        proxy.advertise(address, name, ble)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert len(_payloads(ble, 9)) == 1 and _payloads(ble, 22) == []

    ble.writes.clear()
    proxy.advertise(address, name, ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []


async def test_co2_resync_on_return_of_availability(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Returning controllers get only the clock unless slot loss is known."""
    for address, prefix, replays in ((CO2, "DYPCO2", True), ("AA:BB:CC:00:00:22", "DYCO2", False)):
        await _assert_co2_resync(ha, proxy, address, prefix, replays)


async def test_co2_time_edit_and_recovery_during_turn_off_stay_off(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Service edits and a reconnect queued behind disabling must not reactivate the valve."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], [_co2_row(1, "12:30", "19:00", False)])
    await _call(ha, "switch", "turn_on", entity_id=switch)

    ble.writes.clear()
    pause = proxy.pause_write(CO2, 5)
    turn_off = asyncio.create_task(ha.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True))
    try:
        await pause.wait(timeout=2)
        proxy.expire(CO2, "DYPCO2-test")
        assert ha.states.is_state(switch, "unavailable")
        proxy.advertise(CO2, "DYPCO2-test", ble)
        edit = asyncio.create_task(
            _replace_co2(ha, entry, [_co2_row(1, "12:30", "19:00", False)], [_co2_row(1, "13:15", "19:00", False)])
        )
        await asyncio.sleep(0)
    finally:
        pause.release.set()
    await asyncio.gather(turn_off, edit)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "off")
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "13:15", "19:00", False)]
    assert _payloads(ble, 22) == ["0c 1e 6f", "13 00 6f"]


async def test_co2_unload_cancels_inflight_startup_replay(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Unloading cancels replay and clears slots after the reset may have landed."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)

    ble.writes.clear()
    pause = proxy.pause_write(CO2, 22)
    try:
        proxy.expire(CO2, "DYPCO2-test")
        ha.data[DOMAIN][entry.entry_id].periodic_sync._unavailable_since = (
            dt_util.utcnow() - PERIODIC_SYNC_RECONNECT_MIN_OUTAGE
        )
        proxy.advertise(CO2, "DYPCO2-test", ble)
        await pause.wait(timeout=2)
        assert await asyncio.wait_for(ha.config_entries.async_unload(entry.entry_id), timeout=2)
    finally:
        pause.release.set()
    assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f"]

    ble.writes.clear()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "off")
    assert _payloads(ble, 22) == []


async def test_co2_interrupted_replay_restores_pending_clear(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed second window and failed cleanup disarm both rows and retry only clearing."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _replace_co2(
        ha,
        entry,
        [_co2_row(1, "09:00", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", True), {"start": "19:00", "end": "21:15", "enabled": True}],
    )
    ble.writes.clear()
    clear_available = False

    def write_empty(_frame: bytes) -> list[bytes]:
        if not clear_available:
            raise BleakError("cleanup unavailable")
        return []

    ble.expect(90, 22, [21, 15, 0x00], fail=True)
    ble.expect(90, 22, [19, 0, 0x6F], respond=write_empty)
    with pytest.raises(HomeAssistantError):
        await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "unknown")
    assert ha.states.get(switch).attributes["needs_recovery"] is True
    assert "09 00 64" in _payloads(ble, 22)

    clear_available = True
    ble.writes.clear()
    proxy.expire(CO2, "DYPCO2-test")
    proxy.advertise(CO2, "DYPCO2-test", ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "off")
    assert ha.states.get(switch).attributes["needs_recovery"] is False
    assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f", "13 00 6f", "15 0f 6f"]
    assert _payloads(ble, 1) == ["09 00 11 00 00", "13 00 15 0f 00"]


async def test_co2_crash_snapshot_clears_previous_and_attempted_windows(tmp_path: Path) -> None:
    """A crash during replacement recovers the durable journal, never the active intent."""
    ble = ScriptedResponder()
    async with _running_ha(tmp_path) as hass:
        adapter = PeripheralProxy()
        cancel = async_register_scanner(hass, adapter)
        try:
            adapter.advertise(CO2, "DYPCO2-test", ble)
            entry = await _add_device(hass, CO2)
            await _enable_co2_sync(hass, entry)
            _entity(hass, entry, "switch", "co2_schedule")
            await _replace_co2(
                hass,
                entry,
                [_co2_row(1, "09:00", "17:00", False)],
                [_co2_row(1, "09:00", "17:00", True), {"start": "19:00", "end": "21:00", "enabled": False}],
            )
            pause = adapter.pause_write(CO2, 5)
            write = asyncio.create_task(
                hass.services.async_call(
                    DOMAIN,
                    "set_co2_schedule",
                    {
                        "entry_id": entry.entry_id,
                        "expected": [_co2_row(1, "09:00", "17:00", True), _co2_row(2, "19:00", "21:00", False)],
                        "periods": [_co2_row(1, "09:00", "17:00", True), _co2_row(2, "19:00", "21:00", True)],
                    },
                    blocking=True,
                )
            )
            try:
                await pause.wait(timeout=2)
                path = tmp_path / ".storage" / f"{DOMAIN}.co2_schedule.{entry.entry_id}"
                snapshot = await hass.async_add_executor_job(path.read_text)
                journal = json.loads(snapshot)["data"]
                assert all(not row["enabled"] for row in journal["rows"].values())
                assert {tuple(window) for window in journal["pending_clear"]} == {
                    ("09:00", "17:00"),
                    ("19:00", "21:00"),
                }
            finally:
                pause.release.set()
            await write
        finally:
            cancel()

    # Restore the exact disk image visible at the interrupted BLE boundary.
    path.write_text(snapshot)
    ble.writes.clear()
    async with _running_ha(tmp_path, (CO2, "DYPCO2-test", ble)) as hass:
        await hass.async_block_till_done(wait_background_tasks=True)
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        switch = _entity(hass, entry, "switch", "co2_schedule")
        assert hass.states.is_state(switch, "off")
        assert all(not period["enabled"] for period in hass.states.get(switch).attributes["periods"])
        assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f", "13 00 6f", "15 00 6f"]
        assert _payloads(ble, 1) == ["09 00 11 00 00", "13 00 15 00 00"]


async def test_co2_five_row_limit_and_legacy_six_active_recovery(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reject new rows at the cap, but retain and clear all older active rows."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    five = [_co2_row(1, "09:00", "17:00", False)] + [
        {"start": f"{hour:02}:00", "end": f"{hour:02}:30", "enabled": False} for hour in range(1, 5)
    ]
    await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], five)
    expected_five = [_co2_row(1, "09:00", "17:00", False)] + [
        _co2_row(hour + 1, f"{hour:02}:00", f"{hour:02}:30", False) for hour in range(1, 5)
    ]
    with pytest.raises(HomeAssistantError, match="5"):
        await _replace_co2(
            ha,
            entry,
            expected_five,
            [*expected_five, {"start": "06:00", "end": "06:30", "enabled": False}],
        )

    store = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    rows = {str(row): {"enabled": True, "start": f"{row:02}:00", "end": f"{row:02}:30"} for row in range(1, 7)}
    await store.async_save({"rows": rows, "next_row": 7, "pending_clear": None})
    clear_available = False

    def clear_first(_frame: bytes) -> list[bytes]:
        if not clear_available:
            raise BleakError("cleanup unavailable")
        return []

    ble.expect(90, 22, [1, 0, 0x6F], respond=clear_first)
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    saved = await store.async_load()
    assert set(saved["rows"]) == set(rows)
    assert all(not row["enabled"] for row in saved["rows"].values())
    assert len(saved["pending_clear"]) == 6

    clear_available = True
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    assert ha.states.is_state(switch, "off")
    assert len(ha.states.get(switch).attributes["periods"]) == 6
    assert all(not p["enabled"] for p in ha.states.get(switch).attributes["periods"])
    assert _payloads(ble, 1) == [f"{row:02x} 00 {row:02x} 1e 00" for row in range(1, 7)]
    saved = await store.async_load()
    assert set(saved["rows"]) == set(rows)
    assert saved["pending_clear"] is None


async def test_co2_failed_journal_save_keeps_existing_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A storage write failure must not reset or disarm a known schedule."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    path = Path(ha.config.path(".storage", f"{DOMAIN}.co2_schedule.{entry.entry_id}"))
    backup = path.with_suffix(".backup")
    path.rename(backup)
    path.mkdir()
    ble.writes.clear()
    try:
        with pytest.raises(HomeAssistantError, match="Could not save the CO2 schedule"):
            await _call(ha, "switch", "turn_off", entity_id=switch)
        assert ha.states.is_state(switch, "on")
        assert ble.writes == []
    finally:
        path.rmdir()
        backup.rename(path)

    await _call(ha, "switch", "turn_off", entity_id=switch)
    assert ha.states.is_state(switch, "off")
    assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f"]


async def _assert_unreadable_co2_journal(
    ha: HomeAssistant, entry: ConfigEntry, ble: ScriptedResponder, key: str, unreadable: str | None
) -> None:
    path = Path(ha.config.path(".storage", key))
    backup = path.with_suffix(".backup")
    path.rename(backup)
    if unreadable is None:
        path.mkdir()
    else:
        path.write_text(unreadable)
    ble.writes.clear()
    await ha.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY and ble.writes == []
    menu = await ha.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] is FlowResultType.ABORT and menu["reason"] == "not_loaded"
    if unreadable is None:
        path.rmdir()
    else:
        assert path.read_text() == unreadable
    backup.replace(path)


async def test_co2_unreadable_journal_keeps_entry_unloaded(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Do not publish editable defaults or replace a journal that cannot be read."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    key = f"{DOMAIN}.co2_schedule.{entry.entry_id}"
    await Store(ha, 1, key, atomic_writes=True).async_save(
        {
            "rows": {"1": {"enabled": False, "start": "09:00", "end": "11:00"}},
            "next_row": 2,
            "pending_clear": [("09:00", "11:00")],
        }
    )
    for unreadable in (None, "{", '{"version": 1, "data": {}}'):
        await _assert_unreadable_co2_journal(ha, entry, ble, key, unreadable)

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(_entity(ha, entry, "switch", "co2_schedule"), "off")
    assert _payloads(ble, 22) == ["09 00 6f", "0b 00 6f"]


async def test_co2_failed_final_save_does_not_publish_enabled(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """If the hardware write cannot be committed, automations see unknown, never on."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_off", entity_id=switch)
    states = []

    @callback
    def track_state(event) -> None:
        states.append(event.data["new_state"].state)

    unsubscribe = async_track_state_change_event(ha, switch, track_state)
    pause = proxy.pause_write(CO2, 1)
    write = asyncio.create_task(ha.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True))
    path = Path(ha.config.path(".storage", f"{DOMAIN}.co2_schedule.{entry.entry_id}"))
    backup = path.with_suffix(".backup")
    try:
        try:
            await pause.wait(timeout=2)
            path.rename(backup)
            path.mkdir()
        finally:
            pause.release.set()
        with pytest.raises(HomeAssistantError, match="Could not save the CO2 schedule"):
            await write
        await ha.async_block_till_done()
        assert states == ["unknown"]
        assert ha.states.is_state(switch, "unknown")
    finally:
        unsubscribe()
        if path.is_dir():
            path.rmdir()
            backup.rename(path)


class _PauseFirstExecutorJob(ThreadPoolExecutor):
    """Gate one disk job while letting other executor work proceed."""

    def __init__(self) -> None:
        """Create a one-shot gate for the first job."""
        super().__init__()
        self.submitted = asyncio.Event()
        self.release = ThreadEvent()

    def submit(self, fn, /, *args, **kwargs):
        """Signal that the real job has been queued."""
        if self.submitted.is_set():
            return super().submit(fn, *args, **kwargs)
        self.submitted.set()

        def run():
            if not self.release.wait(5):
                raise TimeoutError("Disk write was not released")
            return fn(*args, **kwargs)

        return super().submit(run)


async def test_co2_add_row_during_unload_persists_for_next_setup(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Persist an in-flight period addition during unload so it appears on next setup."""
    proxy.advertise(CO2, "DYCO2-test", ScriptedResponder())
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    unloaded = asyncio.Event()

    @callback
    def track_unload(event) -> None:
        state = event.data["new_state"]
        if state is None or state.state == "unavailable":
            unloaded.set()

    # Each HA test owns its event loop, which shuts down this executor.
    executor = _PauseFirstExecutorJob()
    ha.loop.set_default_executor(executor)
    unsubscribe = async_track_state_change_event(ha, switch, track_unload)
    async with asyncio.TaskGroup() as tasks:
        add = tasks.create_task(
            _replace_co2(
                ha,
                entry,
                [_co2_row(1, "09:00", "17:00", False)],
                [_co2_row(1, "09:00", "17:00", False), {"start": "19:00", "end": "21:00", "enabled": False}],
            )
        )
        try:
            await asyncio.wait_for(executor.submitted.wait(), timeout=2)
            unload = tasks.create_task(ha.config_entries.async_unload(entry.entry_id))
            await asyncio.wait_for(unloaded.wait(), timeout=2)
        finally:
            executor.release.set()
            unsubscribe()
    add.result()
    assert unload.result()
    await ha.async_block_till_done()

    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(switch).attributes["periods"] == [
        _co2_row(1, "09:00", "17:00", False),
        _co2_row(2, "19:00", "21:00", False),
    ]


async def test_co2_failed_clock_write_preserves_enabled_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failure before reset preserves the previously saved window for recovery."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    await _enable_co2_sync(ha, entry)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], [_co2_row(1, "12:30", "19:00", False)])
    await _call(ha, "switch", "turn_on", entity_id=switch)

    failing = True

    def fail_clock(_frame: bytes) -> list[bytes]:
        if failing:
            raise BleakError("clock unavailable")
        return []

    ble.expect(90, 9, respond=fail_clock)
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="clock unavailable"):
        await _call(ha, "switch", "turn_off", entity_id=switch)
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "12:30", "19:00", True)]
    assert _payloads(ble, 5) == []
    assert _payloads(ble, 22) == []

    failing = False
    ble.writes.clear()
    await _call(ha, DOMAIN, "sync_device", entry_id=entry.entry_id, scope="full")
    assert ha.states.is_state(switch, "on")
    assert ha.states.get(switch).attributes["periods"] == [_co2_row(1, "12:30", "19:00", True)]
    assert len(_payloads(ble, 9)) == 1
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["0c 1e 64", "13 00 00"]


async def test_co2_override_apro_only_and_persisted(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """APRO CO2 override persists across reload, reports supports_override, and rejects DYPCO2."""
    from custom_components.chihiros import frontend

    assert await async_setup_component(ha, "homeassistant", {})
    proxy.advertise(APRO_CO2, "DYAPRCO2-test", ScriptedResponder())
    apro = await _add_device(ha, APRO_CO2)
    sw = _entity(ha, apro, "switch", "co2_schedule")
    override = _entity(ha, apro, "sensor", "co2_override")
    dev_id = er.async_get(ha).async_get(sw).device_id
    layout = frontend.device_entities(ha, dev_id)
    assert layout["supports_override"] is True
    assert layout["parts"]["co2_override"] == override
    assert ha.states.is_state(override, "inactive")

    await _call(ha, DOMAIN, "co2_override", entry_id=apro.entry_id, mode="on", minutes=30)
    assert ha.states.get(sw).attributes["override_on"] is True
    deadline = ha.states.get(sw).attributes["override_until"]
    assert ha.states.is_state(override, "on")
    assert ha.states.get(override).attributes["override_until"] == deadline

    reported = ha.states.get(override).last_reported
    await _call(ha, "homeassistant", "update_entity", entity_id=override)
    assert ha.states.get(override).last_reported > reported
    assert ha.states.get(override).attributes["override_until"] == deadline

    await _replace_co2(apro_ha := ha, apro, [_co2_row(1, "09:00", "17:00", False)], [])
    assert apro_ha.states.is_state(sw, "off")
    assert apro_ha.states.get(sw).attributes["periods"] == []
    assert apro_ha.states.get(sw).attributes["override_until"] == deadline
    assert ha.states.get(override).attributes["override_until"] == deadline

    assert await ha.config_entries.async_reload(apro.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(override, "on")
    assert ha.states.get(override).attributes["override_until"] == deadline
    assert ha.states.get(override).attributes["override_on"] is True

    await _call(ha, DOMAIN, "co2_override", entry_id=apro.entry_id, mode="cancel")
    assert ha.states.is_state(override, "inactive")
    assert "override_until" not in ha.states.get(override).attributes
    await _call(ha, DOMAIN, "co2_override", entry_id=apro.entry_id, mode="off", minutes=15)
    assert ha.states.is_state(override, "off")
    assert ha.states.get(override).attributes["override_on"] is False
    await _call(ha, DOMAIN, "co2_override", entry_id=apro.entry_id, mode=True, minutes=10)
    assert ha.states.is_state(override, "on")
    with pytest.raises(vol.Invalid, match="minutes is required"):
        await _call(ha, DOMAIN, "co2_override", entry_id=apro.entry_id, mode="on")

    proxy.advertise(CO2, "DYPCO2-test", ScriptedResponder())
    pro = await _add_device(ha, CO2)
    pro_sw = _entity(ha, pro, "switch", "co2_schedule")
    pro_dev_id = er.async_get(ha).async_get(pro_sw).device_id
    assert frontend.device_entities(ha, pro_dev_id)["supports_override"] is False
    with pytest.raises(HomeAssistantError, match="DYAPRCO2"):
        await _call(ha, DOMAIN, "co2_override", entry_id=pro.entry_id, mode="on", minutes=15)


def _co2_frames(ble: ScriptedResponder, *modes: int) -> list[tuple[int, int, list[int]]]:
    return [(frame[0], frame[5], list(frame[6:-1])) for frame in ble.writes if frame[5] in modes]


async def test_dynco2_entities_manual_switch_and_classic_schedule_rejected(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """DYNCO2 exposes linked/manual entities, omits classic ones, rejects classic schedule, and persists manual."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYNCO2-test", ble)
    entry = await _add_device(ha, CO2)
    manual = _entity(ha, entry, "switch", "co2_manual")
    _entity(ha, entry, "select", "co2_master_light")
    _entity(ha, entry, "number", "co2_delay_minutes")
    _entity(ha, entry, "button", "co2_sync_master")

    registry = er.async_get(ha)
    unique_ids = [item.unique_id for item in er.async_entries_for_config_entry(registry, entry.entry_id)]
    for forbidden in ("co2_schedule", "co2_start", "co2_end"):
        assert not any(forbidden in uid for uid in unique_ids), unique_ids

    with pytest.raises(HomeAssistantError, match="DYNCO2 / DYNSCO2"):
        await _call(
            ha,
            DOMAIN,
            "set_co2_schedule",
            entry_id=entry.entry_id,
            expected=[],
            periods=[{"start": "09:00", "end": "17:00", "enabled": True}],
        )

    await _call(ha, "switch", "turn_on", entity_id=manual)
    assert ha.states.is_state(manual, "on")
    assert _co2_frames(ble, 0x27) == [(0x5A, 0x27, [0x64])]

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(manual, "on")

    await _call(ha, "switch", "turn_off", entity_id=manual)
    assert ha.states.is_state(manual, "off")
    assert _co2_frames(ble, 0x27) == [(0x5A, 0x27, [0x64]), (0x5A, 0x27, [0x00])]

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(manual, "off")


async def test_dynco2_master_linking_eager_sync_delay_reset_and_unlink(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Master-light changes eagerly propagate, cancel shifted windows, follow delay edits, reset, and unlink."""
    light_ble, co2_ble = ScriptedResponder(), ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", light_ble)
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light_entry = await _add_device(ha, LIGHT)
    co2_entry = await _add_device(ha, CO2)
    master = _entity(ha, co2_entry, "select", "co2_master_light")
    delay = _entity(ha, co2_entry, "number", "co2_delay_minutes")

    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id, master_address=LIGHT, delay_minutes=-60)
    attrs = ha.states.get(master).attributes
    assert "linked_master" not in attrs
    assert "linked_master_name" not in attrs
    assert "available_lights" not in attrs
    assert ha.states.get(master).state == "DYNA2-test"
    assert attrs["linked_delay_minutes"] == -60
    assert attrs["synced_scenes"] == []
    assert co2_entry.data["co2_master_address"] == LIGHT

    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=light_entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [8, 0, 16, 0, 0x7F, 0x64])]
    assert ha.states.get(master).attributes["synced_scenes"] == [{"start": "09:00", "end": "17:00", "weekdays": 127}]

    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=light_entry.entry_id, periods=[{"start": "10:00", "end": "18:00"}])
    assert _co2_frames(co2_ble, 0x26) == [
        (0xA5, 0x26, [8, 0, 16, 0, 0x7F, 0xFF]),
        (0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0x64]),
    ]

    co2_ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=delay, value=-30)
    assert _co2_frames(co2_ble, 0x26) == [
        (0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0xFF]),
        (0xA5, 0x26, [9, 30, 17, 30, 0x7F, 0x64]),
    ]

    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=light_entry.entry_id, periods=[])
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [9, 30, 17, 30, 0x7F, 0xFF])]
    assert ha.states.get(master).attributes["synced_scenes"] == []

    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=light_entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [8, 30, 16, 30, 0x7F, 0x64])]

    co2_ble.writes.clear()
    await _call(ha, "select", "select_option", entity_id=master, option="None")
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [8, 30, 16, 30, 0x7F, 0xFF])]
    assert float(ha.states.get(delay).state) == 0
    assert ha.states.get(master).state == "None"
    assert "co2_master_address" not in co2_entry.data


async def test_dynco2_ambiguous_write_is_cancelled_after_reload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An accepted write with a failed response remains cancellable after a reload."""
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light_entry = await _add_device(ha, LIGHT)
    co2_entry = await _add_device(ha, CO2)
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id, master_address=LIGHT)
    light_data = ha.data[DOMAIN][light_entry.entry_id]
    light_data.light_schedule.saved_kind = "scene"
    light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "17:00", "brightness": 50}]

    failed = False

    def fail_write(_frame: bytes) -> list[bytes]:
        nonlocal failed
        if not failed:
            failed = True
            raise BleakError("response lost")
        return []

    co2_ble.expect(0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0x64], respond=fail_write)
    with pytest.raises(HomeAssistantError):
        await _call(ha, DOMAIN, "sync_co2_from_master", entry_id=co2_entry.entry_id)
    assert await ha.config_entries.async_reload(co2_entry.entry_id)
    await ha.async_block_till_done()
    assert ha.data[DOMAIN][co2_entry.entry_id].co2_schedule.synced_scenes == []
    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "sync_co2_from_master", entry_id=co2_entry.entry_id)
    assert _co2_frames(co2_ble, 0x26) == [
        (0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0xFF]),
        (0xA5, 0x26, [9, 0, 17, 0, 0x7F, 0x64]),
    ]


async def test_dynco2_stale_sync_and_overnight_leave_existing_scene_untouched(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Queued stale light work and invalid replacements cannot clobber controller scenes."""
    from custom_components.chihiros.co2_linking import async_sync_co2_from_light

    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light_entry = await _add_device(ha, LIGHT)
    co2_entry = await _add_device(ha, CO2)
    light = ha.data[DOMAIN][light_entry.entry_id]
    data = ha.data[DOMAIN][co2_entry.entry_id]
    light.light_schedule.saved_kind = "scene"
    light.light_schedule.managed_periods = [{"start": "09:00", "end": "17:00", "brightness": 50}]
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id, master_address=LIGHT)

    light.light_schedule.managed_periods = [{"start": "23:00", "end": "01:00", "brightness": 50}]
    co2_ble.writes.clear()
    with pytest.raises(HomeAssistantError):
        await _call(ha, DOMAIN, "sync_co2_from_master", entry_id=co2_entry.entry_id)
    assert _co2_frames(co2_ble, 0x26) == []

    async with data.co2_schedule.linking_lock:
        task = asyncio.create_task(async_sync_co2_from_light(co2_entry, data, light))
        await asyncio.sleep(0)
        ha.config_entries.async_update_entry(co2_entry, data={**co2_entry.data, "co2_master_address": "other"})
    assert await task is False
    assert _co2_frames(co2_ble, 0x26) == []


async def test_dynco2_legacy_scene_cancel_preserves_original_weekdays(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Pre-upgrade unrotated and rotated snapshots both cancel their exact original wire frames."""
    co2_ble = ScriptedResponder()
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    entry = await _add_device(ha, CO2)
    schedule = ha.data[DOMAIN][entry.entry_id].co2_schedule
    await schedule.async_set_synced_scenes([{"start": "23:00", "end": "23:30", "weekdays": 64}], delay_minutes=120)
    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_co2_master", entry_id=entry.entry_id)
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [1, 0, 1, 30, 64, 0xFF])]

    await schedule.async_set_synced_scenes(
        [{"start": "23:00", "end": "23:30", "weekdays": 64}], delay_minutes=120, rotated=True
    )
    assert await ha.config_entries.async_reload(entry.entry_id)
    select = _entity(ha, entry, "select", "co2_master_light")
    attrs = ha.states.get(select).attributes
    assert attrs["synced_delay_minutes"] == 120
    assert attrs["synced_scenes"][0]["installed_weekdays"] == 32
    assert attrs["synced_scenes"][0]["weekdays"] == 64
    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_co2_master", entry_id=entry.entry_id)
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [1, 0, 1, 30, 32, 0xFF])]


async def test_dynco2_duplicate_light_names_unloaded_master_and_options_flow(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Duplicate light labels are disambiguated, and an unloaded master remains visible in select and options."""
    second_light = "AA:BB:CC:00:00:03"
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(second_light, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", ScriptedResponder())
    await _add_device(ha, LIGHT)
    light2_entry = await _add_device(ha, second_light)
    co2_entry = await _add_device(ha, CO2)
    master = _entity(ha, co2_entry, "select", "co2_master_light")
    delay = _entity(ha, co2_entry, "number", "co2_delay_minutes")

    options = ha.states.get(master).attributes["options"]
    assert options == ["None", "DYNA2-test (00:02)", "DYNA2-test (00:03)"]
    await _call(ha, "select", "select_option", entity_id=master, option="DYNA2-test (00:03)")
    assert co2_entry.data["co2_master_address"] == second_light
    await _call(ha, "number", "set_value", entity_id=delay, value=-15)

    assert await ha.config_entries.async_unload(light2_entry.entry_id)
    assert await ha.config_entries.async_reload(co2_entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(master).state == second_light

    result = await ha.config_entries.options.async_init(co2_entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "co2_linked"
    defaults = result["data_schema"]({})
    assert defaults == {"master_address": second_light, "delay_minutes": -15}


async def test_dynco2_constant_period_sends_manual_and_leaves_synced_scenes_empty(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A start == end period drives manual CO2 output without persisting a scene that would fail cancel."""
    from custom_components.chihiros.co2_linking import async_sync_co2_from_light, extract_light_scenes

    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light_entry = await _add_device(ha, LIGHT)
    co2_entry = await _add_device(ha, CO2)
    master = _entity(ha, co2_entry, "select", "co2_master_light")
    light_data = ha.data[DOMAIN][light_entry.entry_id]
    co2_data = ha.data[DOMAIN][co2_entry.entry_id]

    for brightness, expected_on, expected_byte in ((0, False, 0x00), (50, True, 0x64)):
        await _call(ha, "select", "select_option", entity_id=master, option="DYNA2-test")
        co2_ble.writes.clear()
        light_data.light_schedule.saved_kind = "scene"
        light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "09:00", "brightness": brightness}]
        scenes, manual_on = extract_light_scenes(light_data)
        assert len(scenes) == 1 and manual_on is expected_on
        assert await async_sync_co2_from_light(co2_entry, co2_data, light_data) is True
        assert _co2_frames(co2_ble, 0x27) == [(0x5A, 0x27, [expected_byte])]
        assert _co2_frames(co2_ble, 0x26) == [] and co2_data.co2_schedule.synced_scenes == []

        co2_ble.writes.clear()
        await _call(ha, "select", "select_option", entity_id=master, option="DYNA2-test")
        assert (
            _co2_frames(co2_ble, 0x27) == [(0x5A, 0x27, [expected_byte])] and co2_data.co2_schedule.synced_scenes == []
        )
        await _call(ha, "select", "select_option", entity_id=master, option="None")
        assert ha.states.get(master).state == "None"
        assert "co2_master_address" not in co2_entry.data


async def test_clearing_constant_light_after_scene_stops_synced_co2(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An empty scene snapshot must not hide a synced manual ON."""
    from custom_components.chihiros.co2_linking import async_sync_co2_from_light

    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", ble)
    light = await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    await _call(ha, DOMAIN, "set_schedule", entry_id=light.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, delay_minutes=0)
    assert _co2_frames(ble, 0x26) == [(0xA5, 0x26, [9, 0, 17, 0, 127, 100])]
    light_data = ha.data[DOMAIN][light.entry_id]
    light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "09:00", "brightness": 50}]
    await async_sync_co2_from_light(co2, ha.data[DOMAIN][co2.entry_id], light_data)
    assert _co2_frames(ble, 0x27) == [(0x5A, 0x27, [100])]
    ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=light.entry_id, periods=[])
    assert _co2_frames(ble, 0x27) == [(0x5A, 0x27, [0])]


async def test_set_co2_master_requires_admin_while_sync_allows_non_admin(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """``set_co2_master`` is admin-only while ``sync_co2_from_master`` stays callable by regular users."""
    from homeassistant.auth.const import GROUP_ID_USER
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized

    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", ScriptedResponder())
    await _add_device(ha, LIGHT)
    co2_entry = await _add_device(ha, CO2)
    await ha.auth.async_create_user("owner")
    user = await ha.auth.async_create_user("aquarist", group_ids=[GROUP_ID_USER])
    assert not user.is_admin
    user_ctx = Context(user_id=user.id)

    with pytest.raises(Unauthorized):
        await ha.services.async_call(
            DOMAIN,
            "set_co2_master",
            {"entry_id": co2_entry.entry_id, "master_address": LIGHT},
            blocking=True,
            context=user_ctx,
        )

    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id, master_address=LIGHT)
    await ha.services.async_call(
        DOMAIN,
        "sync_co2_from_master",
        {"entry_id": co2_entry.entry_id},
        blocking=True,
        context=user_ctx,
    )


async def test_co2_options_unlinked_recovers_failed_initial_link(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An ambiguous first scene write remains cancellable despite an unchanged empty master."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", ble)
    light = await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    light_data = ha.data[DOMAIN][light.entry_id]
    light_data.light_schedule.saved_kind = "scene"
    light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "17:00", "brightness": 50}]

    def fail_scene(_frame: bytes) -> list[bytes]:
        raise BleakError("response lost")

    ble.expect(0xA5, 0x26, [9, 0, 17, 0, 127, 100], respond=fail_scene)
    options = await ha.config_entries.options.async_init(co2.entry_id)
    failed = await ha.config_entries.options.async_configure(
        options["flow_id"], {"master_address": LIGHT, "delay_minutes": 0}
    )
    assert failed["type"] is FlowResultType.FORM
    assert failed["errors"] == {"base": "schedule_error"}
    assert not co2.data.get("co2_master_address")
    ble.writes.clear()
    result = await ha.config_entries.options.async_configure(
        options["flow_id"], {"master_address": "none", "delay_minutes": 0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _co2_frames(ble, 0x26) == [(0xA5, 0x26, [9, 0, 17, 0, 127, 255])]
    await ha.async_block_till_done()

    ble.writes.clear()
    options = await ha.config_entries.options.async_init(co2.entry_id)
    result = await ha.config_entries.options.async_configure(
        options["flow_id"], {"master_address": "none", "delay_minutes": 0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert ble.writes == []


async def test_co2_options_unlinked_clears_recoverable_manual_sync(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A synced manual ON without a committed master is switched off on explicit unlink."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYNCO2-test", ble)
    co2 = await _add_device(ha, CO2)
    data = ha.data[DOMAIN][co2.entry_id]
    await data.device.set_linked_manual(on=True)
    await data.co2_schedule.async_set_manual_state(True, from_sync=True)
    ble.writes.clear()

    options = await ha.config_entries.options.async_init(co2.entry_id)
    result = await ha.config_entries.options.async_configure(
        options["flow_id"], {"master_address": "none", "delay_minutes": 0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _co2_frames(ble, 0x27) == [(0x5A, 0x27, [0])]
    await ha.async_block_till_done()
    assert ha.states.is_state(_entity(ha, co2, "switch", "co2_manual"), "off")


async def test_co2_options_unlink_failure_and_master_removal_keep_link(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Failed unlink and removed master light keep the CO2 link so synced scenes stay cancellable."""
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light_entry = await _add_device(ha, LIGHT)
    co2_entry = await _add_device(ha, CO2)
    light_data = ha.data[DOMAIN][light_entry.entry_id]
    light_data.light_schedule.saved_kind = "scene"
    light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "17:00", "brightness": 50}]

    _entity(ha, co2_entry, "select", "co2_master_light")
    delay = _entity(ha, co2_entry, "number", "co2_delay_minutes")
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id, master_address=LIGHT, delay_minutes=30)
    failed_once = False

    def fail_first_cancel(_frame: bytes) -> list[bytes]:
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise BleakError("cancel failed")
        return []

    co2_ble.expect(0xA5, 0x26, [9, 30, 17, 30, 0x7F, 0xFF], respond=fail_first_cancel)
    options = await ha.config_entries.options.async_init(co2_entry.entry_id)
    assert options["step_id"] == "co2_linked"
    failed = await ha.config_entries.options.async_configure(
        options["flow_id"], {"master_address": "none", "delay_minutes": 0}
    )
    assert failed["type"] == FlowResultType.FORM
    assert failed["errors"] == {"base": "schedule_error"}
    assert co2_entry.data["co2_master_address"] == LIGHT
    assert float(ha.states.get(delay).state) == 30

    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id, master_address=LIGHT, delay_minutes=15)
    assert await ha.config_entries.async_remove(light_entry.entry_id)
    await ha.async_block_till_done()
    assert co2_entry.data["co2_master_address"] == LIGHT
    assert float(ha.states.get(delay).state) == 15

    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2_entry.entry_id)
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [9, 15, 17, 15, 0x7F, 0xFF])]
    assert "co2_master_address" not in co2_entry.data
    assert float(ha.states.get(delay).state) == 0
