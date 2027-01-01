"""CO2 lifecycle and override regressions at Home Assistant boundaries."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

from ha_harness import (  # noqa: E402
    CO2,
    DOMAIN,
    LIGHT,
    _add_device,
    _call,
    _entity,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import Context, HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, Unauthorized  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_linked_light_choices_follow_lifecycle(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The select updates without reloading the CO2 entry when a light appears or disappears."""
    proxy.advertise(CO2, "DYNCO2-test", ScriptedResponder())
    co2 = await _add_device(ha, CO2)
    select = _entity(ha, co2, "select", "co2_master_light")
    assert ha.states.get(select).attributes["options"] == ["None"]

    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    light = await _add_device(ha, LIGHT)
    assert ha.states.get(select).attributes["options"] == ["None", "DYNA2-test"]
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT)
    assert await ha.config_entries.async_unload(light.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(select).state == LIGHT
    assert ha.states.get(select).attributes["options"] == ["None", LIGHT]
    assert await ha.config_entries.async_setup(light.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(select).state == "DYNA2-test"

    ha.config_entries.async_update_entry(light, title="Aquarium")
    await ha.async_block_till_done()
    assert ha.states.get(select).state == "Aquarium"
    assert ha.states.get(select).attributes["options"] == ["None", "Aquarium"]


async def test_override_storage_failure_still_publishes_timed_command(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An accepted BLE command remains visible and timed when its persistence fails."""
    proxy.advertise(CO2, "DYAPRCO2-test", ScriptedResponder())
    entry = await _add_device(ha, CO2)
    sensor = _entity(ha, entry, "sensor", "co2_override")
    path = Path(ha.config.path(".storage", f"{DOMAIN}.co2_schedule.{entry.entry_id}"))
    path.mkdir()
    try:
        with pytest.raises(HomeAssistantError, match="Could not save"):
            await _call(ha, DOMAIN, "co2_override", entry_id=entry.entry_id, mode="on", minutes=1)
        assert ha.states.is_state(sensor, "on")
        assert "override_until" in ha.states.get(sensor).attributes
    finally:
        path.rmdir()
    await _call(ha, DOMAIN, "co2_override", entry_id=entry.entry_id, mode="cancel")
    assert ha.states.is_state(sensor, "inactive")


async def test_unload_waits_for_linked_scene_persistence(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An in-flight linked scene finishes and its snapshot survives controller unload."""
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", ScriptedResponder())
    light = await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT)
    pause = proxy.pause_write(CO2, 0x26)
    try:
        write = asyncio.create_task(
            ha.services.async_call(
                DOMAIN,
                "set_schedule",
                {"entry_id": light.entry_id, "periods": [{"start": "09:00", "end": "17:00"}]},
                blocking=True,
            )
        )
        await pause.wait(timeout=2)
        unload = asyncio.create_task(ha.config_entries.async_unload(co2.entry_id))
        await asyncio.sleep(0)
        assert not unload.done()
    finally:
        pause.release.set()
    await write
    assert await unload
    assert await ha.config_entries.async_setup(co2.entry_id)
    await ha.async_block_till_done()
    select = _entity(ha, co2, "select", "co2_master_light")
    assert ha.states.get(select).attributes["synced_scenes"] == [{"start": "09:00", "end": "17:00", "weekdays": 127}]


async def test_co2_delay_validation_master_switch_cancel_and_manual_unlink(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Invalid delay does not persist, switching master without sync cancels old scenes, and unlink clears manual ON."""
    second_light = "AA:BB:CC:00:00:99"
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-first", ScriptedResponder())
    proxy.advertise(second_light, "DYNA2-second", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light_a = await _add_device(ha, LIGHT)
    await _add_device(ha, second_light)
    co2 = await _add_device(ha, CO2)
    light_a_data = ha.data[DOMAIN][light_a.entry_id]
    light_a_data.light_schedule.saved_kind = "scene"
    light_a_data.light_schedule.managed_periods = [{"start": "08:00", "end": "22:00", "brightness": 50}]

    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, delay_minutes=0)
    delay = _entity(ha, co2, "number", "co2_delay_minutes")
    # Wrapping a light period across midnight succeeds like My Chihiros.
    await _call(ha, "number", "set_value", entity_id=delay, value=180)
    assert co2.data.get("co2_delay_minutes") == 180
    assert [(f[0], f[5], list(f[6:-1])) for f in co2_ble.writes if f[5] == 0x26][-1] == (
        0xA5,
        0x26,
        [11, 0, 1, 0, 0x7F, 0x64],
    )

    # An invalid master schedule leaves the previously persisted delay untouched.
    light_a_data.light_schedule.managed_periods = [{"start": "23:00", "end": "01:00", "brightness": 50}]
    with pytest.raises(HomeAssistantError):
        await _call(ha, "number", "set_value", entity_id=delay, value=60)
    assert co2.data.get("co2_delay_minutes") == 180

    co2_ble.writes.clear()
    await _call(
        ha,
        DOMAIN,
        "set_co2_master",
        entry_id=co2.entry_id,
        master_address=second_light,
        delay_minutes=0,
        sync_now=False,
    )
    assert [(f[0], f[5], list(f[6:-1])) for f in co2_ble.writes if f[5] == 0x26] == [
        (0xA5, 0x26, [11, 0, 1, 0, 0x7F, 0xFF])
    ]

    light_a_data.light_schedule.managed_periods = [{"start": "09:00", "end": "09:00", "brightness": 50}]
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, delay_minutes=0)
    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id)
    assert [(f[0], f[5], list(f[6:-1])) for f in co2_ble.writes if f[5] == 0x27] == [(0x5A, 0x27, [0x00])]


async def test_co2_master_select_requires_admin_and_hides_cross_device_metadata(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Non-admin users cannot link/unlink lights via select or read redacted master metadata."""
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    select = _entity(ha, co2, "select", "co2_master_light")
    attrs = ha.states.get(select).attributes
    assert "linked_master" not in attrs
    assert "linked_master_name" not in attrs
    assert "available_lights" not in attrs

    await ha.auth.async_create_user("owner", group_ids=["system-admin"])
    user = await ha.auth.async_create_user("viewer", group_ids=["system-users"])
    assert not user.is_admin
    co2_ble.writes.clear()
    with pytest.raises(Unauthorized):
        await ha.services.async_call(
            "select",
            "select_option",
            {"entity_id": select, "option": "DYNA2-test"},
            blocking=True,
            context=Context(user_id=user.id),
        )
    assert "co2_master_address" not in co2.data
    assert co2_ble.writes == []

    from homeassistant.helpers import entity_registry as er

    from custom_components.chihiros import frontend

    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, sync_now=False)
    co2_entity = er.async_get(ha).async_get(select)
    assert co2_entity is not None and co2_entity.device_id is not None
    filtered = frontend._filter_card_response(frontend.device_entities(ha, co2_entity.device_id), user)
    assert filtered is not None
    assert filtered["linked"] is True
    assert "linked_master" not in filtered
    assert filtered["linked_master_name"] is None
    assert "available_lights" not in filtered


async def test_co2_direct_sync_and_delay_reject_partial_or_writing_master(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Direct delay/sync calls never treat partial or writing master schedules as cleared."""
    co2_ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    proxy.advertise(CO2, "DYNCO2-test", co2_ble)
    light = await _add_device(ha, LIGHT)
    co2 = await _add_device(ha, CO2)
    light_data = ha.data[DOMAIN][light.entry_id]
    light_data.light_schedule.saved_kind = "scene"
    light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "17:00", "brightness": 50}]
    await _call(ha, DOMAIN, "set_co2_master", entry_id=co2.entry_id, master_address=LIGHT, delay_minutes=0)
    delay = _entity(ha, co2, "number", "co2_delay_minutes")

    for bad_kind in ("partial", "writing"):
        light_data.light_schedule.saved_kind = bad_kind
        light_data.light_schedule.managed_periods = (
            None if bad_kind == "partial" else [{"start": "10:00", "end": "18:00"}]
        )
        co2_ble.writes.clear()
        with pytest.raises(HomeAssistantError, match=bad_kind):
            await _call(ha, "number", "set_value", entity_id=delay, value=30)
        with pytest.raises(HomeAssistantError, match=bad_kind):
            await _call(ha, DOMAIN, "sync_co2_from_master", entry_id=co2.entry_id)
        assert co2.data.get("co2_delay_minutes", 0) == 0
        assert [(f[0], f[5], list(f[6:-1])) for f in co2_ble.writes if f[5] == 0x26] == []


async def test_co2_override_and_manual_check_open_during_unload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Queued CO2 override and manual writes abort before BLE when unload closes the schedule."""
    apro_ble = ScriptedResponder()
    apro_addr = "AA:BB:CC:00:00:31"
    proxy.advertise(apro_addr, "DYAPRCO2-test", apro_ble)
    apro = await _add_device(ha, apro_addr)
    apro_data = ha.data[DOMAIN][apro.entry_id]
    await apro_data.co2_schedule.async_close()
    apro_ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="unloading"):
        await _call(ha, DOMAIN, "co2_override", entry_id=apro.entry_id, mode="on", minutes=5)
    assert apro_ble.writes == []

    linked_ble = ScriptedResponder()
    proxy.advertise(CO2, "DYNCO2-test", linked_ble)
    linked = await _add_device(ha, CO2)
    linked_data = ha.data[DOMAIN][linked.entry_id]
    manual = _entity(ha, linked, "switch", "co2_manual")
    await linked_data.co2_schedule.async_close()
    linked_ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="unloading"):
        await _call(ha, "switch", "turn_on", entity_id=manual)
    assert linked_ble.writes == []
