"""Regressions for lamp schedule and local restore state."""

from datetime import datetime

import pytest

pytest.importorskip("homeassistant")

from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from test_ha_boundary import DOMAIN, LIGHT, _add_device, _call, _entity  # noqa: E402
from test_ha_boundary import ha as ha  # noqa: E402
from test_ha_boundary import proxy as proxy  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = pytest.mark.homeassistant


@pytest.mark.integration
async def test_schedule_services_normalize_selector_times(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Selector seconds and single-digit hours are recorded in canonical form."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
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


@pytest.mark.component
async def test_empty_persisted_draft_restores_editable_row(ha: HomeAssistant) -> None:
    """An empty saved draft does not break the native first-row controls."""
    from custom_components.chihiros.led_controls import LightScheduleStore, light_schedule_store

    address = "AA:BB:CC:00:00:99"
    await light_schedule_store(ha, address).async_save({"draft_periods": []})
    store = LightScheduleStore(ha, address)
    await store.async_load()
    assert store.draft_periods == [
        {"start": "00:00", "end": "00:00", "ramp_up_minutes": 0, "weekdays": ["everyday"], "brightness": 100}
    ]


@pytest.mark.component
async def test_invalid_saved_temporary_targets_do_not_start() -> None:
    """Corrupt auto targets cannot arm an endless restore loop after restart."""
    from custom_components.chihiros.temporary_light import TemporaryLight

    timer = TemporaryLight()
    timer.load({"temporary": {"deadline": datetime.now().astimezone().isoformat(), "target": {"mode": "auto"}}})
    assert not timer.active
