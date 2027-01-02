"""Home Assistant integration journeys for heaters, VIVID fans, and standalone cooling fans."""

from __future__ import annotations

import asyncio
from datetime import datetime, time

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from ha_harness import (  # noqa: E402
    DOMAIN,
    FAN,
    HEATER,
    STANDALONE_FAN,
    _add_device,
    _call,
    _entity,
    _payloads,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.components.number import NumberExtraStoredData  # noqa: E402
from homeassistant.core import HomeAssistant, State  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers.restore_state import StoredState  # noqa: E402
from homeassistant.helpers.restore_state import async_get as async_get_restore_state  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_heater_protection_requires_a_confirmed_setting(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An old assumed default is unknown, but an explicit 37 °C survives reload without a write."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    entity = _entity(ha, entry, "number", "heater_protector_temperature")
    assert ha.states.is_state(entity, "unknown")
    assert await ha.config_entries.async_unload(entry.entry_id)
    legacy = StoredState(State(entity, "37"), NumberExtraStoredData(40, 0, 0.1, "°C", 37), dt_util.utcnow()).as_dict()
    del legacy["entity_registry_id"]
    legacy["extra_data"]["heater_setting_known"] = True
    restore = async_get_restore_state(ha)
    await restore.store.async_save([legacy])
    await restore.async_load()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(entity, "unknown")
    assert not _payloads(ble, 47)
    await _call(ha, "number", "set_value", entity_id=entity, value=37)
    assert _payloads(ble, 47) == ["25 00"]
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert float(ha.states.get(entity).state) == 37
    assert ha.states.get(entity).attributes["assumed_state"] is True
    assert not _payloads(ble, 47)


async def test_heater_protector_survives_disabled_number_reload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A disabled protector retains its confirmed limit and never writes on reload."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)
    await _call(ha, "number", "set_value", entity_id=protector, value=30)
    er.async_get(ha).async_update_entity(protector, disabled_by=er.RegistryEntryDisabler.USER)
    await ha.async_block_till_done()
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert not _payloads(ble, 47)
    with pytest.raises(ServiceValidationError, match="28.0"):
        await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=29)
    with pytest.raises(ServiceValidationError, match="28.0"):
        await _call(
            ha,
            DOMAIN,
            "set_heater_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "18:00", "temperature_c": 29}],
        )
    assert not _payloads(ble, 43)


async def test_heater_legacy_confirmed_protector_migrates_when_disabled(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Confirmed legacy native data is migrated even when its entity is disabled."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    assert await ha.config_entries.async_unload(entry.entry_id)
    legacy = StoredState(
        State(protector, "30"), NumberExtraStoredData(37, 12, 0.1, "°C", 30), dt_util.utcnow()
    ).as_dict()
    del legacy["entity_registry_id"]
    legacy["extra_data"]["protection_confirmed"] = True
    restore = async_get_restore_state(ha)
    await restore.store.async_save([legacy])
    await restore.async_load()
    er.async_get(ha).async_update_entity(protector, disabled_by=er.RegistryEntryDisabler.USER)
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    ble.writes.clear()
    with pytest.raises(ServiceValidationError, match="28.0"):
        await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=29, power_watts=200)
    assert not _payloads(ble, 43)
    assert not _payloads(ble, 47)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="28.0"):
        await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=29, power_watts=200)


async def test_heater_disabled_unconfirmed_legacy_protector_is_not_authoritative(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An old implicit default does not acquire authority through migration."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    assert await ha.config_entries.async_unload(entry.entry_id)
    legacy = StoredState(
        State(protector, "30"), NumberExtraStoredData(37, 12, 0.1, "°C", 30), dt_util.utcnow()
    ).as_dict()
    del legacy["entity_registry_id"]
    legacy["extra_data"]["heater_setting_known"] = True
    restore = async_get_restore_state(ha)
    await restore.store.async_save([legacy])
    await restore.async_load()
    er.async_get(ha).async_update_entity(protector, disabled_by=er.RegistryEntryDisabler.USER)
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=29, power_watts=200)
    assert _payloads(ble, 43) == ["01 1d 00 14"]
    assert not _payloads(ble, 47)


async def test_heater_queued_bounds_rechecked_after_protector_write(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A target queued during a protector write cannot use its stale UI ceiling."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    target = _entity(ha, entry, "number", "heater_temperature")
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)
    pause = proxy.pause_write(HEATER, 47)
    first = asyncio.create_task(
        ha.services.async_call("number", "set_value", {"entity_id": protector, "value": 30}, blocking=True)
    )
    await pause.wait()
    second = asyncio.create_task(
        ha.services.async_call("number", "set_value", {"entity_id": target, "value": 29}, blocking=True)
    )
    await asyncio.sleep(0)
    pause.release.set()
    await first
    with pytest.raises(ServiceValidationError, match="28.0"):
        await second
    assert _payloads(ble, 47) == ["1e 00"]
    assert len(_payloads(ble, 43)) == 1


async def test_heater_queued_protector_checks_new_scene(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A scene saved while a protector command waits raises its minimum before BLE."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)
    pause = proxy.pause_write(HEATER, 43)
    first = asyncio.create_task(
        ha.services.async_call(
            DOMAIN,
            "set_heater_schedule",
            {"entry_id": entry.entry_id, "periods": [{"start": "08:00", "end": "18:00", "temperature_c": 30}]},
            blocking=True,
        )
    )
    await pause.wait()
    second = asyncio.create_task(
        ha.services.async_call("number", "set_value", {"entity_id": protector, "value": 30}, blocking=True)
    )
    await asyncio.sleep(0)
    pause.release.set()
    await first
    with pytest.raises(ServiceValidationError, match="32.0"):
        await second
    assert not _payloads(ble, 47)


async def test_vivid_fan_thresholds_and_switches_restore_across_reload(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """VIVID III fan speed, hysteresis thresholds, and switch states restore accurately across reload."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    fan = _entity(ha, entry, "fan", "fan")
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    protection = _entity(ha, entry, "switch", "temp_protect")
    indicator = _entity(ha, entry, "switch", "bluetooth_led")
    assert ha.states.is_state(protection, "off") and ha.states.is_state(indicator, "off") and not _payloads(ble, 5)

    await _call(ha, "switch", "toggle", entity_id=protection)
    assert ha.states.is_state(protection, "on") and _payloads(ble, 5) == ["30 ff ff"]
    await _call(ha, "fan", "set_percentage", entity_id=fan, percentage=53)
    await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
    assert ha.states.get(fan).attributes["preset_mode"] == "Auto"
    await _call(ha, "fan", "turn_off", entity_id=fan)
    assert ha.states.is_state(fan, "off")
    assert ha.states.is_state(start, "unknown") and ha.states.is_state(stop, "unknown")
    with pytest.raises(ServiceValidationError, match="Set both"):
        await _call(ha, "number", "set_value", entity_id=start, value=40)
    await _call(ha, DOMAIN, "set_vivid_fan_thresholds", entry_id=entry.entry_id, start_c=40, stop_c=33)
    await _call(ha, "number", "set_value", entity_id=stop, value=36)
    assert _payloads(ble, 45) == ["28 21", "28 24"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(protection, "on") and "assumed_state" not in ha.states.get(protection).attributes
    assert ha.states.is_state(indicator, "off") and _payloads(ble, 5) == []
    assert _payloads(ble, 45) == []
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (40, 36)
    await _call(ha, "fan", "turn_on", entity_id=fan)
    assert (ha.states.get(fan).state, ha.states.get(fan).attributes["percentage"]) == ("on", 53)
    assert "assumed_state" not in ha.states.get(fan).attributes and _payloads(ble, 15) == ["35"]


async def test_vivid_legacy_thresholds_are_display_only(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Legacy defaults cannot become trusted write companions, even after another reload."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    now = dt_util.utcnow()
    restored = [
        StoredState(State(entity, str(value)), NumberExtraStoredData(60, 15, 1, "°C", value), now).as_dict()
        for entity, value in ((start, 38), (stop, 33))
    ]
    for record in restored:
        del record["entity_registry_id"]
    assert await ha.config_entries.async_unload(entry.entry_id)
    restore = async_get_restore_state(ha)
    await restore.store.async_save(restored)
    await restore.async_load()
    ble.writes.clear()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    for _ in range(2):
        assert [float(ha.states.get(entity).state) for entity in (start, stop)] == [38, 33]
        with pytest.raises(ServiceValidationError, match="Set both"):
            await _call(ha, "number", "set_value", entity_id=start, value=40)
        assert not _payloads(ble, 45)
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done()


async def test_vivid_auto_restore_does_not_send_commands(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Restoring the Auto preset never sends Auto to the lamp."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    fan = _entity(ha, entry, "fan", "fan")
    await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(fan).attributes["preset_mode"] == "Auto"
    assert "11 ff ff" not in _payloads(ble, 5)


async def test_vivid_pair_validation_and_disabled_partner(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The service validates exact pairs and retains the latest pair with a disabled number."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    for start_c, stop_c in ((30, 30), (30, 29), (61, 30), (30, 14), (30.5, 25)):
        with pytest.raises(vol.Invalid):
            await _call(ha, DOMAIN, "set_vivid_fan_thresholds", entry_id=entry.entry_id, start_c=start_c, stop_c=stop_c)
    assert not _payloads(ble, 45)
    registry = er.async_get(ha)
    registry.async_update_entity(stop, disabled_by=er.RegistryEntryDisabler.USER)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_vivid_fan_thresholds", entry_id=entry.entry_id, start_c=40, stop_c=35)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=start, value=42)
    assert _payloads(ble, 45) == ["2a 23"]

    # Re-enabling start after stop received a newer confirmed pair must pick the newer pair.
    registry.async_update_entity(stop, disabled_by=None)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (42, 35)
    registry.async_update_entity(start, disabled_by=er.RegistryEntryDisabler.USER)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_vivid_fan_thresholds", entry_id=entry.entry_id, start_c=40, stop_c=35)
    await _call(ha, "number", "set_value", entity_id=stop, value=36)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    registry.async_update_entity(start, disabled_by=None)
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (40, 36)
    assert not _payloads(ble, 45)
    await _call(ha, "number", "set_value", entity_id=start, value=43)
    assert _payloads(ble, 45) == ["2b 24"]


async def test_heater_restores_assumed_settings_mode_and_polls_quarterly(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Restore mode/settings without BLE, omit LED schedule sensor, and poll readings every 15 min."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    assert er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{entry.unique_id}_schedule_points") is None
    mode = _entity(ha, entry, "select", "heater_mode")
    unit = _entity(ha, entry, "select", "heater_temperature_unit")
    automatic_power = _entity(ha, entry, "switch", "heater_auto_heating")
    backlight = _entity(ha, entry, "switch", "heater_backlight")
    entities = (mode, unit, automatic_power, backlight)
    assert [ha.states.get(entity).state for entity in entities] == ["unknown", "unknown", "off", "off"]

    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    await _call(ha, "select", "select_option", entity_id=unit, option="°F")
    await _call(ha, "switch", "turn_on", entity_id=backlight)
    assert _payloads(ble, 5) == ["12 ff ff", "2d ff ff"] and _payloads(ble, 56) == ["c8 c8 c8 c8 7f"]
    assert [ha.states.get(entity).state for entity in entities] == ["auto", "°F", "off", "on"]
    assert ha.states.get(mode).attributes["assumed_state"] is True

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert [ha.states.get(entity).state for entity in entities] == ["auto", "°F", "off", "on"]
    assert ha.states.get(unit).attributes["assumed_state"] is True
    assert all("assumed_state" not in ha.states.get(entity).attributes for entity in (automatic_power, backlight))
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]

    coordinator = ha.data[DOMAIN][entry.entry_id].coordinator
    assert coordinator._remove_status_refresh is not None  # noqa: SLF001 - the 15-minute timer is running
    ble.writes.clear()
    await coordinator._async_refresh_status(datetime.now())  # noqa: SLF001, DTZ005 - one timer tick
    assert _payloads(ble, 4) == ["01"]

    power = _entity(ha, entry, "number", "heater_power")
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)
    ble.writes.clear()
    ble.expect(90, 43, fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to set"):
        await _call(ha, "number", "set_value", entity_id=power, value=400)
    assert _payloads(ble, 5) == ["0b ff ff"] * 3 and ha.states.is_state(mode, "unknown")


async def test_heater_legacy_implicit_defaults_are_not_restored(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Old saved defaults have no provenance and must not become paired write values."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    temp = _entity(ha, entry, "number", "heater_temperature")
    power = _entity(ha, entry, "number", "heater_power")
    now = dt_util.utcnow()
    restored = [
        StoredState(State(entity_id, str(value)), NumberExtraStoredData(maximum, 0, step, unit, value), now).as_dict()
        for entity_id, value, maximum, step, unit in ((temp, 25, 99, 0.1, "°C"), (power, 200, 2000, 10, "W"))
    ]
    for record in restored:
        del record["entity_registry_id"]
    assert await ha.config_entries.async_unload(entry.entry_id)
    restore = async_get_restore_state(ha)
    await restore.store.async_save(restored)
    await restore.async_load()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(temp, "unknown") and ha.states.is_state(power, "unknown")
    ble.writes.clear()
    with pytest.raises(ServiceValidationError, match="set both"):
        await _call(ha, "number", "set_value", entity_id=power, value=600)
    assert not _payloads(ble, 43)


async def test_heater_settings_survive_unavailable_reload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Unavailable HA states retain confirmed native setpoints for subsequent paired writes."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    temp = _entity(ha, entry, "number", "heater_temperature")
    power = _entity(ha, entry, "number", "heater_power")
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=26, power_watts=600)

    coordinator = ha.data[DOMAIN][entry.entry_id].coordinator
    coordinator._available = False  # noqa: SLF001 - simulate the Bluetooth device going offline
    coordinator.async_update_listeners()
    await ha.async_block_till_done()
    assert ha.states.is_state(temp, "unavailable") and ha.states.is_state(power, "unavailable")

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert float(ha.states.get(temp).state) == 26 and float(ha.states.get(power).state) == 600
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=power, value=800)
    assert _payloads(ble, 43) == ["00 1a 00 50"]


async def test_heater_unknown_pair_rejects_writes_and_survives_reload(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Cold values and old implicit defaults cannot be used in a shared frame."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    temp = _entity(ha, entry, "number", "heater_temperature")
    power = _entity(ha, entry, "number", "heater_power")
    assert ha.states.is_state(temp, "unknown") and ha.states.is_state(power, "unknown")
    ble.writes.clear()
    for service, data in (
        ("set_heater_auto_defaults", {"temperature_c": 26}),
        ("set_heater_auto_defaults", {"power_watts": 600}),
        ("set_heater_schedule", {"periods": []}),
    ):
        with pytest.raises(ServiceValidationError, match="chihiros.set_heater_auto_defaults"):
            await _call(ha, DOMAIN, service, entry_id=entry.entry_id, **data)
    for entity, value in ((temp, 26), (power, 600)):
        with pytest.raises(ServiceValidationError, match="chihiros.set_heater_auto_defaults"):
            await _call(ha, "number", "set_value", entity_id=entity, value=value)
    assert _payloads(ble, 43) == [] and _payloads(ble, 5) == []
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=26, power_watts=600)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert float(ha.states.get(temp).state) == 26 and float(ha.states.get(power).state) == 600
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=power, value=800)
    assert _payloads(ble, 43) == ["00 1a 00 50"]


async def test_heater_schedule_writes_scenes_like_the_app(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """``set_heater_schedule`` validates, replaces/clears scenes, and removes obsolete draft entities."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    registry = er.async_get(ha)
    mode = _entity(ha, entry, "select", "heater_mode")
    device_id = registry.async_get(mode).device_id
    obsolete = [
        registry.async_get_or_create(
            "button", DOMAIN, f"{entry.unique_id}_heater_schedule_save", config_entry=entry, device_id=device_id
        ).entity_id,
        registry.async_get_or_create(
            "time", DOMAIN, f"{entry.unique_id}_heater_scene_1_start", config_entry=entry, device_id=device_id
        ).entity_id,
    ]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert all(registry.async_get(entity_id) is None for entity_id in obsolete)
    assert ha.states.get(mode).attributes["saved_heater_schedule"] is None

    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    assert _payloads(ble, 5) == ["12 ff ff"]
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)
    ble.writes.clear()

    await _call(
        ha,
        DOMAIN,
        "set_heater_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "20:30", "temperature_c": 26.5}],
    )
    frames = [(frame[0], frame[5], frame[6:-1].hex(" ")) for frame in ble.writes]
    assert frames[-4][0:3] == (90, 5, "28 ff ff")
    assert frames[-3] == (90, 5, "12 ff ff")
    assert frames[-2][:2] == (90, 43) and frames[-2][2].startswith("01 ")
    assert frames[-1] == (165, 25, "08 00 14 1e 00 7f 1a 32 ff ff ff ff ff ff")
    saved = [{"start": "08:00", "end": "20:30", "temperature_c": 26.5}]
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == saved
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == saved

    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="overlap"):
        await _call(
            ha,
            DOMAIN,
            "set_heater_schedule",
            entry_id=entry.entry_id,
            periods=[
                {"start": "08:00", "end": "20:30", "temperature_c": 26.5},
                {"start": "19:00", "end": "22:00", "temperature_c": 25.0},
            ],
        )
    assert not ble.writes
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == saved

    await _call(ha, DOMAIN, "set_heater_schedule", entry_id=entry.entry_id, periods=[])
    assert _payloads(ble, 5) == ["28 ff ff", "12 ff ff"]
    assert _payloads(ble, 25) == []
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == []
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == []

    ble.expect(165, 25, fail=True)
    with pytest.raises(HomeAssistantError, match="Could not write"):
        await _call(
            ha,
            DOMAIN,
            "set_heater_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "20:30", "temperature_c": 26.5}],
        )
    assert ha.states.get(mode).attributes["saved_heater_schedule"] is None
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(mode).attributes["saved_heater_schedule"] is None

    ble.writes.clear()
    await _call(ha, "select", "select_option", entity_id=mode, option="manual")
    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    assert _payloads(ble, 5) == ["0b ff ff", "12 ff ff"]
    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_heater_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "20:30", "temperature_c": 40}],
        )


async def test_fake_heater_scene_boundaries_telemetry_and_manual_override(ha: HomeAssistant) -> None:
    """Simulated heater respects scene boundaries, manual overrides, bounded power, and empty schedules."""
    from custom_components.chihiros.fake import create_fake_device, fake_simulator
    from custom_components.chihiros.lib.chihiros_led_control.protocol.heater import HeaterScene

    heater = create_fake_device("FA:CE:C0:00:00:10")
    heater_sim = fake_simulator(heater)
    assert heater_sim is not None
    monday = datetime(2026, 1, 5, 22)
    scene = HeaterScene(time(22), time(2), 26.0, weekdays=0x40)
    heater_sim.async_start_simulation("auto", (scene,))
    for instant, watts in (
        (datetime(2026, 1, 5, 21, 59), 0),
        (monday, 30),
        (datetime(2026, 1, 6), 30),
        (datetime(2026, 1, 6, 1, 59), 30),
        (datetime(2026, 1, 6, 2), 0),
        (datetime(2026, 1, 6, 22), 0),
    ):
        heater_sim.async_advance_minute(instant)
        assert heater.measured_power_watts == watts

    await heater.set_temperature(23.0)
    heater_sim.async_advance_minute(monday)
    assert heater.measured_power_watts == 0
    await heater.set_auto_mode()
    await heater.set_automatic_power(True)
    heater_sim.async_advance_minute(monday)
    assert heater.measured_power_watts == 30 and heater.setting_temperature_celsius == 23.0

    await heater.replace_scenes((HeaterScene(time(22), time(0), 26.0),))
    heater_sim.async_advance_minute(datetime(2026, 1, 5, 23, 58))
    assert heater.measured_power_watts == 30
    heater_sim.async_advance_minute(datetime(2026, 1, 5, 23, 59))
    assert heater.measured_power_watts == 0

    telemetry = create_fake_device("FA:CE:C0:00:00:10")
    telemetry_sim = fake_simulator(telemetry)
    assert telemetry_sim is not None
    telemetry_sim.async_start_simulation("manual", ())
    telemetry.restore_setting_temperature(25.0)
    assert telemetry.measured_power_watts == 30
    before = telemetry.current_temperature_celsius
    telemetry_sim.async_advance_minute(datetime(2026, 1, 5, 12))
    assert telemetry.current_temperature_celsius > before
    await telemetry.set_power(10)
    assert telemetry.measured_power_watts == 10
    await telemetry.set_temperature(23.0)
    assert telemetry.measured_power_watts == 0
    await telemetry.set_temperature(26.0)
    assert telemetry.measured_power_watts == 10
    await telemetry.replace_scenes(())
    assert telemetry.measured_power_watts == 0
    telemetry_sim.async_advance_minute(datetime(2026, 1, 5, 12, 1))
    assert telemetry.measured_power_watts == 0


async def test_heater_measurement_and_configured_power_are_independent(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Captured reports update sensors without replacing requested setpoints."""
    ble = ScriptedResponder()
    boot_reports = [
        bytes.fromhex("5b 06 0e 00 01 0a 00 00 cb ff ff ff 22 05 00 22"),
        bytes.fromhex("5b 01 10 00 01 0b 00 00 00 00 00 00 14 00 0b 33 50 22"),
    ]
    temperature_report = bytes.fromhex("5b 06 0e 01 7b 25 00 1e 0b ff 00 fa 00")
    ble.expect(90, 4, [1], respond=boot_reports)
    ble.expect(90, 43, respond=[temperature_report])
    ble.expect(165, 43, respond=[temperature_report])
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    target = _entity(ha, entry, "number", "heater_temperature")
    power = _entity(ha, entry, "number", "heater_power")
    measured_power = _entity(ha, entry, "sensor", "heater_measured_power_watts")
    water = _entity(ha, entry, "sensor", "heater_current_temperature_celsius")
    mode = _entity(ha, entry, "select", "heater_mode")
    await _call(ha, "number", "set_value", entity_id=target, value=25.2)
    assert ha.states.is_state(mode, "manual")
    await _call(ha, "number", "set_value", entity_id=power, value=400)
    assert _payloads(ble, 43) == ["00 19 14 14", "00 19 14 28"]
    assert tuple(float(ha.states.get(entity).state) for entity in (target, power, water, measured_power)) == (
        25.2,
        400,
        25,
        30,
    )


async def test_standalone_fan_end_to_end_lifecycle(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Standalone DYFAN creates ChihirosFan entities, handles telemetry, persists schedules, and cleans up."""
    from custom_components.chihiros import frontend
    from custom_components.chihiros.standalone_fan import fan_schedule_store

    ble = ScriptedResponder()
    temp_frame = bytes([0x5B, 0x01, 0x0B, 0x00, 0x01, 0x25, 0x09, 0xF6, 0x0A, 0x28, 0x01, 0x18, 0x00])
    ble.expect(0x5A, 7, respond=lambda _frame: [temp_frame])
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    fan_id = _entity(ha, entry, "fan", "fan")
    temp_id = _entity(ha, entry, "sensor", "fan_temperature_celsius")
    ambient_temp_id = _entity(ha, entry, "sensor", "fan_ambient_temperature_celsius")
    humidity_id = _entity(ha, entry, "sensor", "fan_humidity_percent")
    low_id = _entity(ha, entry, "number", "fan_low_temp")
    high_id = _entity(ha, entry, "number", "fan_high_temp")
    registry = er.async_get(ha)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{entry.unique_id}_firmware_version") is None
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{entry.unique_id}_schedule_points") is None

    await _call(ha, "fan", "turn_on", entity_id=fan_id, percentage=60)
    assert ha.states.is_state(fan_id, "on")
    assert ha.states.get(temp_id).state == "28.0"
    assert ha.states.get(ambient_temp_id).state == "26.0"
    assert ha.states.get(humidity_id).state == "25.5"

    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=24, start_c=28)
    assert ha.states.get(fan_id).attributes["preset_mode"] == "Auto"
    assert ha.states.is_state(fan_id, "on")
    assert ha.states.get(low_id).attributes["max"] == 99
    assert ha.states.get(high_id).attributes["min"] == 1

    await _call(ha, "fan", "turn_on", entity_id=fan_id, percentage=60, preset_mode="Auto")
    assert ha.states.get(fan_id).attributes["preset_mode"] == "Auto"

    await _call(
        ha,
        DOMAIN,
        "set_fan_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "09:00", "end": "18:00", "speed": 70, "weekdays": 64}],
    )
    assert ha.states.get(fan_id).attributes["preset_mode"] == "Timed"
    assert ha.states.get(fan_id).attributes["saved_fan_schedule"][0]["weekdays"] == 64
    assert ha.states.get(fan_id).attributes["saved_fan_schedule"][0]["temperature_c"] == 25
    assert [f[6:14] for f in ble.writes if f[0] == 0xA5 and f[5] == 25][-1] == bytes([9, 0, 18, 0, 0, 64, 70, 25])

    await _call(
        ha,
        DOMAIN,
        "set_fan_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "09:00", "end": "18:00", "speed": 70, "temperature_c": 27, "weekdays": 64}],
    )
    assert ha.states.get(fan_id).attributes["saved_fan_schedule"][0]["temperature_c"] == 27
    assert [f[6:14] for f in ble.writes if f[0] == 0xA5 and f[5] == 25][-1] == bytes([9, 0, 18, 0, 0, 64, 70, 27])

    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_fan_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "09:00", "end": "18:00", "speed": 50, "temperature_c": 101}],
        )

    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_fan_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "25:00", "end": "18:00", "speed": 50}],
        )

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(fan_id).attributes["preset_mode"] == "Timed"
    device_id = er.async_get(ha).async_get(fan_id).device_id
    assert frontend.device_entities(ha, device_id)["kind"] == "fan"

    assert await ha.config_entries.async_remove(entry.entry_id)
    await ha.async_block_till_done()
    assert await fan_schedule_store(ha, STANDALONE_FAN).async_load() is None


@pytest.mark.parametrize("operation", ["service", "preset"])
async def test_fan_schedule_failed_replacement_requires_explicit_recovery(
    ha: HomeAssistant, proxy: PeripheralProxy, operation: str
) -> None:
    """A reset followed by a failed period cannot restore a stale active program."""
    from bleak_retry_connector import BleakError

    ble = ScriptedResponder()
    failed = False

    def fail_period(_frame: bytes) -> list[bytes]:
        if failed:
            raise BleakError("period write failed")
        return []

    ble.expect(0xA5, 25, respond=fail_period)
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    fan = _entity(ha, entry, "fan", "fan")
    period = {"start": "09:00", "end": "21:00", "speed": 60}
    await _call(ha, DOMAIN, "set_fan_schedule", entry_id=entry.entry_id, periods=[period])
    failed = True
    with pytest.raises(HomeAssistantError):
        if operation == "service":
            await _call(ha, DOMAIN, "set_fan_schedule", entry_id=entry.entry_id, periods=[{**period, "speed": 70}])
        else:
            await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Timed")
    assert any(frame[5:7] == bytes((5, 0x28)) for frame in ble.writes)
    assert ha.states.get(fan).attributes["fan_schedule_uncertain"] is True
    assert ha.states.get(fan).attributes.get("preset_mode") is None
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(fan).attributes["fan_schedule_uncertain"] is True
    before = len(ble.writes)
    with pytest.raises(ServiceValidationError, match="set_fan_schedule"):
        await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Timed")
    assert len(ble.writes) == before
    failed = False
    await _call(ha, DOMAIN, "set_fan_schedule", entry_id=entry.entry_id, periods=[period])
    assert ha.states.get(fan).attributes["fan_schedule_uncertain"] is False
    assert ha.states.get(fan).attributes["preset_mode"] == "Timed"


async def test_fan_schedule_compare_and_replace(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Competing edits based on the same saved fan schedule cannot both write."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    fan = _entity(ha, entry, "fan", "fan")
    first = {"start": "09:00", "end": "21:00", "speed": 60}
    await _call(ha, DOMAIN, "set_fan_schedule", entry_id=entry.entry_id, periods=[first])

    writes_before = len([frame for frame in ble.writes if frame[5] == 25])
    outcomes = await asyncio.gather(
        *(
            _call(
                ha,
                DOMAIN,
                "set_fan_schedule",
                entry_id=entry.entry_id,
                expected=[first],
                periods=[{**first, "speed": speed}],
            )
            for speed in (37, 75)
        ),
        return_exceptions=True,
    )
    conflicts = [result for result in outcomes if isinstance(result, HomeAssistantError)]
    assert len(conflicts) == 1
    assert conflicts[0].translation_key == "fan_schedule_stale"
    assert len([frame for frame in ble.writes if frame[5] == 25]) == writes_before + 1
    winner = 75 if isinstance(outcomes[0], HomeAssistantError) else 37
    assert ha.states.get(fan).attributes["saved_fan_schedule"][0]["speed"] == winner


async def test_fan_threshold_service_writes_only_an_exact_valid_pair(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Apply both thresholds in a single BLE command and reject invalid pairs without a write."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    fan = _entity(ha, entry, "fan", "fan")
    stop = _entity(ha, entry, "number", "fan_low_temp")
    start = _entity(ha, entry, "number", "fan_high_temp")

    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=29, start_c=31)
    for low, high in ((31, 31), (32, 31), (29.5, 31), (-1, 31), (29, 101), (False, True)):
        with pytest.raises(vol.Invalid):
            await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=low, start_c=high)
    assert [frame[6:8] for frame in ble.writes if frame[5] == 33] == [bytes((29, 31))]
    assert ha.states.get(fan).attributes["preset_mode"] == "Auto"
    assert [float(ha.states.get(entity).state) for entity in (stop, start)] == [29, 31]


async def test_fan_unknown_thresholds_require_explicit_pair(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Neither Auto nor a single threshold may invent an unknown companion."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    low = _entity(ha, entry, "number", "fan_low_temp")
    high = _entity(ha, entry, "number", "fan_high_temp")
    fan = _entity(ha, entry, "fan", "fan")
    assert [ha.states.get(entity).state for entity in (low, high)] == ["unknown", "unknown"]
    for entity, value in ((low, 24), (high, 30)):
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "number", "set_value", entity_id=entity, value=value)
    with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
        await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
    assert not [frame for frame in ble.writes if frame[5] == 33]
    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=24, start_c=30)
    with pytest.raises(ServiceValidationError, match="lower"):
        await _call(ha, "number", "set_value", entity_id=low, value=31)
    assert [frame[6:8] for frame in ble.writes if frame[5] == 33] == [bytes((24, 30))]
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert [float(ha.states.get(entity).state) for entity in (low, high)] == [24, 30]
    assert not [frame for frame in ble.writes if frame[5] == 33]


async def test_fan_upgrade_requires_confirmation_for_unmarked_pair(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A complete v2.2.0 pair may have been migrated from display-only values."""
    from custom_components.chihiros.standalone_fan import fan_schedule_store

    await fan_schedule_store(ha, STANDALONE_FAN).async_save(
        {"mode": "Auto", "periods": [], "temp_pair": {"low": 24, "high": 30}}
    )
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    fan = _entity(ha, entry, "fan", "fan")
    low = _entity(ha, entry, "number", "fan_low_temp")
    assert float(ha.states.get(low).state) == 24
    with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
        await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
    with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
        await _call(ha, "number", "set_value", entity_id=low, value=25)
    assert not [frame for frame in ble.writes if frame[5] == 33]
    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=23, start_c=31)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, "number", "set_value", entity_id=low, value=25)
    assert [frame[6:8] for frame in ble.writes if frame[5] == 33] == [bytes((23, 31)), bytes((25, 31))]


async def test_fan_partial_stored_thresholds_remain_partial(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Restored partial pairs stay unknown on the missing side and never cause a write."""
    from custom_components.chihiros.standalone_fan import fan_schedule_store

    for address, pair in (
        (STANDALONE_FAN, {"low": 24, "high": None}),
        ("AA:BB:CC:00:00:25", {"low": None, "high": 30}),
    ):
        await fan_schedule_store(ha, address).async_save({"mode": "Auto", "periods": [], "temp_pair": pair})
        ble = ScriptedResponder()
        proxy.advertise(address, "DYFAN-test", ble)
        entry = await _add_device(ha, address)
        low = _entity(ha, entry, "number", "fan_low_temp")
        high = _entity(ha, entry, "number", "fan_high_temp")
        fan = _entity(ha, entry, "fan", "fan")
        assert [ha.states.get(entity).state for entity in (low, high)] == [
            "unknown" if value is None else str(float(value)) for value in (pair["low"], pair["high"])
        ]
        known, missing = (low, high) if pair["low"] is not None else (high, low)
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "number", "set_value", entity_id=known, value=27)
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "number", "set_value", entity_id=missing, value=27)
        assert not [frame for frame in ble.writes if frame[5] == 33]
        await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=24, start_c=27)
        assert [frame[6:8] for frame in ble.writes if frame[5] == 33] == [bytes((24, 27))]


async def test_fan_threshold_pair_survives_disabled_peer(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A disabled number cannot lose or overwrite the last accepted threshold pair."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    low = _entity(ha, entry, "number", "fan_low_temp")
    high = _entity(ha, entry, "number", "fan_high_temp")
    await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=24, start_c=31)
    registry = er.async_get(ha)
    registry.async_update_entity(high, disabled_by=er.RegistryEntryDisabler.USER)
    await ha.async_block_till_done()
    await _call(ha, "number", "set_value", entity_id=low, value=30)
    assert any(frame[5] == 33 and frame[6:8] == bytes((30, 31)) for frame in ble.writes)

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    registry.async_update_entity(high, disabled_by=None)
    await ha.async_block_till_done()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert [float(ha.states.get(entity).state) for entity in (low, high)] == [30, 31]
    await _call(ha, "number", "set_value", entity_id=high, value=35)
    assert ble.writes[-1][5:8] == bytes((33, 30, 35))


async def _assert_fan_legacy_threshold_restore(
    ha: HomeAssistant, proxy: PeripheralProxy, address: str, restored_high: int | None
) -> None:
    from custom_components.chihiros.standalone_fan import fan_schedule_store

    ble = ScriptedResponder()
    proxy.advertise(address, "DYFAN-test", ble)
    entry = await _add_device(ha, address)
    low = _entity(ha, entry, "number", "fan_low_temp")
    high = _entity(ha, entry, "number", "fan_high_temp")
    fan = _entity(ha, entry, "fan", "fan")
    now = dt_util.utcnow()
    restored = [
        StoredState(
            State(entity_id, str(value)),
            NumberExtraStoredData(maximum, minimum, 1, "°C", value),
            now,
        ).as_dict()
        for entity_id, value, minimum, maximum in ((low, 20, 0, 99), (high, restored_high, 1, 100))
        if value is not None
    ]
    for record in restored:
        del record["entity_registry_id"]
    assert await ha.config_entries.async_unload(entry.entry_id)
    er.async_get(ha).async_update_entity(high, disabled_by=er.RegistryEntryDisabler.USER)
    await fan_schedule_store(ha, address).async_save({"mode": "Manual", "periods": []})
    restore = async_get_restore_state(ha)
    await restore.store.async_save(restored)
    await restore.async_load()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    assert not [frame for frame in ble.writes if frame[5] == 33]
    ble.writes.clear()
    if restored_high is None:
        assert ha.states.get(low).state == "20.0"
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "number", "set_value", entity_id=low, value=21)
        assert not [frame for frame in ble.writes if frame[5] == 33]
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done()
        assert ha.states.get(low).state == "20.0"
        assert not [frame for frame in ble.writes if frame[5] == 33]
    else:
        assert ha.states.get(low).state == "20.0"
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
        with pytest.raises(ServiceValidationError, match="set_fan_thresholds"):
            await _call(ha, "number", "set_value", entity_id=low, value=21)
        assert not [frame for frame in ble.writes if frame[5] == 33]
        assert ha.states.get(fan).attributes["fan_thresholds_confirmed"] is False
        await _call(ha, DOMAIN, "set_fan_thresholds", entry_id=entry.entry_id, stop_c=20, start_c=restored_high)
        assert ble.writes[-1][5:8] == bytes((33, 20, restored_high))
        assert ha.states.get(fan).attributes["fan_thresholds_confirmed"] is True


async def test_fan_legacy_thresholds_restore_with_disabled_peer(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Migrate legacy thresholds before disabled number entities are constructed."""
    for address, restored_high in ((STANDALONE_FAN, None), ("AA:BB:CC:00:00:25", 28), ("AA:BB:CC:00:00:26", 34)):
        await _assert_fan_legacy_threshold_restore(ha, proxy, address, restored_high)


async def test_fake_heater_recomputes_power_on_scene_write_and_clear() -> None:
    """FakeHeaterSimulator immediately reflects heating power after replace_scenes writes or clears scenes."""
    from datetime import time

    from chihiros_led_control.protocol.heater import HeaterScene
    from custom_components.chihiros.fake import create_fake_device

    heater = create_fake_device("FA:CE:C0:00:00:10")
    await heater.set_state(25.0, 200)
    await heater.replace_scenes(
        (
            HeaterScene(time(22, 0), time(8, 0), 30.0),
            HeaterScene(time(8, 0), time(22, 0), 30.0),
        )
    )
    assert heater.last_heater_temperature_notification is not None
    assert heater.last_heater_temperature_notification.measured_power_watts == 30

    await heater.replace_scenes(())
    assert heater.last_heater_temperature_notification.measured_power_watts == 0


async def test_set_heater_schedule_allows_non_admin_and_rejects_equal_times(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Non-admin users can save heater schedules and equal start/end times fail validation."""
    from homeassistant.auth.const import GROUP_ID_USER
    from homeassistant.core import Context

    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    await ha.auth.async_create_user("owner")
    user = await ha.auth.async_create_user("aquarist", group_ids=[GROUP_ID_USER])
    assert not user.is_admin
    ctx = Context(user_id=user.id)

    with pytest.raises(vol.Invalid, match="must differ"):
        await ha.services.async_call(
            DOMAIN,
            "set_heater_schedule",
            {"entry_id": entry.entry_id, "periods": [{"start": "08:00", "end": "08:00", "temperature_c": 26.0}]},
            blocking=True,
            context=ctx,
        )

    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=25, power_watts=200)
    await ha.services.async_call(
        DOMAIN,
        "set_heater_schedule",
        {"entry_id": entry.entry_id, "periods": [{"start": "08:00", "end": "20:00", "temperature_c": 26.0}]},
        blocking=True,
        context=ctx,
    )
    mode = _entity(ha, entry, "select", "heater_mode")
    assert ha.states.get(mode).attributes["saved_heater_schedule"] == [
        {"start": "08:00", "end": "20:00", "temperature_c": 26.0}
    ]


async def test_fake_heater_simulation_preserves_restored_target_and_power(ha: HomeAssistant) -> None:
    """Starting the fake heater simulator preserves restored target temperature and wattage."""
    from custom_components.chihiros.coordinator import ChihirosDataUpdateCoordinator
    from custom_components.chihiros.fake import async_start_fake_simulation, create_fake_device
    from custom_components.chihiros.heater_schedule import HeaterScheduleStore
    from custom_components.chihiros.models import HeaterChihirosData

    heater = create_fake_device("FA:CE:C0:00:00:10")
    heater.restore_setting_temperature(28.0)
    heater.restore_power(400)
    coordinator = ChihirosDataUpdateCoordinator(ha, heater, "FA:CE:C0:00:00:10", always_available=True)
    store = HeaterScheduleStore(ha, "FA:CE:C0:00:00:10")
    data = HeaterChihirosData("Test heater", heater, coordinator, store)
    unsub = async_start_fake_simulation(ha, data)
    try:
        assert heater.setting_temperature_celsius == 28.0
        assert heater.power_watts == 400
    finally:
        if unsub is not None:
            unsub()
        await store.async_close()
        await coordinator.async_close()


async def test_heater_auto_defaults_and_backlight_schedule_services(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Auto defaults preserve mode (flag 1) and backlight schedule persists without BLE writes."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    mode = _entity(ha, entry, "select", "heater_mode")
    temp = _entity(ha, entry, "number", "heater_temperature")
    power = _entity(ha, entry, "number", "heater_power")
    backlight = _entity(ha, entry, "switch", "heater_backlight")

    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    ble.writes.clear()
    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=27.5, power_watts=800)
    assert _payloads(ble, 43) == ["01 1b 32 50"]
    assert ha.states.is_state(mode, "auto")
    assert float(ha.states.get(temp).state) == 27.5
    assert float(ha.states.get(power).state) == 800.0

    await asyncio.gather(
        _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=26.5),
        _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, power_watts=400),
    )
    assert _payloads(ble, 43)[-1] == "01 1a 32 28"
    assert float(ha.states.get(temp).state) == 26.5
    assert float(ha.states.get(power).state) == 400.0

    with pytest.raises(vol.Invalid):
        await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id)
    with pytest.raises(vol.Invalid):
        await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, power_watts=205)

    ble.writes.clear()
    await _call(
        ha,
        DOMAIN,
        "set_heater_backlight_schedule",
        entry_id=entry.entry_id,
        start="07:30",
        end="21:30",
        weekdays=["monday", "tuesday"],
    )
    assert _payloads(ble, 56) == ["07 1e 15 1e 60"]
    expected_schedule = {"start": "07:30", "end": "21:30", "weekdays": 0x60}
    assert ha.states.is_state(backlight, "unknown")
    assert ha.states.get(backlight).attributes["backlight_schedule"] == expected_schedule

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(backlight, "unknown")
    assert ha.states.get(backlight).attributes["backlight_schedule"] == expected_schedule
    assert _payloads(ble, 56) == []

    await _call(ha, "switch", "turn_off", entity_id=backlight)
    assert _payloads(ble, 56) == ["64 64 64 64 7f"]
    assert ha.states.is_state(backlight, "off")
    assert ha.states.get(backlight).attributes["backlight_schedule"] is None

    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_heater_backlight_schedule",
            entry_id=entry.entry_id,
            start="08:00",
            end="08:00",
        )
    with pytest.raises(vol.Invalid):
        await _call(
            ha,
            DOMAIN,
            "set_heater_backlight_schedule",
            entry_id=entry.entry_id,
            start="08:00",
            end="20:00",
            weekdays=["monday"],
            frequency=64,
        )


async def test_heater_target_and_protector_dynamic_bounds(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Heater target and protector enforce the vendor app's dynamic 2 °C gap and 37 °C protector cap."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    target = _entity(ha, entry, "number", "heater_temperature")
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    assert ha.states.get(target).attributes["min"] == 10.0
    assert ha.states.get(target).attributes["max"] == 35.0
    assert ha.states.get(protector).attributes["min"] == 12.0
    assert ha.states.get(protector).attributes["max"] == 37.0

    await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=26.0, power_watts=400)
    assert ha.states.get(protector).attributes["min"] == 28.0
    await _call(ha, "number", "set_value", entity_id=protector, value=30.0)
    assert ha.states.get(target).attributes["max"] == 28.0

    ble.writes.clear()
    with pytest.raises(ServiceValidationError, match="28.0"):
        await _call(ha, DOMAIN, "set_heater_auto_defaults", entry_id=entry.entry_id, temperature_c=29.0)
    with pytest.raises(ServiceValidationError, match="28.0"):
        await _call(
            ha,
            DOMAIN,
            "set_heater_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "18:00", "temperature_c": 29.0}],
        )
    assert ble.writes == []

    await _call(
        ha,
        DOMAIN,
        "set_heater_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "18:00", "temperature_c": 27.5}],
    )
    assert ha.states.get(protector).attributes["min"] == 29.5
    with pytest.raises(ServiceValidationError):
        await _call(ha, "number", "set_value", entity_id=protector, value=29.0)

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(target).attributes["max"] == 28.0
    assert ha.states.get(protector).attributes["min"] == 29.5
    assert _payloads(ble, 47) == []


async def test_heater_protector_flush_failure_updates_state_and_ceiling(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A storage flush failure after an accepted protector write still updates HA state and ceiling."""
    from pathlib import Path

    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    target = _entity(ha, entry, "number", "heater_temperature")
    protector = _entity(ha, entry, "number", "heater_protector_temperature")
    store_path = Path(ha.config.path(".storage", f"chihiros_heater_schedule_{HEATER.lower().replace(':', '_')}"))
    store_path.mkdir()
    try:
        with pytest.raises(HomeAssistantError, match="saving failed"):
            await _call(ha, "number", "set_value", entity_id=protector, value=30.0)
        assert float(ha.states.get(protector).state) == 30.0
        assert ha.states.get(target).attributes["max"] == 28.0
    finally:
        store_path.rmdir()


async def test_heater_power_readback_reverts_after_local_write(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Device power readbacks update HA even when reverting to a previously cached power frame."""
    power_200_same = bytes([0x5B, 0x01, 0x0C, 0x00, 0x01, 0x0B, 0, 0, 0, 0, 0, 0, 20, 0, 0, 0, 10, 0])
    power_200_later = bytes([0x5B, 0x01, 0x0C, 0x00, 0x01, 0x0B, 0, 0, 0, 0, 0, 0, 20, 0, 0, 0, 11, 0])
    power_reports = [power_200_same]
    ble = ScriptedResponder()
    ble.expect(90, 4, [1], respond=lambda _frame: list(power_reports))
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    target = _entity(ha, entry, "number", "heater_temperature")
    power = _entity(ha, entry, "number", "heater_power")
    coordinator = ha.data[DOMAIN][entry.entry_id].coordinator
    assert float(ha.states.get(power).state) == 200.0

    # Local write changes HA to 400 W; identical pre-write readback (idle heater) must still revert HA to 200 W.
    await _call(ha, "number", "set_value", entity_id=target, value=25.0)
    await _call(ha, "number", "set_value", entity_id=power, value=400.0)
    assert float(ha.states.get(power).state) == 400.0
    await coordinator.async_request_status()
    await ha.async_block_till_done()
    assert float(ha.states.get(power).state) == 200.0

    # Local write to 400 W followed by a new readback with incremented heating_time must also revert HA to 200 W.
    await _call(ha, "number", "set_value", entity_id=power, value=400.0)
    assert float(ha.states.get(power).state) == 400.0
    power_reports[:] = [power_200_later]
    await coordinator.async_request_status()
    await ha.async_block_till_done()
    assert float(ha.states.get(power).state) == 200.0
