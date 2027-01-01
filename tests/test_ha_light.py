"""Home Assistant integration journeys for LED lights, schedules, and curves."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("homeassistant")

from bleak.exc import BleakError  # noqa: E402
from ha_harness import (  # noqa: E402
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
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_light_curve_manual_override_and_unload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """HA routes schedule and RGBW services and removes them once the light is unloaded."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    auto = _entity(ha, entry, "switch", "auto_mode")

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    assert _payloads(ble, 6) == ["00 08 00 32"]
    assert ha.states.is_state(auto, "on")
    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[255, 0, 0, 128])
    assert {frame[6]: frame[7] for frame in ble.writes if frame[5] == 7} == {0: 100, 1: 0, 2: 0, 3: 51}
    assert (ha.states.get(light).state, ha.states.get(auto).state) == ("on", "off")
    assert "assumed_state" not in ha.states.get(light).attributes
    await _call(ha, "light", "turn_off", entity_id=light)
    assert ha.states.is_state(light, "off")

    assert await ha.config_entries.async_unload(entry.entry_id)
    assert not ha.services.has_service(DOMAIN, "set_auto_curve")


async def test_reset_auto_curve_keeps_scenes_and_clears_only_known_curve(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Custom reset neither selects a mode nor discards the scene record."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    auto = _entity(ha, entry, "switch", "auto_mode")
    selector = {"entry_id": entry.entry_id}
    await _call(ha, DOMAIN, "set_schedule", **selector, periods=[{"start": "08:00", "end": "18:00"}])
    saved = ha.states.get(auto).attributes["saved_periods"]
    ble.writes.clear()
    await _call(ha, DOMAIN, "reset_auto_curve", **selector)
    assert _payloads(ble, 5) == ["05 ff ff"]
    assert ha.states.get(auto).attributes["saved_kind"] == "scene"
    assert ha.states.get(auto).attributes["saved_periods"] == saved
    assert ha.states.is_state(auto, "on")

    await _call(ha, DOMAIN, "set_auto_curve", **selector, curve={"0": [[480, 50]]})
    ble.writes.clear()
    await _call(ha, DOMAIN, "reset_auto_curve", **selector)
    assert _payloads(ble, 5) == ["05 ff ff"]
    assert ha.states.get(auto).attributes["saved_kind"] == "cleared"
    assert ha.states.get(auto).attributes["saved_curve"] is None
    assert ha.states.is_state(auto, "on")


async def test_reset_auto_curve_preserves_unknown_controller_mode(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Resetting custom points from unknown state must not force CUSTOM_CURVE on auto_mode turn_on."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    auto = _entity(ha, entry, "switch", "auto_mode")
    assert ha.states.get(auto).attributes["saved_kind"] == "unknown"

    ble.writes.clear()
    await _call(ha, DOMAIN, "reset_auto_curve", entry_id=entry.entry_id)
    assert _payloads(ble, 5) == ["05 ff ff"]
    assert ha.states.get(auto).attributes["saved_kind"] == "unknown"

    ble.writes.clear()
    await _call(ha, "switch", "turn_on", entity_id=auto)
    assert _payloads(ble, 5) == ["12 ff ff"]


async def test_reset_auto_curve_failure_and_temporary_override(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An outstanding temporary restore blocks reset; a submitted failure revokes curve certainty."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    auto = _entity(ha, entry, "switch", "auto_mode")
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    selector = {"entry_id": entry.entry_id}
    await _call(ha, DOMAIN, "set_auto_curve", **selector, curve={"0": [[480, 50]]})
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="End Temporary light"):
        await _call(ha, DOMAIN, "reset_auto_curve", **selector)
    assert not ble.writes
    assert ha.states.get(auto).attributes["saved_kind"] == "curve"
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    ble.expect(90, 5, [5, 255, 255], fail=True)
    with pytest.raises(HomeAssistantError, match="previous curve may be lost"):
        await _call(ha, DOMAIN, "reset_auto_curve", **selector)
    assert ha.states.get(auto).attributes["saved_kind"] == "partial"
    assert ha.states.get(auto).attributes["saved_curve"] is None


async def test_auto_mode_restores_command_but_not_schedule_inference(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Stored points don't establish the mode; the last command survives reload without replay."""
    ble = ScriptedResponder()
    snapshot = bytes.fromhex(
        "5b 15 30 00 01 fe 01 0c 0b 02 04 04 16 09 00 01 3b 02 04 02 16 00 01 0c 0b "
        "09 00 00 09 01 05 10 3b 05 11 00 00 11 01 41 15 3b 41 16 00 00 00 00 00 00"
    )
    ble.expect(90, 4, [1], respond=[snapshot])
    proxy.advertise(LIGHT, "DYNW60-test", ble)
    entry = await _add_device(ha, LIGHT)
    await ha.async_block_till_done(wait_background_tasks=True)
    auto = _entity(ha, entry, "switch", "auto_mode")
    schedule = _entity(ha, entry, "sensor", "schedule_points")
    assert ha.states.get(schedule).attributes["points"][0]["time"] == "09:00"
    assert ha.states.is_state(auto, "unknown")
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]  # auth, clock sync, status query

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    assert ha.states.is_state(auto, "on")
    assert "assumed_state" not in ha.states.get(auto).attributes

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.get(schedule).attributes["points"][0]["time"] == "09:00"
    assert ha.states.is_state(auto, "on")
    assert "assumed_state" not in ha.states.get(auto).attributes
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]

    await _call(ha, "switch", "turn_off", entity_id=auto)
    assert _payloads(ble, 5) == ["0b ff ff"]
    assert ha.states.is_state(auto, "off")

    # The clock write fails before the mode frame can be sent.
    ble.expect(90, 9, fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to (switch the schedule|write the light schedule)"):
        await _call(ha, "switch", "turn_on", entity_id=auto)
    assert _payloads(ble, 5) == ["0b ff ff"]
    assert ha.states.is_state(auto, "off")


async def test_auto_mode_restores_after_home_assistant_restart(tmp_path: Path) -> None:
    """A new HA instance restores the last schedule write and mode without replay."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYNW60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        auto = _entity(ha, entry, "switch", "auto_mode")
        sent = _entity(ha, entry, "sensor", "last_schedule_sent")
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
        assert ha.states.is_state(auto, "on")
        sent_at = ha.states.get(sent).state
        assert sent_at != "unknown"
        entry_id = entry.entry_id

    ble.writes.clear()
    async with _running_ha(tmp_path, peripheral) as ha:
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ha.config_entries.async_get_entry(entry_id).state is ConfigEntryState.LOADED
        assert ha.states.is_state(auto, "on")
        assert "assumed_state" not in ha.states.get(auto).attributes
        assert ha.states.is_state(sent, sent_at)
        assert ha.states.get(sent).attributes["curve"] == {"0": [[480, 50]]}
        assert [frame[5] for frame in ble.writes] == [4, 9, 4]


async def test_white_light_scene_service_rejects_duplicate_weekdays_before_replacing(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An invalid replacement leaves the active scene alone; midnight encodes as 23:59."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "white")
    auto = _entity(ha, entry, "switch", "auto_mode")
    await _call(ha, "light", "turn_on", entity_id=light, brightness=128)
    assert _payloads(ble, 7) == ["00 33"]
    assert ha.states.is_state(light, "on")

    selector = {"entry_id": entry.entry_id}
    period = {"start": "08:30", "end": "00:00", "brightness": 90}
    await _call(ha, DOMAIN, "set_schedule", **selector, periods=[period])
    assert _payloads(ble, 25) == ["08 1e 17 3b 00 7f 5a ff ff ff ff ff ff ff"]
    assert ha.states.is_state(auto, "on")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="only one schedule period per weekday"):
        await _call(ha, DOMAIN, "set_schedule", **selector, periods=[period, {"start": "10:00", "end": "16:00"}])
    assert ble.writes == before
    assert ha.states.get(sent).attributes["operation"] == "set_schedule"

    await _call(ha, DOMAIN, "set_schedule", **selector, periods=[])
    assert _payloads(ble, 5)[-1] == "28 ff ff"
    assert ha.states.get(sent).attributes["operation"] == "set_schedule"
    assert ha.states.get(sent).attributes["periods"] == []
    assert ha.states.get(auto).attributes["saved_kind"] == "cleared"


async def test_partial_curve_failure_is_reported_and_cleaned_up(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Invalid data cannot touch the device; a partially written curve is cleared."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    auto = _entity(ha, entry, "switch", "auto_mode")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[360, 40]]})
    last_sent = ha.states.get(sent)
    assert last_sent.attributes["curve"] == {"2": [[360, 40]]}
    await _call(ha, "switch", "turn_off", entity_id=auto)
    ble.writes.clear()
    original = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="level must be between 0 and 100"):
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[480, 101]]})
    assert ble.writes == original
    assert ha.states.is_state(auto, "off")

    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    await _call(ha, "switch", "turn_on", entity_id=auto)
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    ble.writes.clear()
    ble.expect(90, 6, [2, 17], fail=True)
    with pytest.raises(HomeAssistantError, match="previous curve may be lost"):
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[480, 50], [510, 100]]})
    assert _payloads(ble, 6) == ["02 10 64", "02 11 c8"] * 3
    assert _payloads(ble, 5)[-1] == "05 ff ff"  # custom curve reset, not an auto-mode switch
    assert ha.states.is_state(temporary, "off")
    ble.writes.clear()
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert not ble.writes
    assert ha.states.is_state(auto, "unknown")
    assert ha.states.is_state(sent, last_sent.state)
    assert ha.states.get(sent).attributes["curve"] == {"2": [[360, 40]]}

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(auto, "unknown")
    assert ha.states.is_state(sent, last_sent.state)


async def test_led_schedule_preserves_auto_mode_and_disabled_light_card_kind(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Auto-mode entity ID survives upgrade and disabling the light entity keeps card kind 'light'."""
    from custom_components.chihiros import frontend

    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    registry = er.async_get(ha)
    auto = "switch.aquarium_auto_mode"
    registry.async_update_entity(_entity(ha, entry, "switch", "auto_mode"), new_entity_id=auto)
    for suffix in ("led_schedule", "light_schedule"):
        registry.async_get_or_create("switch", DOMAIN, f"{entry.unique_id}_{suffix}", config_entry=entry)

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    for suffix in ("led_schedule", "light_schedule"):
        assert registry.async_get_entity_id("switch", DOMAIN, f"{entry.unique_id}_{suffix}") is None
    await _call(ha, "switch", "turn_on", entity_id=auto)
    assert ha.states.is_state(auto, "on") and _schedule_payloads(ble) == []

    light_entity_id = _entity(ha, entry, "light", "white")
    device_id = registry.async_get(light_entity_id).device_id
    registry.async_update_entity(light_entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    result = frontend.device_entities(ha, device_id)
    assert result["kind"] == "light" and result["lights"] == []


def _schedule_payloads(ble: ScriptedResponder) -> list[str]:
    """Return the scene schedule entries: on, off, ramp, weekdays and the first channel level."""
    return [frame[6:13].hex(" ") for frame in ble.writes if frame[0] == 165 and frame[5] == 25]


async def test_temporary_light_manual_restore_and_override(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Only restore a known target, even on extension, and respect a newer manual command."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    brightness = _entity(ha, entry, "number", "light_temporary_brightness")
    minutes = _entity(ha, entry, "number", "light_temporary_minutes")
    await _call(ha, "number", "set_value", entity_id=brightness, value=35)
    await _call(ha, "number", "set_value", entity_id=minutes, value=5)
    assert ha.states.get(temporary).attributes["can_start"] is False
    with pytest.raises(HomeAssistantError, match="known complete state"):
        await _call(ha, "switch", "turn_on", entity_id=temporary)
    assert not _payloads(ble, 7)
    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[255, 0, 0, 128])
    original = ha.states.get(light).attributes["raw_levels"]
    await _call(ha, "switch", "turn_off", entity_id=_entity(ha, entry, "switch", "auto_mode"))
    assert ha.states.get(temporary).attributes["can_start"] is True
    before = dt_util.utcnow()
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    deadline = dt_util.parse_datetime(ha.states.get(temporary).attributes["deadline"])
    assert before + timedelta(minutes=5) <= deadline <= dt_util.utcnow() + timedelta(minutes=5)
    assert ha.states.get(temporary).attributes["brightness"] == 35
    assert ha.states.get(temporary).attributes["restore_target"]["mode"] == "manual"
    await _call(ha, "number", "set_value", entity_id=brightness, value=65)
    assert ha.states.get(temporary).attributes["brightness"] == 35
    assert sorted(_payloads(ble, 7)[-4:]) == ["00 23", "01 23", "02 23", "03 23"]
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    assert ha.states.get(temporary).attributes["brightness"] == 65
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert ha.states.get(light).attributes["raw_levels"] == original
    assert sorted(_payloads(ble, 7)[-4:]) == ["00 64", "01 00", "02 00", "03 33"]
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    await _call(ha, "light", "turn_off", entity_id=light)
    assert ha.states.is_state(temporary, "off")
    ble.writes.clear()
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert not ble.writes


async def test_temporary_light_failed_restore_is_retryable(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Early Off failures stay visible and retry the original state, not the override."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    await _call(ha, "light", "turn_off", entity_id=_entity(ha, entry, "light", "white"))
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    offline = True

    def restore(_frame: bytes) -> list[bytes]:
        if offline:
            raise BleakError("offline")
        return []

    ble.expect(90, 7, [0, 0], respond=restore)
    with pytest.raises(HomeAssistantError, match="Failed to restore"):
        await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert ha.states.is_state(temporary, "on")
    assert ha.states.get(temporary).attributes["error"]
    retry = ha.states.get(temporary).attributes["deadline"]
    assert dt_util.utcnow() < dt_util.parse_datetime(retry) <= dt_util.utcnow() + timedelta(minutes=1)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(temporary).attributes["deadline"] == retry
    offline = False
    ble.writes.clear()
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert _payloads(ble, 7) == ["00 00"]
    assert ha.states.is_state(temporary, "off")
    assert not ha.states.get(temporary).attributes.get("error")


async def test_temporary_light_failed_extension_and_entry_removal(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed extension keeps the deadline, but removing the lamp discards the session."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    await _call(ha, "light", "turn_off", entity_id=_entity(ha, entry, "light", "white"))
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    deadline = ha.states.get(temporary).attributes["deadline"]
    await _call(ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "light_temporary_minutes"), value=120)
    ble.expect(90, 7, fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to apply temporary light"):
        await _call(ha, "switch", "turn_on", entity_id=temporary)
    assert ha.states.get(temporary).attributes["deadline"] == deadline
    assert ha.states.get(temporary).attributes["brightness"] is None
    await ha.config_entries.async_remove(entry.entry_id)
    ble.writes.clear()
    entry = await _add_device(ha, LIGHT)
    assert ha.states.is_state(_entity(ha, entry, "switch", "light_temporary_light"), "off")
    assert not _payloads(ble, 7)


async def test_acclimatization_survives_pre_reset_failure(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed clock sync leaves the scaled program and its restore target intact."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    acclim = _entity(ha, entry, "switch", "light_acclimatization")
    periods = [{"start": "08:00", "end": "19:00", "brightness": 80}]
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=periods)
    original = _payloads(ble, 25)
    await _call(ha, "switch", "turn_on", entity_id=acclim)
    offline = True

    def clock(_frame: bytes) -> list[bytes]:
        if offline:
            raise BleakError("clock unavailable")
        return []

    ble.expect(90, 9, respond=clock)
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="Failed to replace"):
        await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=periods)
    assert ha.states.is_state(acclim, "on")
    assert not _payloads(ble, 25)
    offline = False
    await _call(ha, "switch", "turn_off", entity_id=acclim)
    assert _payloads(ble, 25) == original


def _age_lamp_plan(config: Path, key: str, **fields: str) -> None:
    """Simulate elapsed time while HA was stopped, using its persisted timer snapshot."""
    path = config / ".storage" / f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"
    snapshot = json.loads(path.read_text())
    snapshot["data"][key].update(fields)
    path.write_text(json.dumps(snapshot))


async def test_temporary_light_expires_after_restart(tmp_path: Path) -> None:
    """A missed deadline selects the saved curve controller without rebuilding its points."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        temporary = _entity(ha, entry, "switch", "light_temporary_light")
        auto = _entity(ha, entry, "switch", "auto_mode")
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
        await _call(ha, "switch", "turn_on", entity_id=temporary)
        assert ha.states.is_state(auto, "off")
        assert ha.states.is_state(temporary, "on")
    _age_lamp_plan(tmp_path, "temporary", deadline=(dt_util.utcnow() - timedelta(minutes=1)).isoformat())
    ble.writes.clear()
    async with _running_ha(tmp_path, peripheral) as ha:
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ha.states.is_state(temporary, "off")
        assert ha.states.is_state(auto, "on")
        assert _payloads(ble, 5) == ["03 ff ff"]
        assert not _payloads(ble, 6)
        assert not _schedule_payloads(ble)


async def test_acclimatization_preserves_program(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Scale each channel of the accepted scenes, preserving days, ramps and the baseline."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    acclim = _entity(ha, entry, "switch", "light_acclimatization")
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "auto_mode"))
    assert ha.states.get(acclim).attributes["can_start"] is False
    with pytest.raises(HomeAssistantError, match="full light schedule"):
        await _call(ha, "switch", "turn_on", entity_id=acclim)
    periods = [
        {
            "start": "08:15",
            "end": "19:30",
            "ramp_up_minutes": 15,
            "weekdays": ["monday"],
            "levels": {"red": 80, "green": 40, "blue": 0, "white": 60},
        },
        {"start": "09:00", "end": "18:00", "weekdays": ["tuesday"], "brightness": 100},
    ]
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=periods)
    original = _payloads(ble, 25)
    await _call(ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "light_acclim_start"), value=25)
    await _call(ha, "switch", "turn_on", entity_id=acclim)
    assert _payloads(ble, 25)[-2].startswith("08 0f 13 1e 0f 40 14 0a 00 0f")
    assert ha.states.get(sent).attributes["periods"][1]["brightness"] == 25
    auto = _entity(ha, entry, "switch", "auto_mode")
    assert ha.states.get(auto).attributes["saved_periods"][1]["brightness"] == 100
    assert ha.states.get(acclim).attributes["can_start"] is True
    assert ha.states.is_state(acclim, "on")
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    assert ha.states.get(acclim).attributes["can_start"] is False
    with pytest.raises(HomeAssistantError, match="temporary"):
        await _call(ha, "switch", "turn_off", entity_id=acclim)
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert len(_payloads(ble, 25)) == 4
    await _call(ha, "switch", "turn_off", entity_id=acclim)
    assert _payloads(ble, 25)[-2:] == original
    assert ha.states.is_state(acclim, "off")
    await _call(ha, "switch", "turn_on", entity_id=acclim)
    mode = _entity(ha, entry, "switch", "auto_mode")
    await _call(ha, "switch", "turn_off", entity_id=mode)
    await _call(ha, "switch", "turn_on", entity_id=mode)
    assert ha.states.is_state(acclim, "off")
    assert ha.states.get(auto).attributes["saved_periods"][1]["brightness"] == 25
    await _call(ha, "switch", "turn_on", entity_id=acclim)
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    assert ha.states.is_state(acclim, "off")
    with pytest.raises(HomeAssistantError, match="full light schedule"):
        await _call(ha, "switch", "turn_on", entity_id=acclim)


async def test_acclimatization_failed_step(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A partial replacement keeps the baseline for explicit recovery without claiming success."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    acclim = _entity(ha, entry, "switch", "light_acclimatization")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "17:00", "brightness": 80}],
    )
    last = ha.states.get(sent).state
    ble.expect(165, 25, [8, 0, 17, 0, 0, 127, 40], fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to replace"):
        await _call(ha, "switch", "turn_on", entity_id=acclim)
    assert ha.states.get(acclim).attributes["error"]
    assert ha.states.is_state(sent, last)
    await _call(ha, "switch", "turn_off", entity_id=acclim)
    assert _schedule_payloads(ble)[-1] == "08 00 11 00 00 7f 50"
    assert ha.states.is_state(acclim, "off")


async def test_acclimatization_cancelled_write_can_retry(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A cancelled replacement is uncertain, pauses the plan, and can be retried."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    acclim = _entity(ha, entry, "switch", "light_acclimatization")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "17:00", "brightness": 80}],
    )
    last = ha.states.get(sent).state
    pause = proxy.pause_write(LIGHT, 25)
    write = asyncio.create_task(ha.services.async_call("switch", "turn_on", {"entity_id": acclim}, blocking=True))
    try:
        await pause.wait()
        write.cancel()
        with pytest.raises(asyncio.CancelledError):
            await write
    finally:
        pause.release.set()
    await ha.async_block_till_done()
    assert ha.states.is_state(acclim, "on")
    assert ha.states.get(acclim).attributes["error"] == "CancelledError"
    assert ha.states.get(sent).state == last

    await _call(ha, "switch", "turn_on", entity_id=acclim)
    assert ha.states.get(acclim).attributes["error"] is None
    assert ha.states.get(acclim).attributes["percent"] == 50
    assert _schedule_payloads(ble)[-1] == "08 00 11 00 00 7f 28"


async def _assert_acclim_midnight_catchup(
    ha: HomeAssistant, proxy: PeripheralProxy, address: str, baseline: int
) -> None:
    ble = ScriptedResponder()
    proxy.advertise(address, "DYNC2N-test", ble)
    entry = await _add_device(ha, address)
    acclim = _entity(ha, entry, "switch", "light_acclimatization")
    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "17:00", "brightness": baseline}],
    )
    ble.writes.clear()
    await _call(ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "light_acclim_weeks"), value=1)
    original_zone = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(ZoneInfo("Etc/GMT+12"))
    started = dt_util.now().date()
    pause = proxy.pause_write(address, 25)
    write = asyncio.create_task(ha.services.async_call("switch", "turn_on", {"entity_id": acclim}, blocking=True))
    try:
        try:
            await pause.wait()
            dt_util.set_default_time_zone(ZoneInfo("Pacific/Kiritimati"))
            elapsed = (dt_util.now().date() - started).days
        finally:
            pause.release.set()
        await write
        await ha.async_block_till_done()
        percent = 50 + 50 * elapsed // 7
        initial = (baseline * 50 + 50) // 100
        brightness = (baseline * percent + 50) // 100
        assert ha.states.get(acclim).attributes["percent"] == percent
        expected = [f"08 00 11 00 00 7f {initial:02x}"]
        if brightness != initial:
            expected.append(f"08 00 11 00 00 7f {brightness:02x}")
        assert _schedule_payloads(ble) == expected
    finally:
        dt_util.set_default_time_zone(original_zone)


@pytest.mark.parametrize(("address", "baseline"), [(LIGHT, 2), ("AA:BB:CC:00:00:22", 80)])
async def test_acclimatization_catches_up_when_write_crosses_midnight(
    ha: HomeAssistant, proxy: PeripheralProxy, address: str, baseline: int
) -> None:
    """A date change during a write applies the current step without waiting another day."""
    await _assert_acclim_midnight_catchup(ha, proxy, address, baseline)


async def test_acclimatization_catches_up_after_restart(tmp_path: Path) -> None:
    """Advance from the original brightness, skipping unchanged steps and ending at full strength."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        acclim = _entity(ha, entry, "switch", "light_acclimatization")
        weeks = _entity(ha, entry, "number", "light_acclim_weeks")
        await _call(ha, "number", "set_value", entity_id=weeks, value=2)
        await _call(
            ha,
            DOMAIN,
            "set_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "17:00", "brightness": 80}],
        )
        await _call(ha, "switch", "turn_on", entity_id=acclim)
        assert ha.states.get(acclim).attributes["percent"] == 50
    for days, expected, state in ((7, 60, "on"), (7, None, "on"), (14, 80, "off")):
        _age_lamp_plan(tmp_path, "acclimation", started=(dt_util.now().date() - timedelta(days=days)).isoformat())
        ble.writes.clear()
        async with _running_ha(tmp_path, peripheral) as ha:
            await ha.async_block_till_done(wait_background_tasks=True)
            assert ha.states.is_state(acclim, state)
            assert _payloads(ble, 25) == (
                [] if expected is None else [f"08 00 11 00 00 7f ff ff ff {expected:02x} ff ff ff ff"]
            )


async def test_fake_light_schedule_and_overrides_follow_local_clock(ha: HomeAssistant) -> None:
    """The simulator follows weekdays, ramps, manual levels and curve interpolation."""
    from custom_components.chihiros.fake import create_fake_device, fake_simulator
    from custom_components.chihiros.lib.chihiros_led_control.devices.led import LedSchedule
    from custom_components.chihiros.lib.chihiros_led_control.weekday_encoding import WeekdaySelect

    lamp = create_fake_device("FA:CE:C0:00:00:02")
    sim = fake_simulator(lamp)
    assert sim is not None
    monday = datetime(2026, 1, 5, 8)
    sunset = monday.replace(hour=20)
    await lamp.replace_settings([LedSchedule(monday, sunset, {"red": 80, "white": 60}, 60, [WeekdaySelect.monday])])
    for minute, red in ((0, 0), (30, 40), (60, 80), (690, 40), (720, 0), (1500, 0)):
        sim.async_advance_minute(monday + timedelta(minutes=minute))
        assert sim.simulated_levels["red"] == red
    sim.async_advance_minute(monday.replace(hour=10))
    assert sim.simulated_levels == {"red": 80, "green": 0, "blue": 0, "white": 60}
    assert [(p.hour, p.minute) for p in lamp.last_schedule_snapshot_notification.points] == [
        (8, 0),
        (9, 0),
        (19, 0),
        (20, 0),
    ]
    await lamp.set_brightness({"red": 25, "green": 0, "blue": 0, "white": 0})
    sim.async_advance_minute(monday)
    assert sim.simulated_levels["red"] == 25
    await lamp.set_auto_curve([(0, 480, 20), (0, 600, 80)])
    sim.async_advance_minute(monday.replace(hour=9))
    assert sim.simulated_levels["red"] == 50
    await lamp.reset_settings()
    assert not any(sim.simulated_levels.values())
    assert lamp.last_schedule_snapshot_notification.points == ()


async def test_redundant_auto_switch_preserves_acclimatization(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Auto switch preserves acclimatization and its managed baseline."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    auto_switch = _entity(ha, entry, "switch", "auto_mode")
    acclim_switch = _entity(ha, entry, "switch", "light_acclimatization")
    baseline = [{"start": "08:00", "end": "19:00", "brightness": 80}]
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=baseline)
    data = ha.data[DOMAIN][entry.entry_id]
    managed = list(data.light_schedule.managed_periods)
    await _call(ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "light_acclim_start"), value=25)
    await _call(ha, "switch", "turn_on", entity_id=acclim_switch)
    assert data.light_schedule.acclimation.active is True
    await _call(ha, "switch", "turn_on", entity_id=auto_switch)
    assert data.light_schedule.acclimation.active is True and data.light_schedule.managed_periods == managed


async def test_obsolete_led_draft_entities_removed_and_auto_mode_tracks_saved_state(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Upgrade removes LED draft/curve entities and ``auto_mode`` exposes saved program state."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    registry = er.async_get(ha)
    auto = _entity(ha, entry, "switch", "auto_mode")
    device_id = registry.async_get(auto).device_id
    obsolete = [
        ("time", "light_on_time"),
        ("time", "light_off_time"),
        ("number", "light_brightness"),
        ("number", "light_ramp_minutes"),
        ("button", "light_schedule_apply"),
        ("select", "light_curve_channel"),
        ("select", "light_curve_point"),
        ("number", "light_curve_minutes"),
        ("number", "light_curve_level"),
        ("button", "light_curve_add"),
        ("button", "light_curve_remove"),
        ("button", "light_curve_restore"),
        ("button", "light_curve_apply"),
    ]
    created = [
        registry.async_get_or_create(
            platform, DOMAIN, f"{entry.unique_id}_{suffix}", config_entry=entry, device_id=device_id
        ).entity_id
        for platform, suffix in obsolete
    ]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert all(registry.async_get(entity_id) is None for entity_id in created)

    periods = [{"start": "08:00", "end": "18:00", "ramp_up_minutes": 15, "weekdays": ["everyday"], "brightness": 80}]
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=periods)
    attrs = ha.states.get(auto).attributes
    assert attrs["saved_kind"] == "scene"
    assert attrs["saved_periods"] == periods
    assert attrs["saved_curve"] is None
    assert attrs["saved_point_count"] is None

    curve = {"0": [[480, 50], [960, 0]]}
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve=curve)
    attrs = ha.states.get(auto).attributes
    assert attrs["saved_kind"] == "curve"
    assert attrs["saved_curve"] == curve
    assert attrs["saved_point_count"] == 2

    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[])
    attrs = ha.states.get(auto).attributes
    assert attrs["saved_kind"] == "cleared"
    assert attrs["saved_periods"] == []


async def test_clear_schedule_after_curve_and_reload_resets_curve_controller(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Clearing via ``set_schedule(periods=[])`` resets the persisted custom-curve controller."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[])
    # 0x5A/5/5 resets custom curve; 0x5A/5/0x28 resets scenes.
    assert any(frame[0] == 0x5A and frame[5] == 5 and frame[6] == 5 for frame in ble.writes)
    assert not any(frame[0] == 0x5A and frame[5] == 5 and frame[6] == 0x28 for frame in ble.writes)


async def test_lite_lamp_rejects_weekdays_and_replays_curve_only_on_auto_switch(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Lite lamp rejects weekday selection before writes and replays accepted curves on auto switch."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "white")
    mode = _entity(ha, entry, "switch", "auto_mode")
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    ble.writes.clear()
    await _call(ha, "light", "turn_on", entity_id=light, brightness=128)
    assert ha.states.is_state(mode, "off")
    await _call(ha, "switch", "turn_on", entity_id=mode)
    assert ha.states.is_state(mode, "on")
    assert _payloads(ble, 6) == ["00 08 00 32"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert _payloads(ble, 6) == []
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="does not support weekday selection"):
        await _call(
            ha,
            DOMAIN,
            "set_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "17:00", "weekdays": ["sunday"]}],
        )
    assert ble.writes == before


async def test_fake_vivid_snapshot_scales_levels_by_channel_maximum() -> None:
    """FakeLedSimulator scales high-maxima channels (e.g. DYRGBV) to percentages in snapshots."""
    from custom_components.chihiros.fake import create_fake_device, fake_simulator
    from custom_components.chihiros.lib.chihiros_led_control.devices.led import LedSchedule

    lamp = create_fake_device("FA:CE:C0:00:00:0A")
    sim = fake_simulator(lamp)
    assert sim is not None
    start = datetime(2026, 1, 5, 8)
    end = start.replace(hour=18)
    await lamp.replace_settings([LedSchedule(start, end, {"red": 58, "green": 65, "blue": 100}, 0)])
    # 58/115 = 50%, 65/130 = 50%, 100/200 = 50% (not clamped raw 100).
    levels = [max(point.levels.values()) for point in lamp.last_schedule_snapshot_notification.points]
    assert levels and max(levels) == 50


async def test_nova_eight_channel_entities_and_temporary_light(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """8-channel NOVA (DYSEA) exposes per-channel lights, temporary light, schedules, and curves."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYSEA-test", ble)
    entry = await _add_device(ha, LIGHT)
    registry = er.async_get(ha)
    nova_channels = ("red", "green", "cool_white", "uv", "violet", "blue", "warm_white", "royal_blue")
    assert registry.async_get_entity_id("light", DOMAIN, f"{LIGHT}_rgb") is None
    assert registry.async_get_entity_id("light", DOMAIN, f"{LIGHT}_rgbw") is None

    for index, channel in enumerate(nova_channels):
        entity_id = _entity(ha, entry, "light", channel)
        ble.writes.clear()
        await _call(ha, "light", "turn_on", entity_id=entity_id, brightness=255)
        assert _payloads(ble, 7) == [f"{index:02x} 64"]

    temp = _entity(ha, entry, "switch", "light_temporary_light")
    assert ha.states.get(temp).attributes["can_start"] is True
    ble.writes.clear()
    await _call(ha, "switch", "turn_on", entity_id=temp)
    assert _payloads(ble, 7) == [f"{index:02x} 32" for index in range(8)]
    ble.writes.clear()
    await _call(ha, "switch", "turn_off", entity_id=temp)
    assert _payloads(ble, 7) == [f"{index:02x} 64" for index in range(8)]

    ble.writes.clear()
    nova_levels = {ch: (i + 1) * 10 for i, ch in enumerate(nova_channels)}
    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "16:00", "levels": nova_levels}],
    )
    assert _payloads(ble, 25) == ["08 00 10 00 00 7f 0a 14 1e 28 32 3c 46 50"]

    ble.writes.clear()
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"7": [[480, 80]]})
    assert _payloads(ble, 6) == ["07 08 00 50"]


async def test_estimated_power_sensor_updates_on_write(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Power-limited LEDs expose an estimated_power sensor updated by light writes."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPR120-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    power = _entity(ha, entry, "sensor", "estimated_power")
    assert ha.states.is_state(power, "unknown")
    assert "raw_levels" not in ha.states.get(light).attributes

    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[255, 0, 0, 0], brightness=255)
    # Native HA 0..255 maps to 0..100 on power-limited models -> raw 100 -> 45 W displayed.
    state = ha.states.get(power)
    assert state.state == "45"
    assert state.attributes["max_power"] == 127
    assert state.attributes["max_show_power"] == 138
    assert ha.states.get(light).attributes["raw_levels"] == {"red": 100, "green": 0, "blue": 0, "white": 0}
    assert "available_levels" in state.attributes

    await _call(ha, "light", "turn_off", entity_id=light)
    assert ha.states.get(power).state == "0"

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 100]]})
    assert ha.states.is_state(power, "45")
    assert ha.states.get(power).attributes["source"] == "curve"
    assert "available_levels" not in ha.states.get(power).attributes
    assert "raw_levels" not in ha.states.get(light).attributes
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[])
    assert ha.states.is_state(power, "unknown")


async def test_scheduled_power_and_acclimation(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Use the accepted step, not the baseline, and resolve the lamp's local weekday and fades."""
    proxy.advertise(LIGHT, "DYWPR120-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    power = _entity(ha, entry, "sensor", "estimated_power")
    data = ha.data[DOMAIN][entry.entry_id]
    periods = [
        {
            "start": "08:00",
            "end": "20:00",
            "weekdays": ["monday"],
            "ramp_up_minutes": 60,
            "levels": {"red": 120, "blue": 80},
        },
        {"start": "10:00", "end": "00:00", "weekdays": ["tuesday"], "brightness": 80},
    ]
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=periods)
    assert ha.states.get(power).attributes["source"] == "scene"
    write = data.light_schedule.last_sent
    monday = datetime(2026, 1, 5, 8)
    for offset, red, blue in ((30, 60, 40), (60, 120, 80), (690, 60, 40)):
        assert write.levels_at(monday + timedelta(minutes=offset), data.device.colors) == {0: red, 2: blue}
    assert write.levels_at(monday.replace(hour=20), data.device.colors) == {}
    assert write.levels_at(monday.replace(day=6, hour=12), data.device.colors) == {3: 80}
    assert write.levels_at(monday.replace(day=6, hour=23, minute=59), data.device.colors) == {}
    assert write.levels_at(monday.replace(day=7, hour=12), data.device.colors) == {}
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "light_acclimatization"))
    step = data.light_schedule.last_sent
    assert step.levels_at(monday.replace(hour=12), data.device.colors) == {0: 60, 2: 40}
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "light_temporary_light"))
    assert ha.states.get(power).attributes["source"] == "manual"
    await _call(ha, "switch", "turn_off", entity_id=_entity(ha, entry, "switch", "light_temporary_light"))
    assert ha.states.get(power).attributes["source"] == "scene"

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[1380, 120], [1500, 0]]})
    curve = data.light_schedule.last_sent
    assert curve.levels_at(monday.replace(hour=0), data.device.colors) == {0: 60}
    assert curve.levels_at(monday.replace(hour=1), data.device.colors) == {0: 0}
    assert curve.levels_at(monday.replace(hour=12), data.device.colors) == {0: 60}


async def test_card_raw_blend_and_rejection(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Card writes preserve overdrive and reject invalid blends before changing the lamp."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPR120-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    device_id = er.async_get(ha).async_get(light).device_id
    await _call(ha, DOMAIN, "set_led_levels", device_id=device_id, levels=[20, 0, 0, 0])
    dim = ha.states.get(light)
    assert dim.attributes["raw_levels"] == {"red": 20, "green": 0, "blue": 0, "white": 0}
    assert dim.attributes["brightness"] == 51
    assert dim.attributes["rgbw_color"] == (255, 0, 0, 0)
    await _call(ha, DOMAIN, "set_led_levels", device_id=device_id, levels=[68, 120, 100, 100])
    expected = {"red": 68, "green": 120, "blue": 100, "white": 100}
    overdrive = ha.states.get(light)
    assert overdrive.attributes["raw_levels"] == expected
    assert overdrive.attributes["brightness"] == 255
    assert overdrive.attributes["rgbw_color"] == (144, 255, 212, 212)
    assert ha.states.is_state(_entity(ha, entry, "sensor", "estimated_power"), "138")
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="exceed power limit"):
        await _call(ha, DOMAIN, "set_led_levels", device_id=device_id, levels=[140] * 4)
    assert not ble.writes
    await _call(ha, "light", "turn_off", entity_id=light)
    await _call(ha, "light", "turn_on", entity_id=light)
    assert ha.states.get(light).attributes["raw_levels"] == expected


async def test_raw_manual_blend_survives_reload_and_restart(tmp_path: Path) -> None:
    """Restoration uses the confirmed raw blend, never a reconstructed HA color."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    expected = {"red": 140, "green": 0, "blue": 0, "white": 0}
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        light = _entity(ha, entry, "light", "rgbw")
        power = _entity(ha, entry, "sensor", "estimated_power")
        await _call(ha, DOMAIN, "set_led_levels", entity_id=light, levels=[140, 0, 0, 0])
        expected_watts = ha.states.get(power).state
        assert expected_watts != "unknown"
        ble.writes.clear()
        assert await ha.config_entries.async_reload(entry.entry_id)
        await ha.async_block_till_done(wait_background_tasks=True)
        assert not _payloads(ble, 7)
        assert ha.states.get(light).attributes["raw_levels"] == expected
        reloaded_power = ha.states.get(power)
        assert reloaded_power.state == expected_watts
        assert "available_levels" in reloaded_power.attributes
        await _call(ha, "light", "turn_on", entity_id=light)
        assert ha.states.get(light).attributes["raw_levels"] == expected
        assert "00 8c" in _payloads(ble, 7)
        await _call(ha, "light", "turn_off", entity_id=light)

    ble.writes.clear()
    async with _running_ha(tmp_path, peripheral) as ha:
        await ha.async_block_till_done(wait_background_tasks=True)
        assert not _payloads(ble, 7)
        assert ha.states.get(power).state == "0"
        await _call(ha, "light", "turn_on", entity_id=light)
        assert ha.states.get(light).attributes["raw_levels"] == expected
        assert "00 8c" in _payloads(ble, 7)


async def test_native_color_precision_survives_toggle(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Native colors are not quantized by a raw-level round trip."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[173, 64, 13, 0], brightness=123)
    await _call(ha, "light", "turn_off", entity_id=light)
    await _call(ha, "light", "turn_on", entity_id=light)
    state = ha.states.get(light)
    assert state.attributes["rgbw_color"] == (173, 64, 13, 0)
    assert state.attributes["brightness"] == 123


async def test_temporary_rejects_unsafe_displaced_blend(tmp_path: Path) -> None:
    """An unsafe saved manual blend cannot become a temporary restore target."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        light = _entity(ha, entry, "light", "rgbw")
        temporary = _entity(ha, entry, "switch", "light_temporary_light")
        await _call(ha, DOMAIN, "set_led_levels", entity_id=light, levels=[140, 0, 0, 0])
    path = tmp_path / ".storage" / f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"
    snapshot = json.loads(path.read_text())
    snapshot["data"]["manual_levels"] = dict.fromkeys(("red", "green", "blue", "white"), 140)
    path.write_text(json.dumps(snapshot))
    ble.writes.clear()
    async with _running_ha(tmp_path, peripheral) as ha:
        await ha.async_block_till_done(wait_background_tasks=True)
        ble.writes.clear()
        with pytest.raises(HomeAssistantError, match="Cannot apply temporary light"):
            await _call(ha, "switch", "turn_on", entity_id=temporary)
        assert not _payloads(ble, 7)
        assert ha.states.is_state(temporary, "off")


async def test_unsafe_persisted_temporary_target_is_reported(tmp_path: Path) -> None:
    """Invalid stored restore targets do not send writes or silently disappear."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        light = _entity(ha, entry, "light", "rgbw")
        temporary = _entity(ha, entry, "switch", "light_temporary_light")
        await _call(ha, DOMAIN, "set_led_levels", entity_id=light, levels=[140, 0, 0, 0])
        await _call(ha, "switch", "turn_on", entity_id=temporary)
    path = tmp_path / ".storage" / f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"
    snapshot = json.loads(path.read_text())
    snapshot["data"]["temporary"]["target"]["levels"] = dict.fromkeys(("red", "green", "blue", "white"), 140)
    path.write_text(json.dumps(snapshot))
    ble.writes.clear()
    async with _running_ha(tmp_path, peripheral) as ha:
        await ha.async_block_till_done(wait_background_tasks=True)
        ble.writes.clear()
        with pytest.raises(HomeAssistantError, match="Invalid temporary light restore target"):
            await _call(ha, "switch", "turn_off", entity_id=temporary)
        assert not _payloads(ble, 7)
        assert ha.states.is_state(temporary, "on")
        assert ha.states.get(temporary).attributes["error"]


async def test_native_full_white_stays_within_power_limit(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The vendor accepts the calibrated full-white blend without scaling."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    power = _entity(ha, entry, "sensor", "estimated_power")

    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[255, 255, 255, 255], brightness=255)
    assert ha.states.get(light).attributes["raw_levels"] == {"red": 100, "green": 100, "blue": 100, "white": 100}
    assert int(ha.states.get(power).state) == 74


async def test_vivid3_fan_presence_updates_power_and_preserves_restore(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Presence, not fan speed, changes display scaling without changing restore targets."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYVVD3-test", ble)
    entry = await _add_device(ha, LIGHT)
    data = ha.data[DOMAIN][entry.entry_id]
    light = _entity(ha, entry, "light", "rgbw")
    power = _entity(ha, entry, "sensor", "estimated_power")
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    brightness = _entity(ha, entry, "number", "light_temporary_brightness")

    attrs = ha.states.get(power).attributes
    assert ha.states.is_state(power, "unknown")
    assert (attrs["max_power"], attrs["display_basis"], attrs["max_show_power"], attrs["fan_present"]) == (
        152,
        92,
        110,
        None,
    )
    await _call(ha, DOMAIN, "set_led_levels", entity_id=light, levels=[130, 100, 100, 0])
    original = ha.states.get(light).attributes["raw_levels"]
    await _call(ha, "number", "set_value", entity_id=brightness, value=10)
    await _call(ha, "switch", "turn_on", entity_id=temporary)

    frame = bytearray.fromhex("5b 1b 10 00 01 0b 00 00 19 00 01 00 00 00 00 00 00 22")
    ble.expect(90, 4, [1], respond=lambda _: [bytes(frame)])
    await data.device.query_status()
    await ha.async_block_till_done()
    attrs = ha.states.get(power).attributes
    assert (attrs["display_basis"], attrs["max_show_power"], attrs["fan_present"]) == (152, 180, True)
    present_watts = ha.states.get(power).state
    frame[7] = 100
    frame[10] = 0
    await data.device.query_status()
    await ha.async_block_till_done()
    attrs = ha.states.get(power).attributes
    assert (attrs["display_basis"], attrs["max_show_power"], attrs["fan_present"]) == (92, 110, False)
    assert ha.states.get(power).state != present_watts
    await _call(ha, "switch", "turn_off", entity_id=temporary)
    assert ha.states.get(light).attributes["raw_levels"] == original


async def test_card_presets_and_cct_use_native_ha_scale() -> None:
    """Power-limited maxima must not distort VIVID III presets or hide RGB CCT anchors."""
    from custom_components.chihiros.led_card_profiles import lamp_card_options
    from custom_components.chihiros.lib.chihiros_led_control.registry import detect_model

    vivid = detect_model("DYVVD3-test")
    vivid_opts = lamp_card_options("DYVVD3-test", vivid, vivid.color_channels)
    assert vivid_opts["color_presets"]["flesh"] == {"red": 74, "green": 100, "blue": 92, "white": 90}

    for code in ("DYSL60", "DYNCRGP", "DYNXSP"):
        model = detect_model(f"{code}-test")
        assert "cct_anchors" in lamp_card_options(f"{code}-test", model, model.color_channels), code

    vivid2 = detect_model("DYRGBV-test")
    assert "cct_anchors" not in lamp_card_options("DYRGBV-test", vivid2, vivid2.color_channels)


async def test_turn_on_after_temporary_light_off_syncs_native_color(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Bare turn_on restores temporary raw levels and keeps native HA color/brightness aligned."""
    proxy.advertise(LIGHT, "DYWPRO60-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    temporary = _entity(ha, entry, "switch", "light_temporary_light")
    brightness = _entity(ha, entry, "number", "light_temporary_brightness")

    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[255, 0, 0, 0], brightness=255)
    await _call(ha, "number", "set_value", entity_id=brightness, value=40)
    await _call(ha, "switch", "turn_on", entity_id=temporary)
    await _call(ha, "light", "turn_off", entity_id=light)
    await _call(ha, "light", "turn_on", entity_id=light)

    state = ha.states.get(light)
    assert state.attributes["raw_levels"] == {"red": 40, "green": 40, "blue": 40, "white": 40}
    assert state.attributes["rgbw_color"] == (255, 255, 255, 255)
    assert state.attributes["brightness"] == 102


async def test_device_entities_exposes_power_profile_limits_and_minimum_watts(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Card layout carries static budget limits and gates minimum_watts on linear curves."""
    from custom_components.chihiros import frontend

    registry = er.async_get(ha)
    proxy.advertise(LIGHT, "DYWPRO60-test", ScriptedResponder())
    pro_entry = await _add_device(ha, LIGHT)
    pro_device_id = registry.async_get(_entity(ha, pro_entry, "light", "rgbw")).device_id
    pro_profile = frontend.device_entities(ha, pro_device_id)["power_profile"]
    assert pro_profile["max_power"] == 68
    assert pro_profile["max_show_power"] == 72
    assert "minimum_watts" in pro_profile

    vivid_addr = "AA:BB:CC:00:00:99"
    proxy.advertise(vivid_addr, "DYVVD3-test", ScriptedResponder())
    vivid_entry = await _add_device(ha, vivid_addr)
    vivid_device_id = registry.async_get(_entity(ha, vivid_entry, "light", "rgbw")).device_id
    vivid_profile = frontend.device_entities(ha, vivid_device_id)["power_profile"]
    assert vivid_profile["max_power"] == 152
    assert vivid_profile["max_show_power"] == 110
    assert "minimum_watts" not in vivid_profile


async def test_vivid3_estimated_power_survives_reconnect_query(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reconnecting for status must not drop Manual-mode estimated power to unknown."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYVVD3-test", ble)
    entry = await _add_device(ha, LIGHT)
    data = ha.data[DOMAIN][entry.entry_id]
    light = _entity(ha, entry, "light", "rgbw")
    power = _entity(ha, entry, "sensor", "estimated_power")

    await _call(ha, DOMAIN, "set_led_levels", entity_id=light, levels=[130, 100, 100, 0])
    assert ha.states.get(power).state == "102"
    await data.device.disconnect()

    frame = bytearray.fromhex("5b 1b 10 00 01 0b 00 00 19 00 01 00 00 00 00 00 00 22")
    ble.expect(90, 4, [1], respond=lambda _: [bytes(frame)])
    await data.device.query_status()
    await ha.async_block_till_done()
    assert ha.states.get(power).state == "166"
    assert ha.states.get(power).attributes["fan_present"] is True

    await data.device.disconnect()
    frame[10] = 0
    await data.device.query_status()
    await ha.async_block_till_done()
    assert ha.states.get(power).state == "102"
    assert ha.states.get(power).attributes["fan_present"] is False


async def test_set_led_levels_target_and_control_permissions(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Raw writes require one explicit target and that light's control permission."""
    import voluptuous as vol
    from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized, UnknownUser

    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPR120-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    device_id = er.async_get(ha).async_get(light).device_id
    await ha.auth.async_create_user("owner")
    reader = await ha.auth.async_create_user("observer", group_ids=[GROUP_ID_READ_ONLY])
    controller = await ha.auth.async_create_user("aquarist", group_ids=[GROUP_ID_USER])
    levels = [20, 0, 0, 0]
    before = list(ble.writes)

    for target in ({}, {"entity_id": light, "device_id": device_id}):
        with pytest.raises(vol.Invalid):
            await _call(ha, DOMAIN, "set_led_levels", **target, levels=levels)
        assert ble.writes == before

    for target in ({"entity_id": light}, {"device_id": device_id}):
        for context, error in (
            (Context(user_id=reader.id), Unauthorized),
            (Context(user_id="missing-user"), UnknownUser),
        ):
            with pytest.raises(error):
                await ha.services.async_call(
                    DOMAIN, "set_led_levels", {**target, "levels": levels}, blocking=True, context=context
                )
            assert ble.writes == before

    for target in (
        {"entity_id": light},
        {"device_id": device_id},
        {"entry_id": entry.entry_id},
        {"address": LIGHT},
    ):
        await ha.services.async_call(
            DOMAIN,
            "set_led_levels",
            {**target, "levels": levels},
            blocking=True,
            context=Context(user_id=controller.id),
        )
    assert _payloads(ble, 7)


@pytest.mark.parametrize(("model", "level"), [("DYWPR120", 140), ("DYNA2", 80)])
async def test_schedule_control_permissions(ha: HomeAssistant, proxy: PeripheralProxy, model: str, level: int) -> None:
    """Reject unauthorized replacements and clears before sending any BLE traffic."""
    from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized, UnknownUser

    ble = ScriptedResponder()
    proxy.advertise(LIGHT, f"{model}-test", ble)
    entry = await _add_device(ha, LIGHT)
    await ha.auth.async_create_user("owner")
    reader = await ha.auth.async_create_user("observer", group_ids=[GROUP_ID_READ_ONLY])
    controller = await ha.auth.async_create_user("aquarist", group_ids=[GROUP_ID_USER])
    period = {"start": "08:00", "end": "17:00", "brightness": level}
    for service, payload in (
        ("set_schedule", {"entry_id": entry.entry_id, "periods": [period]}),
        ("set_schedule", {"address": LIGHT, "periods": []}),
        ("set_auto_curve", {"curve": {"0": [[480, level]]}}),
        ("reset_auto_curve", {"entry_id": entry.entry_id}),
    ):
        before = list(ble.writes)
        for user_id, error in ((reader.id, Unauthorized), ("missing-user", UnknownUser)):
            with pytest.raises(error):
                await ha.services.async_call(DOMAIN, service, payload, blocking=True, context=Context(user_id=user_id))
            assert ble.writes == before
        await ha.services.async_call(DOMAIN, service, payload, blocking=True, context=Context(user_id=controller.id))
        assert ble.writes != before


async def test_set_led_levels_rejects_invalid_targets_and_booleans(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """set_led_levels rejects non-lights, disabled lights, and boolean levels instead of no-oping."""
    import voluptuous as vol
    from ha_harness import PUMP

    pump_ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYDOSE-test", pump_ble)
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    registry = er.async_get(ha)
    pump_entity = _entity(ha, pump_entry, "switch", "dosing_pump_1_schedule")
    pump_device_id = registry.async_get(pump_entity).device_id

    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPR120-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    device_id = registry.async_get(light).device_id

    with pytest.raises(HomeAssistantError, match="not a light"):
        await _call(ha, DOMAIN, "set_led_levels", device_id=pump_device_id, levels=[10, 0, 0, 0])
    with pytest.raises(vol.MultipleInvalid):
        await _call(ha, DOMAIN, "set_led_levels", device_id=device_id, levels=[True, 0, 0, 0])

    registry.async_update_entity(light, disabled_by=er.RegistryEntryDisabler.USER)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    with pytest.raises(HomeAssistantError, match="disabled"):
        await _call(ha, DOMAIN, "set_led_levels", device_id=device_id, levels=[10, 0, 0, 0])
    assert not _payloads(ble, 7)


async def test_auto_to_manual_emits_coherent_light_state(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Switching from auto to manual publishes MODE_MANUAL and raw_levels in the same state event."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPR120-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    power = _entity(ha, entry, "sensor", "estimated_power")

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 100]]})
    events = []
    unsub = ha.bus.async_listen("state_changed", events.append)
    try:
        await _call(ha, DOMAIN, "set_led_levels", entity_id=light, levels=[68, 120, 100, 100])
        await ha.async_block_till_done()
    finally:
        unsub()

    light_on_events = [
        event.data["new_state"]
        for event in events
        if event.data.get("entity_id") == light and event.data["new_state"].state == "on"
    ]
    assert light_on_events
    assert light_on_events[0].attributes["raw_levels"] == {"red": 68, "green": 120, "blue": 100, "white": 100}
    assert ha.states.get(power).state == "138"


async def test_legacy_firmware_light_overrides_stale_scene_controller(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Known firmware below 20 forces CUSTOM_CURVE even if auto_controller was previously SCENE."""
    from custom_components.chihiros.lib.chihiros_led_control.models import LedControllerMode

    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    data = ha.data[DOMAIN][entry.entry_id]
    auto = _entity(ha, entry, "switch", "auto_mode")
    data.light_schedule.auto_controller = LedControllerMode.SCENE
    ble.expect(90, 4, [1], respond=lambda _f: [bytes([0x5B, 19, 0, 0, 0, 0x0A, 0, 0])])
    await data.device.query_status()
    ble.writes.clear()

    await _call(ha, "switch", "turn_on", entity_id=auto)
    assert data.light_schedule.auto_controller is LedControllerMode.CUSTOM_CURVE
    assert _payloads(ble, 5) == ["03 ff ff"]

    data.light_schedule.auto_controller = LedControllerMode.SCENE
    ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[])
    assert _payloads(ble, 5) == ["05 ff ff"]
