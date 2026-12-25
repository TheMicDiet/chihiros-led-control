"""Regressions for lamp schedule and local restore state."""

import asyncio
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from test_ha_boundary import DOMAIN, LIGHT, _add_device, _call, _entity  # noqa: E402
from test_ha_boundary import ha as ha  # noqa: E402
from test_ha_boundary import proxy as proxy  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = pytest.mark.homeassistant


@pytest.mark.component
async def test_light_and_heater_local_stores_and_temporary_restore(tmp_path: Path) -> None:
    """Empty drafts recover, invalid temporary targets stay off, removed stores stay gone, and flush keeps edits."""
    from custom_components.chihiros.heater_schedule import HeaterScheduleStore
    from custom_components.chihiros.led_controls import LightScheduleStore, light_schedule_store
    from custom_components.chihiros.temporary_light import TemporaryLight

    hass = HomeAssistant(str(tmp_path))
    address = "AA:BB:CC:00:00:99"
    await light_schedule_store(hass, address).async_save({"draft_periods": []})
    store = LightScheduleStore(hass, address)
    await store.async_load()
    assert store.draft_periods == [
        {"start": "00:00", "end": "00:00", "ramp_up_minutes": 0, "weekdays": ["everyday"], "brightness": 100}
    ]

    timer = TemporaryLight()
    timer.load({"temporary": {"deadline": datetime.now().astimezone().isoformat(), "target": {"mode": "auto"}}})
    assert not timer.active

    store.async_record_write("reset_schedule")
    await store.async_flush()
    await store.async_close()
    await light_schedule_store(hass, address).async_remove()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert await light_schedule_store(hass, address).async_load() is None

    heater_store = HeaterScheduleStore(hass, address)
    heater_store.schedule.scenes[0].start = "08:00"
    heater_store.async_save()
    flush = asyncio.create_task(heater_store.async_flush())
    await asyncio.sleep(0)
    heater_store.schedule.scenes[0].start = "09:00"
    heater_store.async_save()
    await flush
    restored = HeaterScheduleStore(hass, address)
    await restored.async_load()
    assert restored.schedule.scenes[0].start == "09:00"
    await heater_store.async_close()


@pytest.mark.integration
async def test_schedule_services_normalize_times_and_unload_survives_write_failure(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Selector times normalize canonically and a disk failure still unloads entry and services."""
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    await _call(ha, DOMAIN, "add_schedule", entry_id=entry.entry_id, start="8:00:00", end="17:00:00")
    assert ha.states.get(sent).attributes["period"] == {
        "start": "08:00",
        "end": "17:00",
        "ramp_up_minutes": 0,
        "weekdays": ["everyday"],
        "brightness": 100,
    }
    await _call(ha, DOMAIN, "remove_schedule", entry_id=entry.entry_id, start="8:00", end="17:00:00")
    assert ha.states.get(sent).attributes["period"]["start"] == "08:00"
    with pytest.raises(HomeAssistantError, match="Invalid schedule time"):
        await _call(ha, DOMAIN, "remove_schedule", entry_id=entry.entry_id, start="08:00:01", end="17:00")

    start = _entity(ha, entry, "time", "light_on_time")
    path = Path(ha.config.path(".storage", f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"))
    path.unlink(missing_ok=True)
    path.mkdir()
    try:
        await _call(ha, "time", "set_value", entity_id=start, time="08:00:00")
        assert await ha.config_entries.async_unload(entry.entry_id)
        assert not ha.services.has_service(DOMAIN, "set_schedule")
    finally:
        path.rmdir()


@pytest.mark.integration
async def test_light_draft_empty_weekdays_survive_reload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An unassigned draft row stays unassigned across editor updates and reload."""
    proxy.advertise(LIGHT, "DYWPRO60-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    apply = _entity(ha, entry, "button", "light_schedule_apply")
    await _call(
        ha,
        DOMAIN,
        "update_light_draft",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "17:00", "weekdays": []}],
    )
    assert ha.states.get(apply).attributes["draft_periods"][0]["weekdays"] == []
    assert await ha.config_entries.async_reload(entry.entry_id)
    assert ha.states.get(apply).attributes["draft_periods"][0]["weekdays"] == []
