"""Home Assistant journeys through config flows, services, and published state."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import socket
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from threading import Event as ThreadEvent
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol  # noqa: E402
from bleak.exc import BleakError  # noqa: E402
from dosing_frames import dydose_daily_frame  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.bootstrap import async_load_base_functionality  # noqa: E402
from homeassistant.components.bluetooth import async_ble_device_from_address, async_register_scanner  # noqa: E402
from homeassistant.components.number import NumberExtraStoredData  # noqa: E402
from homeassistant.components.repairs import repairs_flow_manager  # noqa: E402
from homeassistant.config_entries import SOURCE_USER, ConfigEntries, ConfigEntry, ConfigEntryState  # noqa: E402
from homeassistant.const import CONF_ADDRESS  # noqa: E402
from homeassistant.core import HomeAssistant, State, callback  # noqa: E402
from homeassistant.core_config import async_process_ha_core_config  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers import issue_registry as ir  # noqa: E402
from homeassistant.helpers.aiohttp_client import async_get_clientsession  # noqa: E402
from homeassistant.helpers.entity import EntityCategory  # noqa: E402
from homeassistant.helpers.event import async_track_state_change_event  # noqa: E402
from homeassistant.helpers.restore_state import StoredState  # noqa: E402
from homeassistant.helpers.restore_state import async_get as async_get_restore_state  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.helpers.translation import async_get_translations  # noqa: E402
from homeassistant.loader import async_setup as setup_loader  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

LIGHT = "AA:BB:CC:00:00:02"
PUMP = "AA:BB:CC:00:00:04"
FAN = "AA:BB:CC:00:00:05"
STIRRER = "AA:BB:CC:00:00:0F"
HEATER = "AA:BB:CC:00:00:10"
CO2 = "AA:BB:CC:00:00:11"

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]
DOMAIN = "chihiros"


@asynccontextmanager
async def _running_ha(
    config_dir: Path, peripheral: tuple[str, str, ScriptedResponder] | None = None
) -> AsyncIterator[HomeAssistant]:
    """Run real HA with its loader, services, config entries and disk storage."""
    components = config_dir / "custom_components"
    if not components.exists():
        repo = Path(__file__).resolve().parents[1]
        components.symlink_to(repo / "custom_components", target_is_directory=True)
    hass = HomeAssistant(str(config_dir))
    hass.config.skip_pip = True
    setup_loader(hass)
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        config = {"http": {"server_host": "127.0.0.1", "server_port": port}}
        hass.config_entries = ConfigEntries(hass, config)
        await async_load_base_functionality(hass)
        await async_process_ha_core_config(hass, {})
        if peripheral is not None:
            assert await async_setup_component(hass, "bluetooth", config)
            adapter = PeripheralProxy()
            async_register_scanner(hass, adapter)
            adapter.advertise(*peripheral)
        assert await async_setup_component(hass, DOMAIN, config)
        await hass.async_start()
        await hass.async_block_till_done()
        yield hass
    finally:
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_stop(force=True)


@pytest.fixture
async def ha(tmp_path: Path) -> AsyncIterator[HomeAssistant]:
    """Run a fresh Home Assistant instance for an integration journey."""
    async with _running_ha(tmp_path) as hass:
        yield hass


async def _add_device(hass: HomeAssistant, address: str, **options: int) -> ConfigEntry:
    """Pick a peripheral and complete the user flow, including any channel form."""
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] == FlowResultType.FORM
    result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: address})
    if options:
        assert result["type"] == FlowResultType.FORM
        result = await flow.async_configure(result["flow_id"], options)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    return entry


@pytest.fixture
async def proxy(ha: HomeAssistant) -> AsyncIterator[PeripheralProxy]:
    """Use the same Bluetooth proxy registration API as remote adapters."""
    adapter = PeripheralProxy()
    cancel = async_register_scanner(ha, adapter)
    try:
        yield adapter
    finally:
        cancel()


def _entity(hass: HomeAssistant, entry: ConfigEntry, domain: str, suffix: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{entry.unique_id}_{suffix}")
    assert entity_id is not None, (domain, suffix)
    return entity_id


async def _call(hass: HomeAssistant, domain: str, service: str, **data: object) -> None:
    await hass.services.async_call(domain, service, data, blocking=True)
    await hass.async_block_till_done()


def _payloads(ble: ScriptedResponder, mode: int) -> list[str]:
    return [frame[6:-1].hex(" ") for frame in ble.writes if frame[5] == mode]


def _pump(proxy: PeripheralProxy, daily: list[bytes] | None = None) -> ScriptedResponder:
    ble = ScriptedResponder()
    ble.expect(165, 4, [4], respond=[bytes.fromhex("5b 10 10 00 01 1e 00 14 00 b8")])
    replies = [dydose_daily_frame(first=100, second=27)] if daily is None else daily
    ble.expect(165, 4, [5], respond=lambda _frame: replies)
    proxy.advertise(PUMP, "DYDOSE-test", ble)
    return ble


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
    assert _payloads(ble, 7) == ["00 64", "01 00", "02 00", "03 33"]
    assert (ha.states.get(light).state, ha.states.get(auto).state) == ("on", "off")
    assert "assumed_state" not in ha.states.get(light).attributes
    await _call(ha, "light", "turn_off", entity_id=light)
    assert ha.states.is_state(light, "off")

    assert await ha.config_entries.async_unload(entry.entry_id)
    assert not ha.services.has_service(DOMAIN, "set_auto_curve")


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

    await _call(ha, DOMAIN, "add_schedule", **selector, **period)
    assert ha.states.get(sent).attributes["operation"] == "add_schedule"
    assert ha.states.get(sent).attributes["period"]["brightness"] == 90
    await _call(ha, DOMAIN, "remove_schedule", **selector, start="08:30", end="00:00")
    assert ha.states.get(sent).attributes["operation"] == "remove_schedule"
    assert ha.states.get(sent).attributes["period"] == {
        "start": "08:30",
        "end": "00:00",
        "ramp_up_minutes": 0,
        "weekdays": ["everyday"],
    }
    await _call(ha, DOMAIN, "reset_schedule", **selector)
    assert _payloads(ble, 5)[-1] == "28 ff ff"
    assert ha.states.get(sent).attributes["operation"] == "reset_schedule"
    assert "period" not in ha.states.get(sent).attributes


async def test_native_curve_controls_persist_draft_and_replace_only_on_apply(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """The native controls edit an offline draft shared across channels and reloads."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    channel = _entity(ha, entry, "select", "light_curve_channel")
    point = _entity(ha, entry, "select", "light_curve_point")
    minute = _entity(ha, entry, "number", "light_curve_minutes")
    level = _entity(ha, entry, "number", "light_curve_level")
    add = _entity(ha, entry, "button", "light_curve_add")
    remove = _entity(ha, entry, "button", "light_curve_remove")
    restore = _entity(ha, entry, "button", "light_curve_restore")
    apply = _entity(ha, entry, "button", "light_curve_apply")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    mode = _entity(ha, entry, "switch", "auto_mode")
    ble.writes.clear()

    with pytest.raises(HomeAssistantError, match="at least one"):
        await _call(ha, "button", "press", entity_id=apply)
    await _call(ha, "button", "press", entity_id=add)
    await _call(ha, "number", "set_value", entity_id=minute, value=510)
    await _call(ha, "number", "set_value", entity_id=level, value=75)
    await _call(ha, "button", "press", entity_id=add)
    await _call(ha, "button", "press", entity_id=remove)
    await _call(ha, "select", "select_option", entity_id=channel, option="blue")
    await _call(ha, "button", "press", entity_id=add)
    await _call(ha, "number", "set_value", entity_id=minute, value=1500)
    await _call(ha, "number", "set_value", entity_id=level, value=100)
    assert not ble.writes
    assert ha.states.is_state(mode, "unknown")

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, "select", "select_option", entity_id=channel, option="blue")
    assert ha.states.get(point).attributes["options"] == ["1 · 25:00 · 100%"]
    assert ha.states.get(apply).attributes["curve_dirty"]
    ble.writes.clear()
    await _call(ha, "button", "press", entity_id=apply)
    assert _payloads(ble, 6) == ["00 11 57", "02 32 c8"]
    assert ha.states.get(sent).attributes["curve"] == {"0": [[510, 75]], "2": [[1500, 100]]}
    assert ha.states.is_state(mode, "on")
    assert not ha.states.get(apply).attributes["curve_dirty"]

    ble.writes.clear()
    await _call(ha, "button", "press", entity_id=remove)
    assert ha.states.get(apply).attributes["draft_point_count"] == 1
    await _call(ha, "button", "press", entity_id=restore)
    assert ha.states.get(point).attributes["options"] == ["1 · 25:00 · 100%"]
    assert not ha.states.get(apply).attributes["curve_dirty"]
    assert not ble.writes

    with pytest.raises(HomeAssistantError, match="level must be between 0 and 100"):
        await _call(ha, DOMAIN, "update_light_curve_draft", entry_id=entry.entry_id, curve={"0": [[540, 101]]})
    assert ha.states.get(point).attributes["options"] == ["1 · 25:00 · 100%"]
    await _call(ha, DOMAIN, "update_light_curve_draft", entry_id=entry.entry_id, curve={})
    assert ha.states.get(apply).attributes["draft_point_count"] == 0
    assert ha.states.get(sent).attributes["curve"] == {"0": [[510, 75]], "2": [[1500, 100]]}
    assert not ble.writes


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


async def test_dosing_distinguishes_reported_volume_from_persisted_local_total(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A local dose updates only its channel and survives unloading the entry."""
    ble = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    local = _entity(ha, entry, "sensor", "dosing_pump_2_dosed_today")
    reported = _entity(ha, entry, "sensor", "dosing_pump_2_dosing_daily_ul")
    selector = {"entry_id": entry.entry_id}
    assert not ha.services.has_service(DOMAIN, "set_schedule")
    with pytest.raises(HomeAssistantError, match="has 2 pumps"):
        await _call(ha, DOMAIN, "dose_ml", **selector, pump=3, ml=2.5)
    assert _payloads(ble, 27) == []
    await _call(ha, DOMAIN, "dose_ml", **selector, pump=2, ml=2.5)
    assert _payloads(ble, 27) == ["01 00 02 00 19"]
    assert (ha.states.get(local).state, ha.states.get(reported).state) == ("2.5", "2.7")

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert (ha.states.get(local).state, ha.states.get(reported).state) == ("2.5", "2.7")
    assert _payloads(ble, 27) == ["01 00 02 00 19"]


async def test_dydose_schedule_modes_come_from_device_info(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Only complete info frames supply modes, with unknown values isolated per channel."""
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


async def test_fan_remembers_speed_across_reload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Auto, off and reload do not erase the last explicitly selected fan speed."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    fan = _entity(ha, entry, "fan", "fan")
    await _call(ha, "fan", "set_percentage", entity_id=fan, percentage=53)
    await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
    assert ha.states.get(fan).attributes["preset_mode"] == "Auto"
    await _call(ha, "fan", "turn_off", entity_id=fan)
    assert ha.states.is_state(fan, "off")
    assert await ha.config_entries.async_reload(entry.entry_id)
    await _call(ha, "fan", "turn_on", entity_id=fan)
    assert (ha.states.get(fan).state, ha.states.get(fan).attributes["percentage"]) == ("on", 53)
    assert "assumed_state" not in ha.states.get(fan).attributes
    assert _payloads(ble, 15) == ["35", "00", "35"]


async def test_fan_thresholds_restore_after_reload_with_hysteresis(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A pair is restored through HA state without losing the configured separation."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    start = _entity(ha, entry, "number", "fan_start_temp")
    stop = _entity(ha, entry, "number", "fan_stop_temp")
    await _call(ha, "number", "set_value", entity_id=start, value=40)
    await _call(ha, "number", "set_value", entity_id=stop, value=36)
    assert _payloads(ble, 45) == ["28 21", "28 24"]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert _payloads(ble, 45)[-1] == "28 24"
    assert (float(ha.states.get(start).state), float(ha.states.get(stop).state)) == (40, 36)


async def test_vivid_switches_restore_only_known_states(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The VIVID III settings have no readback or reliable startup defaults."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    protection = _entity(ha, entry, "switch", "temp_protect")
    indicator = _entity(ha, entry, "switch", "bluetooth_led")
    assert ha.states.is_state(protection, "off")
    assert ha.states.is_state(indicator, "off")
    assert not _payloads(ble, 5)

    await _call(ha, "switch", "toggle", entity_id=protection)
    assert ha.states.is_state(protection, "on")
    assert _payloads(ble, 5) == ["30 ff ff"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(protection, "on")
    assert "assumed_state" not in ha.states.get(protection).attributes
    assert ha.states.is_state(indicator, "off")
    assert _payloads(ble, 5) == []  # Fan threshold restoration uses a separate command.


async def test_heater_restores_assumed_settings_and_commanded_mode(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Restore the last commanded mode and write-only settings without BLE writes."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    mode = _entity(ha, entry, "select", "heater_mode")
    unit = _entity(ha, entry, "select", "heater_temperature_unit")
    automatic_power = _entity(ha, entry, "switch", "heater_auto_heating")
    backlight = _entity(ha, entry, "switch", "heater_backlight")
    entities = (mode, unit, automatic_power, backlight)
    assert [ha.states.get(entity).state for entity in entities] == ["unknown", "unknown", "off", "off"]

    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    await _call(ha, "select", "select_option", entity_id=unit, option="°F")
    await _call(ha, "switch", "turn_on", entity_id=backlight)
    assert _payloads(ble, 5) == ["12 ff ff", "2d ff ff"]
    assert _payloads(ble, 56) == ["c8 c8 c8 c8 7f"]
    assert [ha.states.get(entity).state for entity in entities] == ["auto", "°F", "off", "on"]
    assert ha.states.get(mode).attributes["assumed_state"] is True

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert [ha.states.get(entity).state for entity in entities] == ["auto", "°F", "off", "on"]
    assert ha.states.get(unit).attributes["assumed_state"] is True
    switches = (automatic_power, backlight)
    assert all("assumed_state" not in ha.states.get(entity).attributes for entity in switches)
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]

    power = _entity(ha, entry, "number", "heater_power")
    ble.expect(90, 43, fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to set"):
        await _call(ha, "number", "set_value", entity_id=power, value=400)
    assert _payloads(ble, 5) == ["0b ff ff"] * 3
    assert ha.states.is_state(mode, "unknown")


async def test_heater_is_asked_for_its_readings_every_quarter_hour(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A heater reports temperature and power only when asked, so it is asked every 15 minutes."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    await ha.async_block_till_done(wait_background_tasks=True)
    coordinator = ha.data[DOMAIN][entry.entry_id].coordinator
    assert coordinator._remove_status_refresh is not None  # noqa: SLF001 - the 15-minute timer is running
    ble.writes.clear()
    await coordinator._async_refresh_status(datetime.now())  # noqa: SLF001, DTZ005 - one timer tick
    assert _payloads(ble, 4) == ["01"]


async def test_heater_schedule_writes_scenes_like_the_app(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Drafts survive reload; only Save replaces scenes, even when the draft is empty."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    legacy = Store(ha, 1, f"chihiros_heater_schedule_{HEATER.lower().replace(':', '_')}")
    await legacy.async_save({"scenes": [{"start": "08:00", "end": "20:30", "temperature": 26.5}]})
    entry = await _add_device(ha, HEATER)
    mode = _entity(ha, entry, "select", "heater_mode")
    save = _entity(ha, entry, "button", "heater_schedule_save")
    start = _entity(ha, entry, "time", "heater_scene_1_start")
    end = _entity(ha, entry, "time", "heater_scene_1_end")
    temperature = _entity(ha, entry, "number", "heater_scene_1_temperature")
    start2 = _entity(ha, entry, "time", "heater_scene_2_start")
    end2 = _entity(ha, entry, "time", "heater_scene_2_end")
    assert er.async_get(ha).async_get(temperature).entity_category is EntityCategory.CONFIG
    assert ha.states.get(end2).attributes["friendly_name"].endswith("Schedule 2: off")
    assert ha.states.get(save).attributes["saved_heater_schedule"] is None
    assert ha.states.get(save).attributes["schedule_dirty"] is True

    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    assert _payloads(ble, 5) == ["12 ff ff"]
    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=start, time="08:00:00")
    await _call(ha, "time", "set_value", entity_id=end, time="20:30:00")
    await _call(ha, "number", "set_value", entity_id=temperature, value=26.5)
    assert not ble.writes

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(start).state == "08:00:00"
    assert ha.states.get(end).state == "20:30:00"
    assert float(ha.states.get(temperature).state) == 26.5
    ble.writes.clear()
    await _call(ha, "button", "press", entity_id=save)
    frames = [(frame[0], frame[5], frame[6:-1].hex(" ")) for frame in ble.writes]
    assert frames[-4][0:3] == (90, 5, "28 ff ff")
    assert frames[-3] == (90, 5, "12 ff ff")
    assert frames[-2][:2] == (90, 43) and frames[-2][2].startswith("01 ")
    assert frames[-1] == (165, 25, "08 00 14 1e 00 7f 1a 32 ff ff ff ff ff ff")
    saved = [{"start": "08:00", "end": "20:30", "temperature_c": 26.5}]
    assert ha.states.get(save).attributes["saved_heater_schedule"] == saved
    assert ha.states.get(save).attributes["schedule_dirty"] is False
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(save).attributes["saved_heater_schedule"] == saved
    assert ha.states.get(save).attributes["schedule_dirty"] is False

    await _call(ha, "time", "set_value", entity_id=start2, time="19:00:00")
    await _call(ha, "time", "set_value", entity_id=end2, time="22:00:00")
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="overlap"):
        await _call(ha, "button", "press", entity_id=save)
    assert not ble.writes
    assert ha.states.get(save).attributes["saved_heater_schedule"] == saved
    assert ha.states.get(save).attributes["schedule_dirty"] is True
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(start2).state == "19:00:00"
    assert ha.states.get(end2).state == "22:00:00"
    assert ha.states.get(save).attributes["saved_heater_schedule"] == saved
    assert ha.states.get(save).attributes["schedule_dirty"] is True
    ble.writes.clear()

    await _call(ha, "time", "set_value", entity_id=end, time="08:00:00")
    await _call(ha, "time", "set_value", entity_id=end2, time="19:00:00")
    assert ha.states.get(save).attributes["schedule_dirty"] is True
    await _call(ha, "button", "press", entity_id=save)
    assert _payloads(ble, 5) == ["28 ff ff", "12 ff ff"]
    assert _payloads(ble, 25) == []
    assert ha.states.get(save).attributes["saved_heater_schedule"] == []
    assert ha.states.get(save).attributes["schedule_dirty"] is False
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(save).attributes["saved_heater_schedule"] == []
    assert ha.states.get(save).attributes["schedule_dirty"] is False

    await _call(ha, "time", "set_value", entity_id=end, time="20:30:00")
    ble.expect(165, 25, fail=True)
    with pytest.raises(HomeAssistantError, match="Could not write"):
        await _call(ha, "button", "press", entity_id=save)
    assert ha.states.get(save).attributes["saved_heater_schedule"] is None
    assert ha.states.get(save).attributes["schedule_dirty"] is True
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(save).attributes["saved_heater_schedule"] is None
    assert ha.states.get(save).attributes["schedule_dirty"] is True
    ble.writes.clear()
    await _call(ha, "select", "select_option", entity_id=mode, option="manual")
    await _call(ha, "select", "select_option", entity_id=mode, option="auto")
    assert _payloads(ble, 5) == ["0b ff ff", "12 ff ff"]
    with pytest.raises(ServiceValidationError):
        await _call(ha, "number", "set_value", entity_id=temperature, value=40)


async def test_fake_heater_scene_boundaries_and_manual_override(ha: HomeAssistant) -> None:
    """Load the simulator after HA has initialized its Bluetooth backend."""
    from custom_components.chihiros.fake import create_fake_device
    from custom_components.chihiros.vendor.chihiros_led_control.protocol.heater import HeaterScene

    heater = create_fake_device("FA:CE:C0:00:00:10")
    monday = datetime(2026, 1, 5, 22)
    scene = HeaterScene(time(22), time(2), 26.0, weekdays=0x40)
    heater.async_start_simulation("auto", (scene,))
    for instant, watts in (
        (datetime(2026, 1, 5, 21, 59), 0),
        (monday, 30),
        (datetime(2026, 1, 6), 30),
        (datetime(2026, 1, 6, 1, 59), 30),
        (datetime(2026, 1, 6, 2), 0),
        (datetime(2026, 1, 6, 22), 0),
    ):
        heater.async_advance_minute(instant)
        assert heater.measured_power_watts == watts

    await heater.set_temperature(23.0)
    heater.async_advance_minute(monday)
    assert heater.measured_power_watts == 0
    await heater.set_auto_mode()
    await heater.set_automatic_power(True)
    heater.async_advance_minute(monday)
    assert heater.measured_power_watts == 30
    assert heater.setting_temperature_celsius == 23.0

    # The device encodes an end time of 00:00 as 23:59.
    await heater.replace_scenes((HeaterScene(time(22), time(0), 26.0),))
    heater.async_advance_minute(datetime(2026, 1, 5, 23, 58))
    assert heater.measured_power_watts == 30
    heater.async_advance_minute(datetime(2026, 1, 5, 23, 59))
    assert heater.measured_power_watts == 0


async def test_fake_heater_telemetry_and_cleared_schedule(ha: HomeAssistant) -> None:
    """Measurements track target and bounded power; empty auto schedules do not heat."""
    from custom_components.chihiros.fake import create_fake_device

    heater = create_fake_device("FA:CE:C0:00:00:10")
    heater.async_start_simulation("manual", ())
    assert heater.measured_power_watts == 30
    before = heater.current_temperature_celsius
    heater.async_advance_minute(datetime(2026, 1, 5, 12))
    assert heater.current_temperature_celsius > before
    await heater.set_power(10)
    assert heater.measured_power_watts == 10
    await heater.set_temperature(23.0)
    assert heater.measured_power_watts == 0
    await heater.set_temperature(26.0)
    assert heater.measured_power_watts == 10
    await heater.replace_scenes(())
    assert heater.measured_power_watts == 0
    heater.async_advance_minute(datetime(2026, 1, 5, 12, 1))
    assert heater.measured_power_watts == 0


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
    assert _payloads(ble, 43) == ["00 19 0a 14", "00 19 14 14", "00 19 14 28"]
    assert tuple(float(ha.states.get(entity).state) for entity in (target, power, water, measured_power)) == (
        25.2,
        400,
        25,
        30,
    )


async def test_linked_stirrer_mirrors_program_and_verbatim_dose(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Link replays stored programming, then forwards an actual manual-run frame unchanged."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    stir = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    schedule = {"address": PUMP, "channel": 2, "mode": "timer", "points": [{"start": "08:30", "ml": 2.5}]}
    await _call(ha, DOMAIN, "set_dosing_schedule", **schedule, daily_ml=2.5, weekdays=["monday"])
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
    assert _payloads(stirrer, 27).count("01 00 02 00 23") == 1  # No replay after losing the slave's ACK.
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert "master_address" not in stir.data
    before = list(stirrer.writes)
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=2, ml=3.5)
    assert stirrer.writes == before


async def test_pump_schedule_attributes_track_same_type_draft_and_save(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Same-type changes remain drafts until a paused schedule is saved."""
    _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
        weekdays=["monday"],
        active=False,
    )
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    dose_time = _entity(ha, entry, "time", "dosing_pump_1_dose_time")
    days = _entity(ha, entry, "select", "dosing_pump_1_schedule_days")
    volume = _entity(ha, entry, "number", "dosing_pump_1_daily_dose")
    attrs = ha.states.get(switch).attributes
    assert attrs["schedule_dirty"] is False
    assert attrs["schedule_editable"] is True
    assert attrs["saved_schedule"]["type"] == "single"
    assert attrs["saved_schedule"]["days"] == "monday"
    assert attrs["saved_schedule"]["daily_ml"] == 2
    assert attrs["saved_schedule"]["points"][0]["start_hour"] == 8

    await _call(ha, "time", "set_value", entity_id=dose_time, time="09:00:00")
    assert ha.states.get(switch).attributes["schedule_dirty"] is True
    await _call(ha, "time", "set_value", entity_id=dose_time, time="08:00:00")
    assert ha.states.get(switch).attributes["schedule_dirty"] is False
    await _call(ha, "select", "select_option", entity_id=days, option="tuesday")
    assert ha.states.get(switch).attributes["schedule_dirty"] is True
    await _call(ha, "number", "set_value", entity_id=volume, value=3)
    await _call(ha, "button", "press", entity_id=save)
    attrs = ha.states.get(switch).attributes
    assert ha.states.is_state(switch, "off")
    assert attrs["schedule_dirty"] is False
    assert attrs["saved_schedule"]["days"] == "tuesday"
    assert attrs["saved_schedule"]["daily_ml"] == 3


async def test_pump_editor_retries_only_failed_mirror_and_preserves_compensation(
    ha: HomeAssistant, proxy: PeripheralProxy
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
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
    )
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1, compensate=True)
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    dose_time = _entity(ha, entry, "time", "dosing_pump_1_dose_time")
    switch = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    failing = True

    def reply(_frame: bytes) -> list[bytes]:
        if failing:
            raise BleakError("stirrer unavailable")
        return []

    failed.expect(165, 32, [0], respond=reply)
    await _call(ha, "time", "set_value", entity_id=dose_time, time="09:00:00")
    with pytest.raises(HomeAssistantError, match="linked stirrers"):
        await _call(ha, "button", "press", entity_id=save)
    assert ha.states.is_state(switch, "on")
    assert _payloads(pump, 32)[-1] == "00 01 01"
    assert _payloads(healthy, 32)[-1] == "00 01 01"
    pump_before, healthy_before = list(pump.writes), list(healthy.writes)
    failing = False
    await _call(ha, "button", "press", entity_id=save)
    assert pump.writes == pump_before
    assert healthy.writes == healthy_before
    assert _payloads(failed, 32)[-1] == "00 01 01"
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


async def test_pump_storage_failure_publishes_and_editor_retries(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Accepted programs and resets publish despite disk failure; Save retries persistence only."""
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
        address=PUMP,
        channel=1,
        mode="single",
        points=[{"start": "08:00", "ml": 2}],
        daily_ml=2,
    )
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    path = Path(ha.config.path(".storage", f"chihiros_dosing_programming_{PUMP.lower().replace(':', '_')}"))
    path.unlink()
    path.mkdir()
    try:
        with pytest.raises(HomeAssistantError, match="local storage"):
            await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=1)
        assert ha.states.is_state(schedule, "on")
        pump_before, stirrer_before = list(pump.writes), list(stirrer.writes)
    finally:
        path.rmdir()
    await _call(ha, "button", "press", entity_id=save)
    assert pump.writes == pump_before
    assert stirrer.writes == stirrer_before
    assert json.loads(path.read_text())["data"]["channels"]["0"]["active"] is True

    path.unlink()
    path.mkdir()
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
        await _call(ha, DOMAIN, "set_channel_active", **selector)
    assert [ble.writes for ble in (pump, stirrer)] == before

    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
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

    await _call(ha, DOMAIN, "set_channel_active", **selector, compensate=True)
    assert _payloads(pump, 32)[-1] == _payloads(stirrer, 32)[-1] == "01 01 01"
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"]
    assert _payloads(pump, 27)[-1] == _payloads(stirrer, 27)[-1] == "01 41 01 01 00 19"

    before = [len(ble.writes) for ble in (pump, stirrer)]
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=False)
    for ble, start in zip((pump, stirrer), before, strict=True):
        assert [(frame[5], frame[6:-1].hex(" ")) for frame in ble.writes[start:] if frame[0] == 165] == [
            (32, "01 00 00")
        ]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    daily.clear()
    with pytest.raises(HomeAssistantError, match="only applies when enabling a legacy pump"):
        await _call(ha, DOMAIN, "set_channel_active", **selector, enable=False, first_setting=True)
    before_pump = len(pump.writes)
    await _call(ha, DOMAIN, "set_channel_active", **selector)
    assert [frame[5] for frame in pump.writes[before_pump:] if frame[0] == 165] == [4, 32, 27, 21]
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"] * 2
    # Use the counter from the startup poll.
    assert _payloads(pump, 27)[-1] == _payloads(stirrer, 27)[-1] == "01 41 01 01 00 19"

    before_pump = len(pump.writes)
    await _call(ha, DOMAIN, "set_channel_active", **selector, first_setting=True)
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
    assert attrs["saved_schedule"]["days"] is None
    assert attrs["saved_schedule"]["points"][0]["duration_minutes"] == 120

    before = [len(ble.writes) for ble in (pump, stirrer)]
    await _call(ha, DOMAIN, "set_dosing_schedule", **selector, mode="timer", points=[{"start": "11:00", "ml": 1}])
    for ble, start in zip((pump, stirrer), before, strict=True):
        assert [frame[5] for frame in ble.writes[start:] if frame[0] == 165] == [32, 21]


@pytest.mark.parametrize("name", ["DYTDOS-test", "DYDOSE-test"])
async def test_same_day_rewrite_inhibits_only_after_todays_dose(
    ha: HomeAssistant, proxy: PeripheralProxy, name: str
) -> None:
    """Today's pump volume decides the flag, regardless of earlier HA writes."""
    dosed = [100, 0]  # tenths of a mL per channel, as the pump reports them
    ble = ScriptedResponder()

    def reply(_frame: bytes) -> list[bytes]:
        if name.startswith("DYDOSE"):
            return [dydose_daily_frame(*dosed)]
        return [bytes.fromhex("5b 10 16 00 01 22") + bytes([0, dosed[0], 0, dosed[1]]) + bytes(12)]

    ble.expect(165, 4, [5], respond=reply)
    proxy.advertise(PUMP, name, ble)
    entry = await _add_device(ha, PUMP, pump_count=2)

    async def program(at: str, channel: int = 2) -> int:
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
            entry_id=entry.entry_id,
            channel=channel,
            mode="single",
            points=[{"start": at, "ml": 10}],
            daily_ml=10,
            active=True,
        )
        return [frame for frame in ble.writes if frame[5] == 27][-1][9]  # first?0:1, the inhibit latch

    assert await program("09:00", channel=1) == 1  # Already dosed before the first HA save.
    assert await program("09:00") == 0  # First write and no dose yet.
    assert await program("12:35") == 0  # moved before it dosed: the dose still runs today
    dosed[1] = 100
    assert await program("18:00") == 1  # already dosed today: no second dose


@pytest.mark.parametrize("old_mask", [None, 0x20], ids=["slots-only", "sunday-first-mask"])
async def test_legacy_pump_requires_new_weekdays_before_reusing_old_slots(
    ha: HomeAssistant, proxy: PeripheralProxy, old_mask: int | None
) -> None:
    """Unknown and old masks cannot activate slots on either device under a Monday-first clock."""
    pump, stirrer = _pump(proxy), ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    key = f"{DOMAIN}_dosing_programming_{PUMP.lower().replace(':', '_')}"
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
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    selector = {"address": PUMP, "channel": 2}
    schedule = {"mode": "timer", "points": [{"start": "08:30", "ml": 2.5}]}
    before = [list(ble.writes) for ble in (pump, stirrer)]
    with pytest.raises(HomeAssistantError, match="needs a Monday-first weekday mask"):
        await _call(ha, DOMAIN, "set_channel_active", **selector)
    with pytest.raises(HomeAssistantError, match="needs a Monday-first weekday mask"):
        await _call(ha, DOMAIN, "set_dosing_schedule", **selector, **schedule)
    with pytest.raises(HomeAssistantError, match="needs a Monday-first weekday mask"):
        await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    assert [ble.writes for ble in (pump, stirrer)] == before

    await _call(ha, DOMAIN, "set_dosing_schedule", **selector, **schedule, active=False)
    await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == []
    assert _payloads(pump, 27) == _payloads(stirrer, 27) == []

    await _call(
        ha, DOMAIN, "set_dosing_schedule", **selector, **schedule, daily_ml=2.5, weekdays=["monday"], first_setting=True
    )
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_dosing_schedule", **selector, **schedule)
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"] * 2
    assert _payloads(pump, 27) == _payloads(stirrer, 27) == ["01 40 01 00 00 19"]


@pytest.mark.parametrize("prefix", ["DYDOSE", "DYDOSED"])
async def test_legacy_pump_limits_channel_options_and_stale_entries(
    ha: HomeAssistant, proxy: PeripheralProxy, prefix: str
) -> None:
    """Real legacy pumps reject eight-channel config and clamp older entries at setup."""
    pump = ScriptedResponder()
    proxy.advertise(PUMP, f"{prefix}-test", pump)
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

    ha.config_entries.async_update_entry(entry, options={"pump_count": 8})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="has 4 pumps"):
        await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=5, ml=4)
    assert _payloads(pump, 27) == []
    options = ha.config_entries.options
    result = await options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await options.async_configure(result["flow_id"], {"pump_count": "8"})
    result = await options.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["pump_count"] == 4
    await ha.async_block_till_done()


async def test_generic_pump_keeps_eight_channels_and_iso_programming(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Legacy slot and weekday constraints do not apply to a generic pump."""
    pump = ScriptedResponder()
    pump.expect(165, 4, [5], respond=[bytes.fromhex("5b 10 16 00 01 22") + bytes(16)])
    proxy.advertise(PUMP, "DYNDOS-test", pump)
    entry = await _add_device(ha, PUMP, pump_count=8)
    mode_uid = f"{entry.unique_id}_dosing_pump_1_schedule_mode"
    assert er.async_get(ha).async_get_entity_id("sensor", DOMAIN, mode_uid) is None
    selector = {"address": PUMP, "channel": 8}
    await _call(ha, DOMAIN, "set_channel_active", **selector)
    assert _payloads(pump, 32) == ["07 00 01"]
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
    assert _payloads(pump, 32)[-1] == "07 00 00"
    assert _payloads(pump, 21) == ["07 03 08 1e 00 19"]
    assert _payloads(pump, 27) == ["07 40 01 00 00 19"]
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=8, ml=2.5)
    assert _payloads(pump, 27)[-1] == "07 00 00 00 19"


async def test_stirrer_links_unprogrammed_pump_but_explicit_sync_reports_missing_program(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Linking an empty master succeeds without pretending a manual replay succeeded."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        address=STIRRER,
        channel=1,
        points=[{"start": "07:00", "minutes": 5}],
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
    standalone = {"address": STIRRER, "channel": 1, "points": [{"start": "07:00", "minutes": 5}]}
    await _call(ha, DOMAIN, "set_stir_schedule", **standalone, weekdays=["monday"])
    for channel in (1, 2):
        await _call(
            ha,
            DOMAIN,
            "set_dosing_schedule",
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
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        address=STIRRER,
        channel=1,
        points=[{"start": "07:00", "minutes": 5}],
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
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        address=STIRRER,
        channel=1,
        points=[{"start": "07:00", "minutes": 5}],
        active=False,
    )
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    result = await options.async_configure(form["flow_id"], {"stirrer_channel_count": "2", "master_address": "none"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert "master_address" not in entry.data
    assert _payloads(stirrer, 5)[-4:] == ["19 ff ff", "1a ff ff", "1b ff ff", "1c ff ff"]
    assert _payloads(stirrer, 27)[-1] == "00 7f 01 00 00 00"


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


@pytest.mark.parametrize(("old_count", "new_count"), [(2, 4), (4, 2)])
async def test_stirrer_options_count_serializes_pump_write(
    ha: HomeAssistant, proxy: PeripheralProxy, old_count: int, new_count: int
) -> None:
    """A concurrent pump update uses the new mapping after the replay finishes."""
    pump = _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=4)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=old_count)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    options = ha.config_entries.options
    form = await options.async_init(entry.entry_id)
    pause = proxy.pause_write(STIRRER, 32)
    pump_written = asyncio.Event()

    def mark_pump_write(_frame: bytes) -> list[bytes]:
        pump_written.set()
        return []

    pump.expect(165, 21, [2], respond=mark_pump_write)
    change = asyncio.create_task(
        options.async_configure(form["flow_id"], {"stirrer_channel_count": str(new_count), "master_address": PUMP})
    )
    update = None
    try:
        await pause.wait(timeout=2)
        update = asyncio.create_task(
            ha.services.async_call(
                DOMAIN,
                "set_dosing_schedule",
                {
                    "address": PUMP,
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
    except BaseException:
        pause.release.set()
        change.cancel()
        if update is not None:
            update.cancel()
        await asyncio.gather(change, *([update] if update is not None else []), return_exceptions=True)
        raise
    finally:
        pause.release.set()
    result, _ = await asyncio.gather(change, update)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    frames = _payloads(stirrer, 21)
    assert ("02 03 08 1e 00 19" in frames) == (new_count == 4)
    if new_count == 2:
        assert "1b ff ff" in _payloads(stirrer, 5)


async def test_stirrer_options_unlink_failure_is_retryable(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A partial restore is rolled back to the master before offering a retry."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=1, points=[{"start": "07:00", "minutes": 5}])
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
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


async def test_stirrer_saved_delay_applies_to_empty_master(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Linking replays saved dose delay even when there are no recorded timers."""
    _pump(proxy)
    stirrer = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_dose_delay", address=PUMP, enabled=True)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP, mirror=False)
    assert _payloads(stirrer, 31) == []
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert _payloads(stirrer, 31) == ["01"]


async def test_stirrer_service_respects_configured_channels(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The HA channel limit protects the device, and an accepted schedule is translated."""
    ble = ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", ble)
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    switch = _entity(ha, entry, "switch", "stir_channel_2")
    speed = _entity(ha, entry, "number", "stir_channel_2_speed")
    await _call(ha, "number", "set_value", entity_id=speed, value=16)
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert ha.states.is_state(switch, "on")
    assert float(ha.states.get(speed).state) == 16
    assert _payloads(ble, 42) == ["01 00 00 10"]
    points = [{"start": "08:00", "minutes": 5}]
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="has 2 stir channels configured"):
        await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=3, points=points)
    with pytest.raises(HomeAssistantError, match="Standalone stirrer schedules require first_setting: true"):
        await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, first_setting=False)
    assert ble.writes == before
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, weekdays=["monday"])
    assert _payloads(ble, 21) == ["01 03 08 00 00 1e"]
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, weekdays=["monday"])
    assert _payloads(ble, 27) == ["01 40 01 00 00 00"] * 2


@pytest.mark.parametrize("decision", ["retry", "continue"])
async def test_calibration_requires_decision_after_ambiguous_timed_run(
    ha: HomeAssistant, proxy: PeripheralProxy, decision: str
) -> None:
    """A possibly delivered dose is not resent without another explicit user submission."""
    ble = _pump(proxy)
    entry = await _add_device(ha, PUMP, pump_count=2)
    assert await async_setup_component(ha, "repairs", {})
    manager = repairs_flow_manager(ha)
    assert manager is not None
    await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_calibrate"))
    issue_id = f"chihiros_calibrate_{entry.entry_id}"
    assert ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    assert result["step_id"] == "calibrate_pump"
    flow_id = result["flow_id"]
    result = await manager.async_configure(flow_id, {"pump": "2"})
    assert result["step_id"] == "calibrate_run"

    timed = "01 05 ff ff"

    def fail_first_timed_write(_frame: bytes) -> list[bytes]:
        if _payloads(ble, 22).count(timed) == 1:
            raise BleakError("acknowledgement lost")
        return []

    ble.expect(165, 22, [1, 5], respond=fail_first_timed_write)
    result = await manager.async_configure(flow_id, {})
    assert result["step_id"] == "calibrate_dose_unclear"
    assert _payloads(ble, 22) == [timed]
    result = await manager.async_configure(flow_id, {"dose_choice": decision})
    assert _payloads(ble, 22) == [timed]
    if decision == "retry":
        assert result["step_id"] == "calibrate_run"
        result = await manager.async_configure(flow_id, {})
        assert _payloads(ble, 22) == [timed, timed]
    assert result["step_id"] == "calibrate_measure"

    result = await manager.async_configure(flow_id, {"volume_ml": 4.05})
    assert result["step_id"] == "calibrate_test"
    assert _payloads(ble, 22)[-1] == "01 ff 04 05"
    test_dose_fails = decision == "continue"
    if test_dose_fails:
        ble.expect(165, 27, [1], fail=True)
        result = await manager.async_configure(flow_id, {})
        assert result["step_id"] == "calibrate_dose_unclear"
        result = await manager.async_configure(flow_id, {"dose_choice": "continue"})
    else:
        result = await manager.async_configure(flow_id, {})
    assert result["step_id"] == "calibrate_accuracy"
    assert _payloads(ble, 27) == ["01 00 00 00 28"]  # Calibration verification is not an extra dose.
    result = await manager.async_configure(flow_id, {"accurate": "yes"})
    await ha.async_block_till_done()
    assert result["reason"] == "calibration_complete"
    assert ir.async_get(ha).async_get_issue(DOMAIN, issue_id) is None
    total = _entity(ha, entry, "sensor", "dosing_pump_2_dosed_today")
    assert ha.states.is_state(total, "0.0" if test_dose_fails else "4.0")


async def test_lowering_pump_count_removes_excess_pump_entities(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Entities of pumps beyond a lowered channel count leave the registry instead of staying unavailable."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=4)
    assert _entity(ha, entry, "button", "dosing_pump_4_dose")

    ha.config_entries.async_update_entry(entry, options={"pump_count": 2})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()

    registry = er.async_get(ha)
    unique_ids = {item.unique_id for item in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert f"{entry.unique_id}_dosing_pump_2_dose" in unique_ids
    assert f"{entry.unique_id}_dosing_pump_calibrate" in unique_ids
    assert not [
        uid
        for uid in unique_ids
        if uid.startswith((f"{entry.unique_id}_dosing_pump_3_", f"{entry.unique_id}_dosing_pump_4_"))
    ]


async def test_former_remaining_sensor_is_replaced_by_number(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The read-only remaining-content sensor leaves the registry; a settable number takes its place."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    registry = er.async_get(ha)
    unique_id = f"{entry.unique_id}_dosing_pump_1_container_remaining"
    registry.async_get_or_create("sensor", DOMAIN, unique_id, config_entry=entry)
    select_id = f"{entry.unique_id}_dosing_pump_1_mode"
    registry.async_get_or_create("select", DOMAIN, select_id, config_entry=entry)

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, unique_id) is None
    assert registry.async_get_entity_id("select", DOMAIN, select_id) is None
    assert registry.async_get_entity_id("number", DOMAIN, unique_id)


async def test_led_schedule_preserves_auto_mode_entity_id(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Keep automations targeting a customized Auto Mode ID working on upgrade."""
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
    assert ha.states.is_state(auto, "on")
    assert _schedule_payloads(ble) == []


async def test_entity_names_follow_the_user_language(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Channel entities start with the channel, so each pump's rows sort together, in the user's language."""
    ha.config.language = "hu"
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    slot = _entity(ha, entry, "time", "dosing_pump_2_timer_3_time")
    names = {
        suffix: ha.states.get(_entity(ha, entry, domain, suffix)).attributes["friendly_name"]
        for domain, suffix in (
            ("text", "dosing_pump_1_liquid"),
            ("number", "dosing_pump_2_container_remaining"),
            ("button", "dosing_pump_1_dose"),
        )
    }
    assert names["dosing_pump_1_liquid"].endswith(" 1. pumpa")
    assert names["dosing_pump_2_container_remaining"].endswith(" 2. pumpa: tartály maradék")
    assert names["dosing_pump_1_dose"].endswith(" 1. pumpa: adagolás most")
    assert ha.states.get(slot).attributes["friendly_name"].endswith(" 2. pumpa: d) időpont 3")

    days = _entity(ha, entry, "select", "dosing_pump_1_schedule_days")
    labels = await async_get_translations(ha, "hu", "entity", [DOMAIN])
    prefix = "component.chihiros.entity.select.pump_schedule_days.state."
    assert ha.states.get(days).attributes["friendly_name"].endswith(" 1. pumpa: b) napok")
    assert set(ha.states.get(days).attributes["options"]) == {
        key.removeprefix(prefix) for key in labels if key.startswith(prefix)
    }
    assert labels[f"{prefix}monday_thursday"] == "H, Cs"


async def test_heater_has_no_led_schedule_sensor(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The LED-only schedule sensor is not created for heaters."""
    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    entry = await _add_device(ha, HEATER)
    assert er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{entry.unique_id}_schedule_points") is None


async def test_custom_commander_name_preserves_advertised_identity(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A user-chosen name cannot change the hardware family or Lite schedule capability."""
    advertised = "DYCOM-test"
    proxy.advertise(LIGHT, advertised, ScriptedResponder())
    cached = async_ble_device_from_address(ha, LIGHT, True)
    flow = ha.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {CONF_ADDRESS: LIGHT})
    assert result["step_id"] == "fallback_config"
    result = await flow.async_configure(result["flow_id"], {"name": "DYDOSE-custom", "device_type": "rgb"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done()

    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.title == "DYDOSE-custom"
    assert cached is not None and cached.name == advertised
    assert async_ble_device_from_address(ha, LIGHT, True).name == advertised
    device = ha.data[DOMAIN][entry.entry_id].device
    assert set(device.colors) == {"red", "green", "blue"}
    assert not device.supports_weekdays


async def test_coordinator_refreshes_only_on_availability_changes(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Repeated advertisements don't refresh listeners until reachability changes."""
    name = "DYWPRO60-test"
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, name, ble)
    entry = await _add_device(ha, LIGHT)
    coordinator = ha.data[DOMAIN][entry.entry_id].coordinator
    availability: list[bool] = []

    @callback
    def track_availability() -> None:
        availability.append(coordinator.available)

    unsubscribe = coordinator.async_add_listener(track_availability)
    try:
        proxy.advertise(LIGHT, f"{name}-2", ble)
        proxy.advertise(LIGHT, f"{name}-3", ble)
        assert availability == []
        proxy.expire(LIGHT, name)
        proxy.advertise(LIGHT, name, ble)
        proxy.advertise(LIGHT, f"{name}-2", ble)
        assert availability == [False, True]
    finally:
        unsubscribe()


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
            assert runtime.device.pump_count == runtime.dosing_totals.pump_count == 4
    finally:
        if old_value is None:
            os.environ.pop("CHIHIROS_FAKE_DEVICES", None)
        else:
            os.environ["CHIHIROS_FAKE_DEVICES"] = old_value


@pytest.mark.parametrize(
    "address", ["FA:CE:C0:00:00:11", "FA:CE:C0:00:00:12", "FA:CE:C0:00:00:13"], ids=["Pro", "APRO", "Classic"]
)
async def test_fake_co2_schedule_through_device_picker(tmp_path: Path, address: str) -> None:
    """All simulated controllers expose write-only schedule controls through HA."""
    old_value = os.environ.get("CHIHIROS_FAKE_DEVICES")
    os.environ["CHIHIROS_FAKE_DEVICES"] = "1"
    try:
        async with _running_ha(tmp_path) as hass:
            entry = await _add_device(hass, address)
            switch = _entity(hass, entry, "switch", "co2_schedule")
            start = _entity(hass, entry, "time", "co2_start")
            end = _entity(hass, entry, "time", "co2_end")
            assert hass.states.is_state(switch, "off")

            await _call(hass, "time", "set_value", entity_id=start, time="12:30:00")
            await _call(hass, "time", "set_value", entity_id=end, time="18:45:00")
            await _call(hass, "switch", "turn_on", entity_id=switch)
            assert hass.states.is_state(switch, "on")

            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.is_state(switch, "on")
            assert hass.states.is_state(start, "12:30:00")
            assert hass.states.is_state(end, "18:45:00")
            await _call(hass, "switch", "turn_off", entity_id=switch)
            assert hass.states.is_state(switch, "off")
    finally:
        if old_value is None:
            os.environ.pop("CHIHIROS_FAKE_DEVICES", None)
        else:
            os.environ["CHIHIROS_FAKE_DEVICES"] = old_value


@pytest.mark.parametrize(("prefix", "replays"), [("DYPCO2", True), ("DYAPRCO2", True), ("DYCO2", False)])
async def test_co2_schedule_switch_writes_restores_and_resyncs(
    ha: HomeAssistant, proxy: PeripheralProxy, prefix: str, replays: bool
) -> None:
    """Restore the saved setting for all models without rewriting unverified slots on startup."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, f"{prefix}-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    start = _entity(ha, entry, "time", "co2_start")
    end = _entity(ha, entry, "time", "co2_end")
    assert ha.states.is_state(switch, "off")
    assert ble.writes == []

    await _call(ha, "time", "set_value", entity_id=start, time="12:30:00")
    await _call(ha, "time", "set_value", entity_id=end, time="19:00:00")
    assert ble.writes == []
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["0c 1e 64", "13 00 00"]
    assert _payloads(ble, 1) == ["0c 1e 13 00 01"]
    assert ha.states.is_state(switch, "on")
    assert "assumed_state" not in ha.states.get(switch).attributes

    ble.writes.clear()
    for entity_id, value in ((start, "13:15:00"), (end, "18:45:00")):
        with pytest.raises(HomeAssistantError, match="Turn off this CO2 schedule"):
            await _call(ha, "time", "set_value", entity_id=entity_id, time=value)
    assert ha.states.is_state(switch, "on")
    assert ha.states.is_state(start, "12:30:00")
    assert ha.states.is_state(end, "19:00:00")
    assert ble.writes == []

    await _call(ha, "switch", "turn_off", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 6f", "13 00 6f"]
    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=end, time="18:45:00")
    assert ha.states.is_state(switch, "off")
    assert ha.states.is_state(end, "18:45:00")
    assert ble.writes == []
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 64", "12 2d 00"]
    assert _payloads(ble, 1) == ["0c 1e 12 2d 01"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "on")
    assert ha.states.is_state(start, "12:30:00")
    assert ha.states.is_state(end, "18:45:00")
    assert ha.states.get(switch).attributes["off_time"] == "18:45"
    assert len(_payloads(ble, 9)) == 1
    if replays:
        assert _payloads(ble, 5) == ["07 ff ff"]
        assert _payloads(ble, 22) == ["0c 1e 64", "12 2d 00"]
        assert _payloads(ble, 1) == ["0c 1e 12 2d 01"]
    else:
        assert [frame[5] for frame in ble.writes] == [4, 9]

    ble.writes.clear()
    await _call(ha, "switch", "toggle", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 6f", "12 2d 6f"]
    assert _payloads(ble, 1) == ["0c 1e 12 2d 00"]
    assert ha.states.is_state(switch, "off")
    ble.writes.clear()
    for invalid_start in ("18:45:00", "21:00:00"):
        with pytest.raises(HomeAssistantError, match="Start Time must be before End Time"):
            await _call(ha, "time", "set_value", entity_id=start, time=invalid_start)
    assert ha.states.is_state(start, "12:30:00")
    assert ble.writes == []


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
            entry_id = entry.entry_id
            switch = _entity(ha, entry, "switch", "co2_schedule")
            start = _entity(ha, entry, "time", "co2_start")
            end = _entity(ha, entry, "time", "co2_end")
            await _call(ha, "time", "set_value", entity_id=start, time="11:30:00")
            await _call(ha, "time", "set_value", entity_id=end, time="19:30:00")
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
            assert ha.states.is_state(start, "11:30:00")
            assert ha.states.is_state(end, "19:30:00")
            assert len(_payloads(ble, 9)) == 1
            assert _payloads(ble, 22) == ["0b 1e 64", "13 1e 00"]
        finally:
            cancel()


async def _co2_options_form(ha: HomeAssistant, entry: ConfigEntry, step: str) -> str:
    options = ha.config_entries.options
    menu = await options.async_init(entry.entry_id)
    assert menu["type"] is FlowResultType.MENU
    form = await options.async_configure(menu["flow_id"], {"next_step_id": step})
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == step
    return form["flow_id"]


async def _add_co2_window(ha: HomeAssistant, entry: ConfigEntry, start: str, end: str) -> None:
    flow_id = await _co2_options_form(ha, entry, "co2_add_schedule")
    result = await ha.config_entries.options.async_configure(flow_id, {"start": start, "end": end})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done()


async def test_co2_manage_multiple_schedule_rows(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Migrate a single window, add nonoverlapping rows, and remove one without losing another."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    first = _entity(ha, entry, "switch", "co2_schedule")
    saved = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    await saved.async_save({"enabled": True, "start": "09:00", "end": "11:00", "needs_clear": False})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(first, "on")
    assert _payloads(ble, 22) == ["09 00 64", "0b 00 00"]

    ble.writes.clear()
    await _add_co2_window(ha, entry, "11:00:00", "14:00:00")
    second = _entity(ha, entry, "switch", "co2_schedule_2")
    second_start = _entity(ha, entry, "time", "co2_start_2")
    second_end = _entity(ha, entry, "time", "co2_end_2")
    assert ha.states.get(first).attributes["friendly_name"].endswith("CO2 schedule")
    assert ha.states.get(second).attributes["friendly_name"].endswith("Schedule 2")
    assert ha.states.get(second_start).attributes["friendly_name"].endswith("Schedule 2: start")
    assert ha.states.is_state(second, "off")
    assert ha.states.is_state(second_start, "11:00:00")
    assert ha.states.is_state(second_end, "14:00:00")
    with pytest.raises(HomeAssistantError, match="must not overlap or share endpoints"):
        await _call(ha, "switch", "turn_on", entity_id=second)
    assert ha.states.is_state(second, "off")
    assert ble.writes == []

    await _call(ha, "time", "set_value", entity_id=second_start, time="13:00:00")
    await _call(ha, "switch", "turn_on", entity_id=second)
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 64", "0b 00 00", "0d 00 64", "0e 00 00"]
    assert ha.states.is_state(second, "on")

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(first, "on")
    assert ha.states.is_state(second, "on")
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 64", "0b 00 00", "0d 00 64", "0e 00 00"]

    ble.writes.clear()
    flow_id = await _co2_options_form(ha, entry, "co2_remove_schedule")
    result = await ha.config_entries.options.async_configure(flow_id, {"row_id": "1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.get(first) is None
    assert er.async_get(ha).async_get_entity_id("switch", DOMAIN, f"{entry.unique_id}_co2_schedule") is None
    assert ha.states.is_state(second, "on")
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 6f", "0b 00 6f", "0d 00 64", "0e 00 00"]


async def _replace_co2(ha: HomeAssistant, entry: ConfigEntry, expected: list[dict], periods: list[dict]) -> None:
    await _call(ha, DOMAIN, "set_co2_schedule", entry_id=entry.entry_id, expected=expected, periods=periods)


def _co2_row(row_id: int, start: str, end: str, enabled: bool) -> dict:
    return {"row_id": row_id, "start": start, "end": end, "enabled": enabled}


async def test_co2_service_replaces_active_rows_and_preserves_ids(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Replace active windows once, retaining entity identities and monotonic row IDs."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    first = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=first)
    original = _co2_row(1, "09:00", "17:00", True)
    edited = _co2_row(1, "10:00", "12:00", True)
    second = _co2_row(2, "14:00", "16:00", True)
    ble.writes.clear()

    await _replace_co2(ha, entry, [original], [edited, {k: v for k, v in second.items() if k != "row_id"}])
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f", "0a 00 64", "0c 00 00", "0e 00 64", "10 00 00"]
    assert _entity(ha, entry, "switch", "co2_schedule") == first
    second_switch = _entity(ha, entry, "switch", "co2_schedule_2")
    assert ha.states.is_state(first, "on")
    assert ha.states.is_state(second_switch, "on")
    assert ha.states.is_state(_entity(ha, entry, "time", "co2_start"), "10:00:00")

    store = Store(ha, 1, f"{DOMAIN}.co2_schedule.{entry.entry_id}", atomic_writes=True)
    saved = await store.async_load()
    assert saved["rows"] == {
        "1": {"start": "10:00", "end": "12:00", "enabled": True},
        "2": {"start": "14:00", "end": "16:00", "enabled": True},
    }
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert _entity(ha, entry, "switch", "co2_schedule") == first
    assert _entity(ha, entry, "switch", "co2_schedule_2") == second_switch
    assert ha.states.is_state(first, "on")
    assert ha.states.is_state(second_switch, "on")

    ble.writes.clear()
    await _replace_co2(ha, entry, [second, edited], [second])
    assert ha.states.get(first) is None
    assert _entity(ha, entry, "switch", "co2_schedule_2") == second_switch
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert "0a 00 6f" in _payloads(ble, 22)
    assert "0c 00 6f" in _payloads(ble, 22)

    ble.writes.clear()
    third = _co2_row(3, "18:00", "19:00", False)
    await _replace_co2(ha, entry, [second], [second, {k: v for k, v in third.items() if k != "row_id"}])
    assert ble.writes == []
    third_switch = _entity(ha, entry, "switch", "co2_schedule_3")
    assert ha.states.is_state(third_switch, "off")
    assert set((await store.async_load())["rows"]) == {"2", "3"}

    await _replace_co2(ha, entry, [third, second], [])
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert "0e 00 6f" in _payloads(ble, 22)
    assert "10 00 6f" in _payloads(ble, 22)
    assert ha.states.get(second_switch) is None
    assert ha.states.get(third_switch) is None
    assert (await store.async_load())["rows"] == {}
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert (await store.async_load())["rows"] == {}
    ble.writes.clear()
    await _replace_co2(ha, entry, [], [{"start": "08:00", "end": "09:00", "enabled": False}])
    assert ble.writes == []
    assert ha.states.is_state(_entity(ha, entry, "switch", "co2_schedule_4"), "off")


async def test_co2_service_stages_disabled_rows_without_ble(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Disabled edits, including overlap with active windows, only change local state."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    first = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=first)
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
    assert ha.states.is_state(_entity(ha, entry, "time", "co2_start_2"), "12:00:00")
    assert ha.states.is_state(_entity(ha, entry, "switch", "co2_schedule_2"), "off")
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(_entity(ha, entry, "time", "co2_start_2"), "12:00:00")
    assert ha.states.is_state(first, "on")


@pytest.mark.parametrize(
    "periods",
    [
        [_co2_row(1, "09:00", "12:00", True), {"start": "11:00", "end": "13:00", "enabled": True}],
        [_co2_row(1, "09:00", "12:00", True), {"start": "12:00", "end": "13:00", "enabled": True}],
        [_co2_row(1, "09:00", "09:00", False)],
        [_co2_row(1, "21:00", "02:00", False)],
        [_co2_row(1, "24:00", "25:00", False)],
        [_co2_row(1, "09:00", "17:00", False)] + [{"start": "10:00", "end": "11:00", "enabled": False}] * 5,
        [_co2_row(99, "09:00", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", False), _co2_row(1, "18:00", "19:00", False)],
    ],
    ids=["overlap", "shared-endpoint", "equal", "overnight", "invalid-time", "six-rows", "unknown-id", "duplicate-id"],
)
async def test_co2_service_rejects_invalid_replacements(
    ha: HomeAssistant, proxy: PeripheralProxy, periods: list[dict]
) -> None:
    """Reject invalid desired rows without altering entities or contacting the controller."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    start = _entity(ha, entry, "time", "co2_start")
    before = ha.states.get(start)
    ble.writes.clear()
    with pytest.raises((HomeAssistantError, vol.Invalid)):
        await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", False)], periods)
    assert ble.writes == []
    assert ha.states.get(start) == before


@pytest.mark.parametrize(
    "expected",
    [
        [],
        [_co2_row(1, "09:01", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", True)],
        [_co2_row(2, "09:00", "17:00", False)],
        [_co2_row(1, "09:00", "17:00", False)] * 2,
    ],
    ids=["missing", "time", "enabled", "id", "duplicate"],
)
async def test_co2_service_rejects_stale_expected(
    ha: HomeAssistant, proxy: PeripheralProxy, expected: list[dict]
) -> None:
    """Compare the complete expected snapshot before saving or sending anything."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    start = _entity(ha, entry, "time", "co2_start")
    before = ha.states.get(start)
    ble.writes.clear()
    with pytest.raises((HomeAssistantError, vol.Invalid)):
        await _replace_co2(ha, entry, expected, [_co2_row(1, "10:00", "11:00", True)])
    assert ble.writes == []
    assert ha.states.get(start) == before


async def test_co2_service_storage_failure_preserves_active_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failed journal save cannot touch the controller or publish an edit."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    first = _entity(ha, entry, "switch", "co2_schedule")
    start = _entity(ha, entry, "time", "co2_start")
    await _call(ha, "switch", "turn_on", entity_id=first)
    path = Path(ha.config.path(".storage", f"{DOMAIN}.co2_schedule.{entry.entry_id}"))
    backup = path.with_suffix(".backup")
    path.rename(backup)
    path.mkdir()
    ble.writes.clear()
    try:
        with pytest.raises(HomeAssistantError):
            await _replace_co2(ha, entry, [_co2_row(1, "09:00", "17:00", True)], [_co2_row(1, "10:00", "12:00", True)])
        assert ble.writes == []
        assert ha.states.is_state(first, "on")
        assert ha.states.is_state(start, "09:00:00")
    finally:
        path.rmdir()
        backup.rename(path)


async def test_co2_service_interrupted_replace_recovers_all_windows(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An uncertain replace blocks further edits until every old and attempted window is cleared."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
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


@pytest.mark.parametrize(("prefix", "replays"), [("DYPCO2", True), ("DYCO2", False)])
async def test_co2_resync_on_return_of_availability(
    ha: HomeAssistant, proxy: PeripheralProxy, prefix: str, replays: bool
) -> None:
    """Returning controllers get only the clock unless slot loss is known."""
    name = f"{prefix}-test"
    ble = ScriptedResponder()
    proxy.advertise(CO2, name, ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)

    ble.writes.clear()
    proxy.expire(CO2, name)
    assert ha.states.is_state(switch, "unavailable")
    proxy.advertise(CO2, name, ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "on")
    assert len(_payloads(ble, 9)) == 1
    if replays:
        assert _payloads(ble, 5) == ["07 ff ff"]
        assert _payloads(ble, 22) == ["09 00 64", "11 00 00"]
    else:
        assert [frame[5] for frame in ble.writes if frame[5] != 4] == [9]

    ble.writes.clear()
    proxy.advertise(CO2, name, ble)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ble.writes == []


async def test_co2_time_edit_and_recovery_during_turn_off_stay_off(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Time edits and a reconnect queued behind disabling must not reactivate the valve."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    start = _entity(ha, entry, "time", "co2_start")
    end = _entity(ha, entry, "time", "co2_end")
    await _call(ha, "time", "set_value", entity_id=start, time="12:30:00")
    await _call(ha, "time", "set_value", entity_id=end, time="19:00:00")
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
            ha.services.async_call("time", "set_value", {"entity_id": start, "time": "13:15:00"}, blocking=True)
        )
        await asyncio.sleep(0)
    finally:
        pause.release.set()
    await asyncio.gather(turn_off, edit)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "off")
    assert ha.states.is_state(start, "13:15:00")
    assert ha.states.is_state(end, "19:00:00")
    assert _payloads(ble, 22) == ["0c 1e 6f", "13 00 6f"]


async def test_co2_unload_cancels_inflight_startup_replay(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Unloading cancels replay and clears slots after the reset may have landed."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)

    ble.writes.clear()
    pause = proxy.pause_write(CO2, 22)
    try:
        assert await ha.config_entries.async_reload(entry.entry_id)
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
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "switch", "turn_on", entity_id=switch)
    await _add_co2_window(ha, entry, "19:00:00", "21:15:00")
    second = _entity(ha, entry, "switch", "co2_schedule_2")
    await _call(ha, "switch", "turn_on", entity_id=second)
    ble.writes.clear()
    clear_available = False

    def write_empty(_frame: bytes) -> list[bytes]:
        if not clear_available:
            raise BleakError("cleanup unavailable")
        return []

    ble.expect(90, 22, [21, 15, 0x00], fail=True)
    ble.expect(90, 22, [19, 0, 0x6F], respond=write_empty)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "unknown")
    assert ha.states.is_state(second, "unknown")
    assert "09 00 64" in _payloads(ble, 22)

    clear_available = True
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "off")
    assert ha.states.is_state(second, "off")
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
            first = _entity(hass, entry, "switch", "co2_schedule")
            await _call(hass, "switch", "turn_on", entity_id=first)
            await _add_co2_window(hass, entry, "19:00:00", "21:00:00")
            second = _entity(hass, entry, "switch", "co2_schedule_2")
            pause = adapter.pause_write(CO2, 5)
            write = asyncio.create_task(
                hass.services.async_call("switch", "turn_on", {"entity_id": second}, blocking=True)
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
        assert hass.states.is_state(_entity(hass, entry, "switch", "co2_schedule"), "off")
        assert hass.states.is_state(_entity(hass, entry, "switch", "co2_schedule_2"), "off")
        assert _payloads(ble, 22) == ["09 00 6f", "11 00 6f", "13 00 6f", "15 00 6f"]
        assert _payloads(ble, 1) == ["09 00 11 00 00", "13 00 15 00 00"]


async def test_co2_five_row_limit_and_legacy_six_active_recovery(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reject new rows at the cap, but retain and clear all older active rows."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    for hour in range(1, 5):
        await _add_co2_window(ha, entry, f"{hour:02}:00:00", f"{hour:02}:30:00")
    flow_id = await _co2_options_form(ha, entry, "co2_add_schedule")
    result = await ha.config_entries.options.async_configure(flow_id, {"start": "06:00:00", "end": "06:30:00"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"]["base"] == "schedule_error"
    assert "5" in result["description_placeholders"]["error"]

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
    for row in range(1, 7):
        suffix = "co2_schedule" if row == 1 else f"co2_schedule_{row}"
        assert ha.states.is_state(_entity(ha, entry, "switch", suffix), "off")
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


@pytest.mark.parametrize("unreadable", [None, "{", '{"version": 1, "data": {}}'], ids=["read-error", "json", "schema"])
async def test_co2_unreadable_journal_keeps_entry_unloaded(
    ha: HomeAssistant, proxy: PeripheralProxy, unreadable: str | None
) -> None:
    """Do not publish editable defaults or replace a journal that cannot be read."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    key = f"{DOMAIN}.co2_schedule.{entry.entry_id}"
    await Store(ha, 1, key, atomic_writes=True).async_save(
        {
            "rows": {"1": {"enabled": False, "start": "09:00", "end": "11:00"}},
            "next_row": 2,
            "pending_clear": [("09:00", "11:00")],
        }
    )
    path = Path(ha.config.path(".storage", key))
    backup = path.with_suffix(".backup")
    path.rename(backup)
    if unreadable is None:
        path.mkdir()
    else:
        path.write_text(unreadable)

    await ha.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ble.writes == []
    menu = await ha.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] is FlowResultType.ABORT
    assert menu["reason"] == "not_loaded"
    if unreadable is None:
        path.rmdir()
    else:
        assert path.read_text() == unreadable
    backup.replace(path)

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


async def test_co2_add_row_during_unload_registers_it_only_on_next_setup(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Persist an in-flight addition without adding entities to unloaded platforms."""
    proxy.advertise(CO2, "DYCO2-test", ScriptedResponder())
    entry = await _add_device(ha, CO2)
    first = _entity(ha, entry, "switch", "co2_schedule")
    flow_id = await _co2_options_form(ha, entry, "co2_add_schedule")
    await ha.async_block_till_done()
    unloaded = asyncio.Event()

    @callback
    def track_unload(event) -> None:
        state = event.data["new_state"]
        if state is None or state.state == "unavailable":
            unloaded.set()

    # Each HA test owns its event loop, which shuts down this executor.
    executor = _PauseFirstExecutorJob()
    ha.loop.set_default_executor(executor)
    unsubscribe = async_track_state_change_event(ha, first, track_unload)
    async with asyncio.TaskGroup() as tasks:
        add = tasks.create_task(
            ha.config_entries.options.async_configure(flow_id, {"start": "19:00:00", "end": "21:00:00"})
        )
        try:
            await asyncio.wait_for(executor.submitted.wait(), timeout=2)
            unload = tasks.create_task(ha.config_entries.async_unload(entry.entry_id))
            await asyncio.wait_for(unloaded.wait(), timeout=2)
        finally:
            executor.release.set()
            unsubscribe()
    assert add.result()["type"] is FlowResultType.CREATE_ENTRY
    assert unload.result()
    await ha.async_block_till_done()
    assert er.async_get(ha).async_get_entity_id("switch", DOMAIN, f"{entry.unique_id}_co2_schedule_2") is None

    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(_entity(ha, entry, "switch", "co2_schedule_2"), "off")
    assert ha.states.is_state(_entity(ha, entry, "time", "co2_start_2"), "19:00:00")


async def test_co2_failed_clock_write_preserves_enabled_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A failure before reset preserves the previously saved window for recovery."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    start = _entity(ha, entry, "time", "co2_start")
    end = _entity(ha, entry, "time", "co2_end")
    await _call(ha, "time", "set_value", entity_id=start, time="12:30:00")
    await _call(ha, "time", "set_value", entity_id=end, time="19:00:00")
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
    assert ha.states.is_state(start, "12:30:00")
    assert ha.states.is_state(end, "19:00:00")
    assert _payloads(ble, 5) == []
    assert _payloads(ble, 22) == []

    failing = False
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.is_state(switch, "on")
    assert ha.states.is_state(start, "12:30:00")
    assert ha.states.is_state(end, "19:00:00")
    assert len(_payloads(ble, 9)) == 1
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["0c 1e 64", "13 00 00"]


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
    await _call(ha, DOMAIN, "set_container_remaining", entry_id=entry.entry_id, pump=1, ml=120)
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


@pytest.mark.parametrize("name", ["DYDOSE-test", "DYTDOS-test"])
async def test_estimated_schedule_respects_legacy_inhibit(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime, name: str
) -> None:
    """Only legacy estimates honor the daily-write latch, including after reload and slot edits."""
    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(PUMP, name, ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    target = {"entry_id": entry.entry_id, "channel": 1}
    points = [{"start": "00:00", "ml": 1}, {"start": "20:00", "ml": 2}]
    await _call(
        ha, DOMAIN, "set_dosing_schedule", **target, mode="timer", points=points, daily_ml=3, first_setting=False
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

    await _call(ha, DOMAIN, "set_channel_active", **target, first_setting=True)
    assert releases() == [(today_evening, 3), (rollover, 1), (tomorrow_evening, 3)]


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
    await _call(ha, DOMAIN, "set_channel_active", entry_id=entry.entry_id, channel=1, first_setting=True)
    data = ha.data[DOMAIN][entry.entry_id]
    assert [dose.volume_ml for dose in scheduled_doses(data, since, dt_util.now())] == [3]


def _pump_store(hass: HomeAssistant, key: str) -> Store:
    """Open one pump storage record for a restart snapshot."""
    return Store(hass, 1, f"chihiros_dosing_{key}_{PUMP.lower().replace(':', '_')}")


def _midnight_program(volume_ml: float, frequency: int = 127, *, active: bool = True) -> dict:
    """Build an accepted single-dose program at midnight."""
    return {
        "active": active,
        "mode": "single",
        "frequency": frequency,
        "dose_per_day_ml": volume_ml,
        "points": [{"start_hour": 0, "start_minute": 0, "volume_ml": volume_ml}],
    }


@pytest.mark.parametrize("name", ["DYDOSE-test", "DYTDOS-test"])
async def test_upgrade_with_undated_daily_write(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime, name: str
) -> None:
    """Only legacy pumps may still be inhibited through the next midnight slot."""
    from custom_components.chihiros.dose_estimate import scheduled_doses

    proxy.advertise(PUMP, name, ScriptedResponder())
    record = _midnight_program(1)
    record.update(first_setting=False, monday_first_settings_written=True, mode="timer")
    record["points"].append({"start_hour": 20, "start_minute": 0, "volume_ml": 2})
    await _pump_store(ha, "programming").async_save({"channels": {"0": record}})
    entry = await _add_device(ha, PUMP, pump_count=2)
    assert await ha.config_entries.async_reload(entry.entry_id)
    tomorrow = local_midnight + timedelta(days=1)
    end = tomorrow + timedelta(hours=20)
    doses = scheduled_doses(ha.data[DOMAIN][entry.entry_id], local_midnight, end)
    expected = [end] if name == "DYDOSE-test" else [local_midnight + timedelta(hours=20), tomorrow, end]
    assert [dose.at for dose in doses] == expected


@pytest.mark.parametrize("name,legacy", [("DYDOSE-test", True), ("DYTDOS-test", False)])
async def test_saved_schedule_estimates_use_pump_profile(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime, name: str, legacy: bool
) -> None:
    """Historical and current programs use the device's actual schedule arithmetic after reload."""
    from custom_components.chihiros.dose_estimate import planned_daily_ml, scheduled_doses

    proxy.advertise(PUMP, name, ScriptedResponder())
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
    await _pump_store(ha, "programming").async_save(
        {
            "channels": {"0": current},
            "schedule_started": {"0": change.timestamp()},
            "schedule_history": [[0, start.timestamp(), change.timestamp(), record]],
        }
    )
    await _pump_store(ha, "containers").async_save(
        {"channels": [{"size_ml": 100, "filled_ml": 100, "refilled": start.isoformat()}]}
    )
    entry = await _add_device(ha, PUMP, pump_count=2)
    assert await ha.config_entries.async_reload(entry.entry_id)
    data = ha.data[DOMAIN][entry.entry_id]
    doses = list(scheduled_doses(data, start, change + timedelta(minutes=6)))
    assert [dose.at for dose in doses] == [
        local_midnight + timedelta(minutes=minute)
        for minute in ([0, 15, 30, 40, 65] if legacy else [0, 10, 20, 40, 65])
    ]
    assert [dose.volume_ml for dose in doses] == pytest.approx([1.2] * 4 + [0.2] if legacy else [5.19 / 4] * 4 + [0.22])
    assert planned_daily_ml(record, legacy) == pytest.approx(4.8 if legacy else 5.19)
    assert planned_daily_ml(current, legacy) == pytest.approx(4.8 if legacy else 5.28)
    days = _entity(ha, entry, "sensor", "dosing_pump_1_container_days_left")
    assert float(ha.states.get(days).state) == pytest.approx(20.8 if legacy else 18.9)
    card = importlib.import_module(f"custom_components.{DOMAIN}.frontend")
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    assert card.device_entities(ha, er.async_get(ha).async_get(schedule).device_id)["legacy_pump"] is legacy


@pytest.mark.parametrize(
    "mode,points,daily,expected",
    [
        ("single", [{"start_hour": 8, "start_minute": 0, "volume_ml": 1.99}], 3.19, 3.1),
        ("timer", [{"start_hour": 8, "start_minute": 0, "volume_ml": 1.99}], 3.19, 1.9),
    ],
)
def test_legacy_planned_volume_uses_wire_tenths(mode: str, points: list[dict], daily: float, expected: float) -> None:
    """Single uses daily volume; timer uses the slot volume, both at wire precision."""
    from custom_components.chihiros.dose_estimate import planned_daily_ml

    record = {"active": True, "frequency": 127, "mode": mode, "points": points, "dose_per_day_ml": daily}
    assert planned_daily_ml(record, True) == pytest.approx(expected)
    assert planned_daily_ml(record, False) == pytest.approx(1.99)


async def test_legacy_paused_editor_rejects_duplicate_expanded_minutes(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Reject duplicate free slots before writing a paused draft, but allow interleaving."""
    pump = ScriptedResponder()
    proxy.advertise(PUMP, "DYDOSE-test", pump)
    entry = await _add_device(ha, PUMP, pump_count=2)
    schedule_type = _entity(ha, entry, "select", "dosing_pump_1_schedule_type")
    daily_dose = _entity(ha, entry, "number", "dosing_pump_1_daily_dose")
    await _call(ha, "select", "select_option", entity_id=schedule_type, option="free")
    await _call(ha, "number", "set_value", entity_id=daily_dose, value=4)
    for index, start, end in ((1, "08:00:00", "09:00:00"), (2, "08:30:00", "09:30:00")):
        for part, value in (("start", start), ("end", end)):
            entity = _entity(ha, entry, "time", f"dosing_pump_1_window_{index}_{part}")
            await _call(ha, "time", "set_value", entity_id=entity, time=value)
        entity = _entity(ha, entry, "number", f"dosing_pump_1_window_{index}_count")
        await _call(ha, "number", "set_value", entity_id=entity, value=3)
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    before = list(pump.writes)
    with pytest.raises(HomeAssistantError, match="distinct dose minutes"):
        await _call(ha, "button", "press", entity_id=save)
    assert pump.writes == before
    entity = _entity(ha, entry, "time", "dosing_pump_1_window_2_start")
    await _call(ha, "time", "set_value", entity_id=entity, time="08:32:00")
    await _call(ha, "button", "press", entity_id=save)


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


@pytest.mark.parametrize(("estimated_ul", "expected"), [(0, "97.5"), (4000, "96.0")])
async def test_migrate_split_container_before_catch_up(
    ha: HomeAssistant, proxy: PeripheralProxy, local_midnight: datetime, estimated_ul: int, expected: str
) -> None:
    """Preserve post-refill consumption once, even if the old refill write preceded the totals write."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    since = local_midnight - timedelta(hours=2)
    await _pump_store(ha, "programming").async_save(
        {"channels": {"0": _midnight_program(2.5)}, "schedule_started": {"0": since.timestamp()}}
    )
    await _pump_store(ha, "daily_totals").async_save(
        {"estimated_until": since.isoformat(), "container_estimated_ul": [estimated_ul]}
    )
    await _pump_store(ha, "containers").async_save(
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
    entry = await _add_device(ha, PUMP, pump_count=2)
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
                "1": _midnight_program(3.0, frequency, active=False),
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


async def test_card_is_served_and_finds_each_devices_entities(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The integration serves the card and tells it the kind of device and which entity plays which part."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    pump = await _add_device(ha, PUMP, pump_count=2)
    heater = await _add_device(ha, HEATER)
    card = importlib.import_module(f"custom_components.{DOMAIN}.frontend")
    registry = er.async_get(ha)
    schedule = _entity(ha, pump, "switch", "dosing_pump_1_schedule")

    layout = card.device_entities(ha, registry.async_get(schedule).device_id)
    assert layout["kind"] == "pump"
    assert layout["legacy_pump"] is False
    assert [channel["channel"] for channel in layout["channels"]] == [1, 2]
    assert layout["channels"][0]["entities"]["schedule"] == schedule
    assert layout["channels"][1]["entities"]["dosed_today"] == _entity(
        ha, pump, "sensor", "dosing_pump_2_dosing_daily_ul"
    )
    assert layout["channels"][1]["entities"]["timer_4_ml"] == _entity(ha, pump, "number", "dosing_pump_2_timer_4_ml")
    assert layout["channels"][0]["entities"]["schedule_save"] == _entity(
        ha, pump, "button", "dosing_pump_1_schedule_save"
    )
    day_options = layout["day_options"]
    days = _entity(ha, pump, "select", "dosing_pump_1_schedule_days")
    assert day_options[0] is None
    assert set(day_options[1:]) == set(ha.states.get(days).attributes["options"])
    assert [day_options[mask] for mask in (1, 9, 21, 31, 96, 127)] == [
        "monday",
        "monday_thursday",
        "mon_wed_fri",
        "weekdays",
        "weekend",
        "everyday",
    ]

    heater_mode = _entity(ha, heater, "select", "heater_mode")
    layout = card.device_entities(ha, registry.async_get(heater_mode).device_id)
    assert layout["kind"] == "heater"
    assert layout["parts"]["heater_mode"] == heater_mode
    assert layout["parts"]["heater_schedule_save"] == _entity(ha, heater, "button", "heater_schedule_save")
    assert layout["parts"]["heater_scene_5_temperature"] == _entity(ha, heater, "number", "heater_scene_5_temperature")
    assert card.device_entities(ha, "not-a-device") is None

    proxy.advertise(STIRRER, "DYMIXR-test", ScriptedResponder())
    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    stir_switch = _entity(ha, stirrer, "switch", "stir_channel_2")
    layout = card.device_entities(ha, registry.async_get(stir_switch).device_id)
    assert layout["kind"] == "stirrer"
    assert [channel["entities"]["switch"] for channel in layout["channels"]][1] == stir_switch
    assert layout["channels"][0]["entities"]["speed"] == _entity(ha, stirrer, "number", "stir_channel_1_speed")

    proxy.advertise(LIGHT, "DYWPRO60-test", ScriptedResponder())
    light = await _add_device(ha, LIGHT)
    auto = _entity(ha, light, "switch", "auto_mode")
    layout = card.device_entities(ha, registry.async_get(auto).device_id)
    assert layout["kind"] == "light"
    assert layout["lights"] == [_entity(ha, light, "light", "rgbw")]
    assert layout["parts"]["auto_mode"] == auto
    assert layout["parts"]["light_schedule_apply"] == _entity(ha, light, "button", "light_schedule_apply")
    assert layout["scene_channels"] == ["red", "green", "blue", "white"]
    assert layout["supports_weekdays"] is True
    assert layout["parts"]["light_temporary_light"] == _entity(ha, light, "switch", "light_temporary_light")

    proxy.advertise(CO2, "DYPCO2-test", ScriptedResponder())
    co2 = await _add_device(ha, CO2)
    await _add_co2_window(ha, co2, "13:00:00", "14:00:00")
    second = _entity(ha, co2, "switch", "co2_schedule_2")
    layout = card.device_entities(ha, registry.async_get(second).device_id)
    assert layout["kind"] == "co2"
    assert layout["parts"]["co2_schedule_2"] == second
    assert layout["parts"]["co2_start_2"] == _entity(ha, co2, "time", "co2_start_2")

    url = f"http://127.0.0.1:{ha.http.server_port}/{DOMAIN}_static/chihiros-card.js"
    session = async_get_clientsession(ha)
    async with session.get(url) as response:
        assert response.status == 200
        assert response.content_type in {"application/javascript", "text/javascript"}
        assert response.headers["Cache-Control"] == "no-cache"
        etag = response.headers["ETag"]
    async with session.get(url, headers={"If-None-Match": etag}) as response:
        assert response.status == 304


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
    original = _payloads(ble, 7)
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
    assert _payloads(ble, 7)[-4:] == original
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
    await _call(ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "light_brightness"), value=5)
    await _call(ha, "switch", "turn_on", entity_id=acclim)
    assert _payloads(ble, 25)[-2].startswith("08 0f 13 1e 0f 40 14 0a 00 0f")
    assert ha.states.get(sent).attributes["periods"][1]["brightness"] == 25
    apply = _entity(ha, entry, "button", "light_schedule_apply")
    assert ha.states.get(apply).attributes["saved_periods"][1]["brightness"] == 100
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
    assert ha.states.get(apply).attributes["saved_periods"][1]["brightness"] == 25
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


@pytest.mark.parametrize("baseline", [2, 80])
async def test_acclimatization_catches_up_when_write_crosses_midnight(
    ha: HomeAssistant, proxy: PeripheralProxy, baseline: int
) -> None:
    """A date change during a write applies the current step without waiting another day."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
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
    pause = proxy.pause_write(LIGHT, 25)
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


async def test_light_scene_draft_only_writes_on_explicit_replace(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Auto runs stored scenes, and a draft never overwrites a scene or custom curve."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "white")
    mode = _entity(ha, entry, "switch", "auto_mode")
    schedule_sensor = _entity(ha, entry, "sensor", "schedule_points")
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    on_time = _entity(ha, entry, "time", "light_on_time")
    off_time = _entity(ha, entry, "time", "light_off_time")
    brightness = _entity(ha, entry, "number", "light_brightness")
    ramp = _entity(ha, entry, "number", "light_ramp_minutes")
    replace = _entity(ha, entry, "button", "light_schedule_apply")

    await _call(ha, "switch", "turn_on", entity_id=mode)
    assert ha.states.is_state(mode, "on")
    assert _schedule_payloads(ble) == []
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="different start and end times"):
        await _call(ha, "button", "press", entity_id=replace)
    assert ble.writes == before

    await _call(ha, "time", "set_value", entity_id=on_time, time="12:00:00")
    await _call(ha, "time", "set_value", entity_id=off_time, time="19:00:00")
    await _call(ha, "number", "set_value", entity_id=brightness, value=80)
    await _call(ha, "number", "set_value", entity_id=ramp, value=30)
    assert ble.writes == before
    assert ha.states.is_state(schedule_sensor, "unknown")
    assert ha.states.is_state(sent, "unknown")

    await _call(ha, "button", "press", entity_id=replace)
    assert _schedule_payloads(ble) == ["0c 00 13 00 1e 7f 50"]
    assert ha.states.is_state(mode, "on")
    assert ha.states.is_state(schedule_sensor, "unknown")
    assert ha.states.get(sent).attributes["periods"] == [
        {"start": "12:00", "end": "19:00", "ramp_up_minutes": 30, "weekdays": ["everyday"], "brightness": 80}
    ]

    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:00", "end": "17:00", "brightness": 75}],
    )
    assert ha.states.get(sent).attributes["periods"][0]["start"] == "08:00"
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    last_sent = ha.states.get(sent)
    assert last_sent.attributes["operation"] == "set_auto_curve"
    assert last_sent.attributes["curve"] == {"0": [[480, 50]]}
    await _call(ha, "time", "set_value", entity_id=on_time, time="11:00:00")
    ble.writes.clear()
    await _call(ha, "light", "turn_on", entity_id=light, brightness=128)
    assert ha.states.is_state(mode, "off")
    await _call(ha, "switch", "turn_on", entity_id=mode)
    assert ha.states.is_state(mode, "on")
    assert _schedule_payloads(ble) == []
    assert _payloads(ble, 6) == ["00 08 00 32"]  # This Lite profile replays only the accepted curve.

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(mode, "on")
    assert ha.states.is_state(on_time, "11:00:00")
    assert ha.states.is_state(sent, last_sent.state)
    assert ha.states.get(sent).attributes["curve"] == {"0": [[480, 50]]}
    assert ha.states.is_state(schedule_sensor, "unknown")
    assert _schedule_payloads(ble) == []
    assert _payloads(ble, 6) == []
    assert ha.states.get(replace).attributes["saved_kind"] == "curve"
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


async def test_light_draft_baselines_survive_program_switches_and_reload(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Each editor tracks its own saved draft even while the other program is active."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    scene = _entity(ha, entry, "button", "light_schedule_apply")
    curve = _entity(ha, entry, "button", "light_curve_apply")
    selector = {"entry_id": entry.entry_id}
    period = {
        "start": "08:00",
        "end": "20:00",
        "ramp_up_minutes": 0,
        "brightness": 70,
        "weekdays": ["everyday"],
    }
    points = {"0": [[480, 70], [1200, 0]]}
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[period])
    await _call(ha, "button", "press", entity_id=scene)
    await _call(ha, DOMAIN, "update_light_curve_draft", **selector, curve=points)
    await _call(ha, "button", "press", entity_id=curve)
    assert ha.states.get(scene).attributes["schedule_dirty"] is False
    assert ha.states.get(curve).attributes["curve_dirty"] is False

    changed_period = {**period, "start": "09:00"}
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[changed_period])
    assert ha.states.get(scene).attributes["schedule_dirty"] is True
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(scene).attributes["schedule_dirty"] is True
    assert ha.states.get(curve).attributes["curve_dirty"] is False
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[period])
    assert ha.states.get(scene).attributes["schedule_dirty"] is False

    await _call(ha, "button", "press", entity_id=scene)
    assert ha.states.get(curve).attributes["curve_dirty"] is False
    changed_points = {"0": [[480, 60], [1200, 0]]}
    await _call(ha, DOMAIN, "update_light_curve_draft", **selector, curve=changed_points)
    assert ha.states.get(curve).attributes["curve_dirty"] is True
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(curve).attributes["curve_dirty"] is True
    await _call(ha, DOMAIN, "update_light_curve_draft", **selector, curve=points)
    assert ha.states.get(curve).attributes["curve_dirty"] is False


@pytest.mark.parametrize("active,changed", [("curve", True), ("curve", False), ("scene", True), ("scene", False)])
async def test_light_legacy_inactive_draft_baseline(
    ha: HomeAssistant, proxy: PeripheralProxy, active: str, changed: bool
) -> None:
    """Legacy inactive drafts are not mistaken for previously applied programs."""
    default = {"start": "00:00", "end": "00:00", "ramp_up_minutes": 0, "weekdays": ["everyday"], "brightness": 100}
    scene = {**default, "start": "08:00", "end": "20:00", "brightness": 70}
    curve = {"0": [[480, 70], [1200, 0]]}
    record = {
        "saved_kind": active,
        "managed_periods": [scene] if active == "scene" else None,
        "draft_periods": [scene] if active == "scene" or changed else [default],
        "draft_curve": curve if active == "curve" or changed else {},
    }
    if active == "curve":
        record["last_sent"] = {
            "sent_at": dt_util.utcnow().isoformat(),
            "attributes": {"operation": "set_auto_curve", "curve": curve},
        }
    key = f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"
    await Store(ha, 1, key).async_save(record)
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    scene_apply = _entity(ha, entry, "button", "light_schedule_apply")
    curve_apply = _entity(ha, entry, "button", "light_curve_apply")
    assert ha.states.get(scene_apply).attributes["schedule_dirty"] is (changed and active == "curve")
    assert ha.states.get(curve_apply).attributes["curve_dirty"] is (changed and active == "scene")
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(scene_apply).attributes["schedule_dirty"] is (changed and active == "curve")
    assert ha.states.get(curve_apply).attributes["curve_dirty"] is (changed and active == "scene")


@pytest.mark.parametrize("saved_kind", ["unknown", "curve"])
async def test_light_blank_scene_dict_brightness_not_dirty(
    ha: HomeAssistant, proxy: PeripheralProxy, saved_kind: str
) -> None:
    """A multi-channel blank draft equals the default blank scene when no scene is saved."""
    blank_dict = {
        "start": "00:00",
        "end": "00:00",
        "ramp_up_minutes": 0,
        "weekdays": ["everyday"],
        "brightness": {"red": 100, "green": 100, "blue": 100, "white": 100},
    }
    record: dict[str, object] = {
        "saved_kind": saved_kind,
        "managed_periods": None,
        "scene_baseline": [blank_dict],
        "draft_periods": [blank_dict],
        "draft_curve": {},
        "curve_baseline": {},
    }
    if saved_kind == "curve":
        curve = {"0": [[480, 70], [1200, 0]]}
        record["draft_curve"] = curve
        record["curve_baseline"] = curve
        record["last_sent"] = {
            "sent_at": dt_util.utcnow().isoformat(),
            "attributes": {"operation": "set_auto_curve", "curve": curve},
        }
    key = f"chihiros_light_controls_{FAN.lower().replace(':', '_')}"
    await Store(ha, 1, key).async_save(record)
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    scene_apply = _entity(ha, entry, "button", "light_schedule_apply")
    attrs = ha.states.get(scene_apply).attributes
    assert attrs["draft_baseline_periods"] is None
    assert attrs["schedule_dirty"] is False

    await _call(ha, DOMAIN, "update_light_draft", entry_id=entry.entry_id, periods=[{**blank_dict, "end": "22:00"}])
    assert ha.states.get(scene_apply).attributes["schedule_dirty"] is True
    await _call(ha, DOMAIN, "update_light_draft", entry_id=entry.entry_id, periods=[blank_dict])
    assert ha.states.get(scene_apply).attributes["schedule_dirty"] is False


async def test_light_discard_unsaved_curve_draft_clears_dirty(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Clearing an unsaved curve draft with no baseline clears curve_dirty."""
    ble = ScriptedResponder()
    proxy.advertise(FAN, "DYVVD3-test", ble)
    entry = await _add_device(ha, FAN)
    curve_apply = _entity(ha, entry, "button", "light_curve_apply")
    curve_restore = _entity(ha, entry, "button", "light_curve_restore")
    assert ha.states.get(curve_apply).attributes["curve_dirty"] is False
    assert ha.states.is_state(curve_restore, "unavailable")

    await _call(ha, DOMAIN, "update_light_curve_draft", entry_id=entry.entry_id, curve={"0": [[480, 60]]})
    assert ha.states.get(curve_apply).attributes["curve_dirty"] is True
    assert ha.states.is_state(curve_restore, "unavailable")

    await _call(ha, DOMAIN, "update_light_curve_draft", entry_id=entry.entry_id, curve={})
    assert ha.states.get(curve_apply).attributes["curve_dirty"] is False


async def test_light_interrupted_acclimatization_keeps_scene_draft_baseline(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """The preview follows the reduced program while the editor retains its original baseline."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    scene = _entity(ha, entry, "button", "light_schedule_apply")
    acclim = _entity(ha, entry, "switch", "light_acclimatization")
    auto = _entity(ha, entry, "switch", "auto_mode")
    selector = {"entry_id": entry.entry_id}
    period = {
        "start": "08:00",
        "end": "20:00",
        "ramp_up_minutes": 0,
        "brightness": 80,
        "weekdays": ["everyday"],
    }
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[period])
    await _call(ha, "button", "press", entity_id=scene)
    await _call(ha, "switch", "turn_on", entity_id=acclim)
    await _call(ha, "switch", "turn_off", entity_id=auto)
    attrs = ha.states.get(scene).attributes
    assert attrs["saved_periods"][0]["brightness"] == 40
    assert attrs["draft_baseline_periods"] == [period]
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[{**period, "brightness": 60}])
    assert ha.states.get(scene).attributes["schedule_dirty"] is True
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[period])
    attrs = ha.states.get(scene).attributes
    assert attrs["schedule_dirty"] is False
    assert attrs["saved_periods"][0]["brightness"] == 40


async def test_light_weekday_draft_preserves_channels_and_saved_program(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Drafts survive reload; only a validated replacement touches the lamp."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    apply = _entity(ha, entry, "button", "light_schedule_apply")
    primary = _entity(ha, entry, "number", "light_brightness")
    selector = {"device_id": er.async_get(ha).async_get(apply).device_id}
    levels = {"red": 80, "green": 45, "blue": 25, "white": 60}
    morning = {"start": "08:00", "end": "10:00", "ramp_up_minutes": 60, "brightness": levels, "weekdays": ["monday"]}
    evening = {"start": "20:00", "end": "00:00", "ramp_up_minutes": 15, "brightness": 55, "weekdays": ["sunday"]}
    assert ha.states.get(apply).attributes["saved_kind"] == "unknown"
    ble.writes.clear()
    await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[morning, evening])
    assert not ble.writes
    assert float(ha.states.get(primary).state) == 60
    assert ha.states.get(apply).attributes["schedule_dirty"] is True
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(apply).attributes["draft_periods"] == [morning, evening]
    await _call(ha, "button", "press", entity_id=apply)
    assert [payload[:29] for payload in _payloads(ble, 25)] == [
        "08 00 0a 00 3c 40 50 2d 19 3c",
        "14 00 17 3b 0f 01 ff ff ff 37",
    ]
    assert ha.states.get(apply).attributes["schedule_dirty"] is False
    await _call(ha, "number", "set_value", entity_id=primary, value=75)
    assert ha.states.get(apply).attributes["draft_periods"][0]["brightness"] == {**levels, "white": 75}
    assert ha.states.get(apply).attributes["saved_periods"] == [morning, evening]
    assert ha.states.get(apply).attributes["schedule_dirty"] is True
    ble.writes.clear()
    for changes, error in (
        ({"ramp_up_minutes": 61}, "ramp"),
        ({"weekdays": []}, "at least one weekday"),
        ({"weekdays": ["sunday"]}, "only one schedule period"),
        ({"start": "22:00"}, "before end"),
        ({"start": "00:00", "end": "00:00"}, "different start"),
        ({"start": "23:59", "end": "00:00"}, "before end"),
    ):
        await _call(ha, DOMAIN, "update_light_draft", **selector, periods=[{**morning, **changes}, evening])
        with pytest.raises(HomeAssistantError, match=error):
            await _call(ha, "button", "press", entity_id=apply)
    assert not ble.writes
    assert ha.states.get(apply).attributes["saved_periods"] == [morning, evening]
    await _call(ha, DOMAIN, "reset_schedule", **selector)
    assert ha.states.get(apply).attributes["saved_periods"] == []
    ble.expect(165, 25, fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to replace"):
        await _call(ha, DOMAIN, "set_schedule", **selector, periods=[morning])
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(apply).attributes["saved_kind"] == "partial"
    assert ha.states.get(apply).attributes["saved_periods"] is None


async def test_fake_light_schedule_and_overrides_follow_local_clock(ha: HomeAssistant) -> None:
    """The simulator follows weekdays, ramps, manual levels and curve interpolation."""
    from custom_components.chihiros.fake import create_fake_device
    from custom_components.chihiros.vendor.chihiros_led_control.devices.led import LedSchedule
    from custom_components.chihiros.vendor.chihiros_led_control.weekday_encoding import WeekdaySelect

    lamp = create_fake_device("FA:CE:C0:00:00:02")
    monday = datetime(2026, 1, 5, 8)
    sunset = monday.replace(hour=20)
    await lamp.replace_settings([LedSchedule(monday, sunset, {"red": 80, "white": 60}, 60, [WeekdaySelect.monday])])
    for minute, red in ((0, 0), (30, 40), (60, 80), (690, 40), (720, 0), (1500, 0)):
        lamp.async_advance_minute(monday + timedelta(minutes=minute))
        assert lamp.simulated_levels["red"] == red
    lamp.async_advance_minute(monday.replace(hour=10))
    assert lamp.simulated_levels == {"red": 80, "green": 0, "blue": 0, "white": 60}
    assert [(p.hour, p.minute) for p in lamp.last_schedule_snapshot_notification.points] == [
        (8, 0),
        (9, 0),
        (19, 0),
        (20, 0),
    ]
    await lamp.set_brightness({"red": 25})
    lamp.async_advance_minute(monday)
    assert lamp.simulated_levels["red"] == 25
    await lamp.set_auto_curve([(0, 480, 20), (0, 600, 80)])
    lamp.async_advance_minute(monday.replace(hour=9))
    assert lamp.simulated_levels["red"] == 50
    await lamp.reset_settings()
    assert not any(lamp.simulated_levels.values())
    assert lamp.last_schedule_snapshot_notification.points == ()


async def test_hidden_pump_container_and_draft_survive_count_changes(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reducing the visible channel count must not erase hidden channel data."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=4)
    liquid = _entity(ha, entry, "text", "dosing_pump_4_liquid")
    size = _entity(ha, entry, "number", "dosing_pump_4_container_size")
    remaining = _entity(ha, entry, "number", "dosing_pump_4_container_remaining")
    daily = _entity(ha, entry, "number", "dosing_pump_4_daily_dose")
    await _call(ha, "text", "set_value", entity_id=liquid, value="Iron")
    await _call(ha, "number", "set_value", entity_id=size, value=500)
    await _call(ha, "number", "set_value", entity_id=remaining, value=120)
    await _call(ha, "number", "set_value", entity_id=daily, value=3.5)

    ha.config_entries.async_update_entry(entry, options={"pump_count": 2})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_container_remaining", entry_id=entry.entry_id, pump=1, ml=20)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()

    ha.config_entries.async_update_entry(entry, options={"pump_count": 4})
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    liquid = _entity(ha, entry, "text", "dosing_pump_4_liquid")
    size = _entity(ha, entry, "number", "dosing_pump_4_container_size")
    remaining = _entity(ha, entry, "number", "dosing_pump_4_container_remaining")
    daily = _entity(ha, entry, "number", "dosing_pump_4_daily_dose")
    assert ha.states.is_state(liquid, "Iron")
    assert ha.states.is_state(size, "500.0")
    assert ha.states.is_state(remaining, "120.0")
    assert ha.states.is_state(daily, "3.5")


async def test_container_remaining_rejects_fractional_pump_and_sets_valid_size(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Fractional identifiers cannot select a channel; small initial amounts do not invent capacity."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    size = _entity(ha, entry, "number", "dosing_pump_1_container_size")
    with pytest.raises(vol.Invalid, match="whole number"):
        await _call(ha, DOMAIN, "set_container_remaining", entry_id=entry.entry_id, pump=1.5, ml=10)
    assert ha.states.is_state(remaining, "unknown")

    await _call(ha, DOMAIN, "set_container_remaining", entry_id=entry.entry_id, pump=1, ml=0)
    assert ha.states.is_state(remaining, "0.0")
    assert ha.states.is_state(size, "unknown")
    with pytest.raises(HomeAssistantError, match="Set the container size first"):
        await _call(ha, "button", "press", entity_id=_entity(ha, entry, "button", "dosing_pump_1_container_refilled"))
    await _call(ha, DOMAIN, "set_container_remaining", entry_id=entry.entry_id, pump=2, ml=0.5)
    assert ha.states.is_state(_entity(ha, entry, "number", "dosing_pump_2_container_size"), "unknown")
    assert ha.states.is_state(_entity(ha, entry, "number", "dosing_pump_2_container_remaining"), "0.5")


async def test_pump_channel_liquid_name_and_daily_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The liquid name is its own ``Pump N`` entity; the schedule entities program one daily dose."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    liquid = _entity(ha, entry, "text", "dosing_pump_1_liquid")
    remaining = _entity(ha, entry, "number", "dosing_pump_1_container_remaining")
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    schedule_type = _entity(ha, entry, "select", "dosing_pump_1_schedule_type")
    days = _entity(ha, entry, "select", "dosing_pump_1_schedule_days")
    dose_time = _entity(ha, entry, "time", "dosing_pump_1_dose_time")
    daily = _entity(ha, entry, "number", "dosing_pump_1_daily_dose")

    programming = ha.data[DOMAIN][entry.entry_id].dosing_programming

    await _call(ha, "text", "set_value", entity_id=liquid, value="P. Carbo")
    assert ha.states.is_state(liquid, "P. Carbo")
    assert ha.states.get(liquid).attributes["friendly_name"].endswith("Pump 1")
    assert ha.states.get(remaining).attributes["friendly_name"].endswith("Pump 1 container remaining")
    assert ha.states.is_state(schedule, "off")
    assert "assumed_state" not in ha.states.get(schedule).attributes

    assert ha.states.get(_entity(ha, entry, "time", "dosing_pump_1_timer_1_time")) is not None

    # Enabling an unsaved draft must not overwrite an unknown pump program.
    await _call(ha, "time", "set_value", entity_id=dose_time, time="08:30:00")
    await _call(ha, "number", "set_value", entity_id=daily, value=2.5)
    assert 0 not in programming.channels
    writes_before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="Save the pump schedule"):
        await _call(ha, "switch", "turn_on", entity_id=schedule)
    assert ble.writes == writes_before
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    await _call(ha, "button", "press", entity_id=save)
    assert ha.states.is_state(schedule, "off")
    await _call(ha, "switch", "turn_on", entity_id=schedule)
    record = programming.channels[0]
    assert (record["active"], record["mode"], record["dose_per_day_ml"]) == (True, "single", 2.5)
    assert (record["points"][0]["start_hour"], record["points"][0]["start_minute"]) == (8, 30)
    assert ha.states.is_state(schedule, "on")
    assert er.async_get(ha).async_get(schedule).entity_category is None
    assert er.async_get(ha).async_get(schedule_type).entity_category is EntityCategory.CONFIG

    # Changes are drafts, and an invalid draft must never prevent stopping.
    ble.writes.clear()
    await _call(ha, "select", "select_option", entity_id=schedule_type, option="auto")
    await _call(ha, "number", "set_value", entity_id=daily, value=4.7)
    assert not ble.writes
    with pytest.raises(HomeAssistantError, match="at least 4.8"):
        await _call(ha, "button", "press", entity_id=save)
    await _call(ha, "switch", "turn_off", entity_id=schedule)
    assert programming.channels[0]["active"] is False
    await _call(ha, "switch", "turn_on", entity_id=schedule)
    assert programming.channels[0]["mode"] == "single"

    await _call(ha, "number", "set_value", entity_id=daily, value=4.8)
    await _call(ha, "select", "select_option", entity_id=days, option="weekend")
    await _call(ha, "button", "press", entity_id=save)
    assert programming.channels[0]["mode"] == "auto"
    assert programming.channels[0]["dose_per_day_ml"] == 4.8


async def test_existing_pump_program_is_not_replaced_by_draft_edits(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """An accepted service schedule seeds the draft and only Save replaces it."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        address=PUMP,
        channel=1,
        mode="timer",
        points=[{"start": "08:00", "ml": 1.5}, {"start": "20:00", "ml": 2}],
        daily_ml=3.5,
        weekdays=["monday", "thursday"],
    )
    schedule_type = _entity(ha, entry, "select", "dosing_pump_1_schedule_type")
    dose_time = _entity(ha, entry, "time", "dosing_pump_1_dose_time")
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    programming = ha.data[DOMAIN][entry.entry_id].dosing_programming
    assert ha.states.is_state(schedule_type, "timer")
    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=dose_time, time="11:00:00")
    assert not ble.writes
    assert programming.channels[0]["mode"] == "timer"
    await _call(ha, "button", "press", entity_id=save)
    assert not ble.writes  # An unchanged Timer program is not re-sent.
    days = _entity(ha, entry, "select", "dosing_pump_1_schedule_days")
    assert ha.states.is_state(days, "monday_thursday")
    await _call(ha, "select", "select_option", entity_id=days, option="weekdays")
    assert not ble.writes
    await _call(ha, "button", "press", entity_id=save)
    assert ble.writes
    assert programming.channels[0]["mode"] == "timer"
    assert len(programming.channels[0]["points"]) == 2


async def test_service_schedule_with_extra_slots_is_not_truncated(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A service program larger than the editor is retained unless explicitly replaced."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    points = [{"start": f"{hour:02d}:00", "ml": 1.0} for hour in range(5)]
    await _call(ha, DOMAIN, "set_dosing_schedule", address=PUMP, channel=1, mode="timer", points=points, daily_ml=5)
    save = _entity(ha, entry, "button", "dosing_pump_1_schedule_save")
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="cannot be edited"):
        await _call(ha, "button", "press", entity_id=save)
    assert not ble.writes
    assert len(ha.data[DOMAIN][entry.entry_id].dosing_programming.channels[0]["points"]) == 5


def test_pump_schedule_minimum_per_dose() -> None:
    """Tenths arithmetic accepts exact minimums without rounding up a short dose."""
    from custom_components.chihiros.container import PumpScheduleConfig
    from custom_components.chihiros.pump_schedule import schedule_service_data

    config = PumpScheduleConfig(type="auto")
    with pytest.raises(HomeAssistantError, match="4.8"):
        schedule_service_data(config, "09:00", 4.7)
    assert schedule_service_data(config, "09:00", 4.8)["daily_ml"] == 4.8
    config.type = "free"
    config.windows[0][2] = 3
    assert schedule_service_data(config, "09:00", 0.6)["daily_ml"] == 0.6


def test_hacs_json_declares_minimum_home_assistant_version() -> None:
    """HACS metadata prevents installation on unsupported HA cores."""
    import json
    from pathlib import Path

    hacs = json.loads((Path(__file__).resolve().parents[1] / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["homeassistant"] == "2025.11.0"


async def test_container_units_stay_milliliters_under_us_customary(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Container size and remaining stay in mL under US Customary units so ratios match."""
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    ha.config.units = US_CUSTOMARY_SYSTEM
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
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
    days = _entity(ha, entry, "select", "dosing_pump_1_schedule_days")
    assert ha.states.is_state(days, "monday")
    assert ha.states.get(switch).attributes["saved_schedule"]["days"] == "monday"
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
        entry_id=entry.entry_id,
        channel=1,
        mode="free",
        daily_ml=3.0,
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


async def test_redundant_auto_switch_preserves_acclimatization(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Calling switch.turn_on on Auto while acclimatizing keeps the baseline and plan intact."""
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
    assert data.light_schedule.acclimation.active is True
    assert data.light_schedule.managed_periods == managed


async def test_stir_schedule_rejects_more_than_48_points(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """chihiros.set_stir_schedule rejects schedules exceeding the 48-point protocol cap."""
    proxy.advertise(STIRRER, "DYMIXR-test", ScriptedResponder())
    entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    points = [{"start": f"{minute // 60:02d}:{minute % 60:02d}", "minutes": 1} for minute in range(0, 98, 2)]
    with pytest.raises(vol.Invalid):
        await _call(ha, DOMAIN, "set_stir_schedule", entry_id=entry.entry_id, channel=1, points=points)


async def test_add_and_remove_schedule_accept_empty_weekdays_as_everyday(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """add_schedule and remove_schedule treat weekdays: [] as everyday."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(
        ha,
        DOMAIN,
        "add_schedule",
        entry_id=entry.entry_id,
        start="09:00",
        end="17:00",
        brightness=50,
        weekdays=[],
    )
    assert ble.writes
    ble.writes.clear()
    await _call(
        ha,
        DOMAIN,
        "remove_schedule",
        entry_id=entry.entry_id,
        start="09:00",
        end="17:00",
        weekdays=[],
    )
    assert ble.writes


async def test_corrupt_stores_load_without_crashing_and_heater_drafts_stay_available(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Corrupt persisted snapshots degrade cleanly and heater drafts stay editable offline."""
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    await _pump_store(ha, "daily_totals").async_save(
        {
            "totals_ml": ["bad", True, float("nan")],
            "container_estimated_ul": "oops",
            "containers": {"channels": [{"size_ml": True, "consumed_ul": "bad"}]},
        }
    )
    await _pump_store(ha, "programming").async_save(
        {
            "channels": {"bad": {}, "0": "not-a-dict"},
            "schedule_started": {"bad": 1, "0": True},
            "schedule_history": ["bad", [0, 1, 2]],
        }
    )
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    assert pump_entry.state.value == "loaded"

    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    heater_store = Store(ha, 1, f"chihiros_heater_schedule_{HEATER.lower().replace(':', '_')}")
    await heater_store.async_save(
        {"scenes": [{"start": "99:99", "end": "00:00", "temperature": "hot"}], "saved_scenes": [{"bad": 1}]}
    )
    heater_entry = await _add_device(ha, HEATER)
    start = _entity(ha, heater_entry, "time", "heater_scene_1_start")
    temp = _entity(ha, heater_entry, "number", "heater_scene_1_temperature")
    assert ha.states.get(start).state != "unavailable"
    assert ha.states.get(temp).state != "unavailable"


async def test_frontend_keeps_light_kind_when_light_entity_disabled(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Disabling a lamp's light entity does not turn its card into an unsupported device."""
    from custom_components.chihiros import frontend

    proxy.advertise(LIGHT, "DYNC2N-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    light_entity_id = _entity(ha, entry, "light", "white")
    registry = er.async_get(ha)
    device_id = registry.async_get(light_entity_id).device_id
    registry.async_update_entity(light_entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    result = frontend.device_entities(ha, device_id)
    assert result["kind"] == "light"
    assert result["lights"] == []


STANDALONE_FAN = "AA:BB:CC:00:00:15"
APRO_CO2 = "AA:BB:CC:00:00:12"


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

    await _call(ha, "number", "set_value", entity_id=low_id, value=24)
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


@pytest.mark.parametrize(
    ("threshold", "value", "pair"),
    [("low", 24, (24, 26)), ("high", 30, (28, 30)), ("low", 99, (99, 100)), ("high", 1, (0, 1))],
)
async def test_fan_threshold_fills_unset_peer(
    ha: HomeAssistant, proxy: PeripheralProxy, threshold: str, value: int, pair: tuple[int, int]
) -> None:
    """An unset threshold defaults two degrees away when possible and survives reload."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    low = _entity(ha, entry, "number", "fan_low_temp")
    high = _entity(ha, entry, "number", "fan_high_temp")
    assert [ha.states.get(entity).state for entity in (low, high)] == ["unknown", "unknown"]

    await _call(ha, "number", "set_value", entity_id=low if threshold == "low" else high, value=value)
    assert any(frame[5] == 33 and frame[6:8] == bytes(pair) for frame in ble.writes)
    assert [float(ha.states.get(entity).state) for entity in (low, high)] == list(pair)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert [float(ha.states.get(entity).state) for entity in (low, high)] == list(pair)


async def test_fan_threshold_pair_survives_disabled_peer(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """A disabled number cannot lose or overwrite the last accepted threshold pair."""
    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    low = _entity(ha, entry, "number", "fan_low_temp")
    high = _entity(ha, entry, "number", "fan_high_temp")
    await _call(ha, "number", "set_value", entity_id=low, value=24)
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


@pytest.mark.parametrize("restored_high", [None, 28, 34])
async def test_fan_legacy_thresholds_restore_with_disabled_peer(
    ha: HomeAssistant, proxy: PeripheralProxy, restored_high: int | None
) -> None:
    """Migrate legacy thresholds before disabled number entities are constructed."""
    from custom_components.chihiros.standalone_fan import fan_schedule_store

    ble = ScriptedResponder()
    proxy.advertise(STANDALONE_FAN, "DYFAN-test", ble)
    entry = await _add_device(ha, STANDALONE_FAN)
    low = _entity(ha, entry, "number", "fan_low_temp")
    high = _entity(ha, entry, "number", "fan_high_temp")
    fan = _entity(ha, entry, "fan", "fan")
    # Seed the RestoreNumber records written by the old integration, before the pair had its own store.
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
        del record["entity_registry_id"]  # Older HA indexed the entries by entity ID.
    assert await ha.config_entries.async_unload(entry.entry_id)
    er.async_get(ha).async_update_entity(high, disabled_by=er.RegistryEntryDisabler.USER)
    await fan_schedule_store(ha, STANDALONE_FAN).async_save({"mode": "Manual", "periods": []})
    restore = async_get_restore_state(ha)
    await restore.store.async_save(restored)
    await restore.async_load()

    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()
    ble.writes.clear()
    await _call(ha, "fan", "set_preset_mode", entity_id=fan, preset_mode="Auto")
    assert ble.writes[-1][5:8] == bytes((33, 20, restored_high or 28))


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


@pytest.mark.parametrize("intervening_save", [False, True])
async def test_dosing_color_retries_failed_storage_without_sending_again(
    ha: HomeAssistant, proxy: PeripheralProxy, intervening_save: bool
) -> None:
    """A failed save is distinct from a failed pump command, and retry only writes storage."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    schedule = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    path = Path(_pump_store(ha, "programming").path)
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

    # Another programming save can persist the color before the user retries.
    if intervening_save:
        await _call(ha, DOMAIN, "set_volume_alert", entry_id=entry.entry_id, channel=2, enabled=False)
    ble.writes.clear()
    await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=entry.entry_id, channel=1, color=14)
    assert not any(frame[5] == 59 for frame in ble.writes)
    # Once the failed request has been acknowledged, explicit repeats re-send.
    await _call(ha, DOMAIN, "set_dosing_channel_color", entry_id=entry.entry_id, channel=1, color=14)
    assert any(frame[5] == 59 and frame[6:8] == bytes([0, 14]) for frame in ble.writes)
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(schedule).attributes["last_sent_color"] == 14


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

    await _call(ha, DOMAIN, "co2_temporary_override", entry_id=apro.entry_id, minutes=30, on=True)
    assert ha.states.get(sw).attributes["override_on"] is True
    deadline = ha.states.get(sw).attributes["override_until"]
    assert ha.states.is_state(override, "on")
    assert ha.states.get(override).attributes["override_until"] == deadline

    reported = ha.states.get(override).last_reported
    await _call(ha, "homeassistant", "update_entity", entity_id=override)
    assert ha.states.get(override).last_reported > reported
    assert ha.states.get(override).attributes["override_until"] == deadline

    await _replace_co2(ha, apro, [_co2_row(1, "09:00", "17:00", False)], [])
    assert ha.states.get(sw) is None
    assert ha.states.get(override).attributes["override_until"] == deadline

    assert await ha.config_entries.async_reload(apro.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(override, "on")
    assert ha.states.get(override).attributes["override_until"] == deadline
    assert ha.states.get(override).attributes["override_on"] is True

    await _call(ha, DOMAIN, "co2_cancel_override", entry_id=apro.entry_id)
    assert ha.states.is_state(override, "inactive")
    assert "override_until" not in ha.states.get(override).attributes
    await _call(ha, DOMAIN, "co2_temporary_override", entry_id=apro.entry_id, minutes=15, on=False)
    assert ha.states.is_state(override, "off")
    assert ha.states.get(override).attributes["override_on"] is False

    proxy.advertise(CO2, "DYPCO2-test", ScriptedResponder())
    pro = await _add_device(ha, CO2)
    pro_sw = _entity(ha, pro, "switch", "co2_schedule")
    pro_dev_id = er.async_get(ha).async_get(pro_sw).device_id
    assert frontend.device_entities(ha, pro_dev_id)["supports_override"] is False
    with pytest.raises(HomeAssistantError, match="DYAPRCO2"):
        await _call(ha, DOMAIN, "co2_temporary_override", entry_id=pro.entry_id, minutes=15, on=True)


async def test_stirrer_saved_schedule_and_curve_button_guards(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Stirrer exposes saved_stir_schedule and curve buttons reject invalid direct presses."""
    proxy.advertise(STIRRER, "DYMIXR-test", ScriptedResponder())
    stir_entry = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    stir_sw = _entity(ha, stir_entry, "switch", "stir_channel_1")
    await _call(
        ha,
        DOMAIN,
        "set_stir_schedule",
        entry_id=stir_entry.entry_id,
        channel=1,
        active=True,
        frequency=64,
        points=[{"start": "08:30", "minutes": 5}],
    )
    saved = ha.states.get(stir_sw).attributes["saved_stir_schedule"]
    assert saved == {"active": True, "frequency": 64, "points": [{"start": "08:30", "minutes": 5}]}

    proxy.advertise(LIGHT, "DYRGBV-test", ScriptedResponder())
    light_entry = await _add_device(ha, LIGHT)
    remove = _entity(ha, light_entry, "button", "light_curve_remove")
    restore = _entity(ha, light_entry, "button", "light_curve_restore")
    assert ha.states.is_state(remove, "unavailable")
    assert ha.states.is_state(restore, "unavailable")
    await _call(ha, "button", "press", entity_id=remove)
    await _call(ha, "button", "press", entity_id=restore)


async def test_inactive_curve_restore_uses_baseline_when_scene_is_active(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Curve restore stays available against the saved baseline even after a scene replaces the lamp."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    channel = _entity(ha, entry, "select", "light_curve_channel")
    minute = _entity(ha, entry, "number", "light_curve_minutes")
    restore = _entity(ha, entry, "button", "light_curve_restore")
    apply = _entity(ha, entry, "button", "light_curve_apply")

    baseline = {"0": [[510, 75]], "2": [[1500, 100]]}
    await _call(ha, DOMAIN, "update_light_curve_draft", entry_id=entry.entry_id, curve=baseline)
    await _call(ha, "button", "press", entity_id=apply)
    assert ha.states.get(apply).attributes["saved_kind"] == "curve"
    assert ha.states.get(apply).attributes["curve_dirty"] is False
    assert ha.states.is_state(restore, "unavailable")

    await _call(
        ha,
        DOMAIN,
        "set_schedule",
        entry_id=entry.entry_id,
        periods=[{"start": "08:30", "end": "18:00", "brightness": 80}],
    )
    assert ha.states.get(apply).attributes["saved_kind"] == "scene"
    assert ha.states.get(apply).attributes["saved_curve"] is None

    ble.writes.clear()
    await _call(ha, DOMAIN, "update_light_curve_draft", entry_id=entry.entry_id, curve={"0": [[540, 50]]})
    assert ha.states.get(apply).attributes["curve_dirty"] is True
    assert not ha.states.is_state(restore, "unavailable")

    await _call(ha, "button", "press", entity_id=restore)
    assert ha.states.get(apply).attributes["curve_dirty"] is False
    assert ha.states.is_state(restore, "unavailable")
    assert ha.states.get(channel).attributes["draft_curve"] == baseline
    assert not ble.writes

    # Verify the restored draft does not alias curve_baseline when edited afterwards.
    await _call(ha, "number", "set_value", entity_id=minute, value=540)
    assert ha.states.get(apply).attributes["curve_dirty"] is True
    await _call(ha, "button", "press", entity_id=restore)
    assert ha.states.get(channel).attributes["draft_curve"] == baseline
    assert ha.states.get(apply).attributes["curve_dirty"] is False
    assert not ble.writes


@pytest.mark.parametrize(
    ("raw_colors", "expected_ch1", "expected_ch2"),
    [
        ("invalid", None, None),
        (["0", 14], None, None),
        ({"bad": 1, "-1": 2, "0": True, "1": "14"}, None, None),
        ({"0": 1.5, "1": None}, None, None),
        ({"0": 14, "bad": 1, "1": False, "2": "red", "3": 7.0}, 14, None),
    ],
)
async def test_malformed_dosing_channel_colors_ignored_on_load(
    ha: HomeAssistant,
    proxy: PeripheralProxy,
    raw_colors: object,
    expected_ch1: int | None,
    expected_ch2: int | None,
) -> None:
    """Malformed channel_colors entries in dosing programming storage are safely ignored on load."""
    await _pump_store(ha, "programming").async_save({"channel_colors": raw_colors})
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
    schedule_1 = _entity(ha, entry, "switch", "dosing_pump_1_schedule")
    schedule_2 = _entity(ha, entry, "switch", "dosing_pump_2_schedule")
    assert ha.states.get(schedule_1).attributes["last_sent_color"] == expected_ch1
    assert ha.states.get(schedule_2).attributes["last_sent_color"] == expected_ch2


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
    await _call(ha, DOMAIN, "co2_set_manual", entry_id=entry.entry_id, on=True)
    assert ha.states.is_state(manual, "on")
    assert _co2_frames(ble, 0x27) == [(0x5A, 0x27, [0x64]), (0x5A, 0x27, [0x00]), (0x5A, 0x27, [0x64])]

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(manual, "on")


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
    assert attrs["linked_master"] == LIGHT
    assert attrs["linked_master_name"] == "DYNA2-test"
    assert attrs["linked_delay_minutes"] == -60
    assert attrs["synced_scenes"] == []
    assert attrs["available_lights"] == [{"address": LIGHT, "name": "DYNA2-test"}]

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
    await _call(ha, DOMAIN, "reset_schedule", entry_id=light_entry.entry_id)
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [9, 30, 17, 30, 0x7F, 0xFF])]
    assert ha.states.get(master).attributes["synced_scenes"] == []

    co2_ble.writes.clear()
    await _call(ha, DOMAIN, "set_schedule", entry_id=light_entry.entry_id, periods=[{"start": "09:00", "end": "17:00"}])
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [8, 30, 16, 30, 0x7F, 0x64])]

    co2_ble.writes.clear()
    await _call(ha, "select", "select_option", entity_id=master, option="None")
    assert _co2_frames(co2_ble, 0x26) == [(0xA5, 0x26, [8, 30, 16, 30, 0x7F, 0xFF])]
    assert float(ha.states.get(delay).state) == 0
    assert ha.states.get(master).attributes["linked_master"] is None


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
    assert ha.states.get(master).attributes["linked_master"] == second_light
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


@pytest.mark.parametrize(("brightness", "expected_on", "expected_byte"), [(0, False, 0x00), (50, True, 0x64)])
async def test_dynco2_constant_period_sends_manual_and_leaves_synced_scenes_empty(
    ha: HomeAssistant,
    proxy: PeripheralProxy,
    brightness: int,
    expected_on: bool,
    expected_byte: int,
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

    light_data.light_schedule.saved_kind = "scene"
    light_data.light_schedule.managed_periods = [{"start": "09:00", "end": "09:00", "brightness": brightness}]
    scenes, manual_on = extract_light_scenes(light_data)
    assert len(scenes) == 1
    assert manual_on is expected_on

    assert await async_sync_co2_from_light(co2_entry, co2_data, light_data) is True
    assert _co2_frames(co2_ble, 0x27) == [(0x5A, 0x27, [expected_byte])]
    assert _co2_frames(co2_ble, 0x26) == []
    assert co2_data.co2_schedule.synced_scenes == []

    # Subsequent sync with a normal period and unlink must succeed without ValueError.
    co2_ble.writes.clear()
    await _call(ha, "select", "select_option", entity_id=master, option="DYNA2-test")
    assert _co2_frames(co2_ble, 0x27) == [(0x5A, 0x27, [expected_byte])]
    assert co2_data.co2_schedule.synced_scenes == []
    await _call(ha, "select", "select_option", entity_id=master, option="None")
    assert ha.states.get(master).attributes["linked_master"] is None
