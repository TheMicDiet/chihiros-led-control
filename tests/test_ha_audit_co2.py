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
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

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
