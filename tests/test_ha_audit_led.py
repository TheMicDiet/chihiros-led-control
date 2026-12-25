"""Regressions for lamp schedule and local restore state."""

import asyncio
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

from ha_harness import DOMAIN, LIGHT, _add_device, _call, _entity  # noqa: E402
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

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
    await light_schedule_store(hass, address).async_save({"saved_kind": "unknown"})
    store = LightScheduleStore(hass, address)
    await store.async_load()
    assert store.saved_kind == "unknown"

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

    from datetime import time

    from custom_components.chihiros.lib.chihiros_led_control.protocol.heater import HeaterScene

    heater_store = HeaterScheduleStore(hass, address)
    heater_store.saved_scenes = (HeaterScene(time(8, 0), time(20, 0), 25.0),)
    heater_store.async_save()
    flush = asyncio.create_task(heater_store.async_flush())
    await asyncio.sleep(0)
    heater_store.saved_scenes = (HeaterScene(time(9, 0), time(21, 0), 25.0),)
    heater_store.async_save()
    await flush
    restored = HeaterScheduleStore(hass, address)
    await restored.async_load()
    assert restored.saved_scenes == (HeaterScene(time(9, 0), time(21, 0), 25.0),)
    await heater_store.async_close()


@pytest.mark.integration
async def test_schedule_services_normalize_times_and_unload_survives_write_failure(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Selector times normalize canonically and a disk failure still unloads entry and services."""
    proxy.advertise(LIGHT, "DYNA2-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "8:00:00", "end": "17:00:00"}],
    )
    assert ha.states.get(sent).attributes["periods"] == [
        {
            "start": "08:00",
            "end": "17:00",
            "ramp_up_minutes": 0,
            "weekdays": ["everyday"],
            "brightness": 100,
        }
    ]
    with pytest.raises(HomeAssistantError, match="Invalid schedule time"):
        await _call(
            ha,
            DOMAIN,
            "set_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00:01", "end": "17:00"}],
        )

    temp_minutes = _entity(ha, entry, "number", "light_temporary_minutes")
    path = Path(ha.config.path(".storage", f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"))
    path.unlink(missing_ok=True)
    path.mkdir()
    try:
        await _call(ha, "number", "set_value", entity_id=temp_minutes, value=20)
        assert await ha.config_entries.async_unload(entry.entry_id)
        assert not ha.services.has_service(DOMAIN, "set_schedule")
    finally:
        path.rmdir()
