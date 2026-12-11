"""Home Assistant journeys through config flows, services, and published state."""

from __future__ import annotations

import asyncio
import datetime
import importlib
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

from bleak.exc import BleakError  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.bootstrap import async_load_base_functionality  # noqa: E402
from homeassistant.components.bluetooth import async_register_scanner  # noqa: E402
from homeassistant.components.repairs import repairs_flow_manager  # noqa: E402
from homeassistant.config_entries import SOURCE_USER, ConfigEntries, ConfigEntry, ConfigEntryState  # noqa: E402
from homeassistant.const import CONF_ADDRESS, SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET  # noqa: E402
from homeassistant.core import HomeAssistant, State  # noqa: E402
from homeassistant.core_config import async_process_ha_core_config  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers import issue_registry as ir  # noqa: E402
from homeassistant.helpers import restore_state  # noqa: E402
from homeassistant.helpers.aiohttp_client import async_get_clientsession  # noqa: E402
from homeassistant.helpers.entity import EntityCategory  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.helpers.sun import get_astral_event_date  # noqa: E402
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


async def _choose_type(hass: HomeAssistant, entry: ConfigEntry, schedule_type: str, option: str) -> None:
    """Choose a pump schedule type."""
    await _call(hass, "select", "select_option", entity_id=schedule_type, option=option)


async def _call(hass: HomeAssistant, domain: str, service: str, **data: object) -> None:
    await hass.services.async_call(domain, service, data, blocking=True)
    await hass.async_block_till_done()


def _payloads(ble: ScriptedResponder, mode: int) -> list[str]:
    return [frame[6:-1].hex(" ") for frame in ble.writes if frame[5] == mode]


def _pump(proxy: PeripheralProxy) -> ScriptedResponder:
    ble = ScriptedResponder()
    ble.expect(165, 4, [4], respond=[bytes.fromhex("5b 10 10 00 01 1e 00 14 00 b8")])
    ble.expect(165, 4, [5], respond=[bytes.fromhex("5b 10 0e 00 01 22 00 64 00 1b")])
    proxy.advertise(PUMP, "DYDOSE-test", ble)
    return ble


async def test_light_curve_manual_override_and_unload(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """HA routes schedule and RGBW services and removes them once the light is unloaded."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "rgbw")
    auto = _entity(ha, entry, "switch", "led_schedule")

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    assert _payloads(ble, 6) == ["00 08 00 32"]
    assert ha.states.is_state(auto, "on")
    await _call(ha, "light", "turn_on", entity_id=light, rgbw_color=[255, 0, 0, 128])
    assert _payloads(ble, 7) == ["00 64", "01 00", "02 00", "03 33"]
    assert (ha.states.get(light).state, ha.states.get(auto).state) == ("on", "off")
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
    auto = _entity(ha, entry, "switch", "led_schedule")
    schedule = _entity(ha, entry, "sensor", "schedule_points")
    assert ha.states.get(schedule).attributes["points"][0]["time"] == "09:00"
    assert ha.states.is_state(auto, "unknown")
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]  # auth, clock sync, status query

    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 50]]})
    assert ha.states.is_state(auto, "on")
    assert ha.states.get(auto).attributes.get("assumed_state") is not True

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.get(schedule).attributes["points"][0]["time"] == "09:00"
    assert ha.states.is_state(auto, "on")
    assert ha.states.get(auto).attributes.get("assumed_state") is not True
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
    """A new HA instance reads the mode command from disk without replaying it."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYNW60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        auto = _entity(ha, entry, "switch", "led_schedule")
        await _call(ha, "switch", "turn_on", entity_id=auto)
        assert ha.states.is_state(auto, "on")
        entry_id = entry.entry_id

    ble.writes.clear()
    async with _running_ha(tmp_path, peripheral) as ha:
        assert ha.config_entries.async_get_entry(entry_id).state is ConfigEntryState.LOADED
        assert ha.states.is_state(auto, "on")
        assert ha.states.get(auto).attributes.get("assumed_state") is not True
        assert [frame[5] for frame in ble.writes] == [4, 9, 4]


async def test_white_light_scene_service_rejects_duplicate_weekdays_before_replacing(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An invalid replacement leaves the active scene alone; midnight encodes as 23:59."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNA2-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "white")
    auto = _entity(ha, entry, "switch", "led_schedule")
    await _call(ha, "light", "turn_on", entity_id=light, brightness=128)
    assert _payloads(ble, 7) == ["00 33"]
    assert ha.states.is_state(light, "on")

    selector = {"entry_id": entry.entry_id}
    period = {"start": "08:30", "end": "00:00", "brightness": 90}
    await _call(ha, DOMAIN, "set_schedule", **selector, periods=[period])
    assert _payloads(ble, 25) == ["08 1e 17 3b 00 7f 5a ff ff ff ff ff ff ff"]
    assert ha.states.is_state(auto, "on")
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="only one schedule period per weekday"):
        await _call(ha, DOMAIN, "set_schedule", **selector, periods=[period, {"start": "10:00", "end": "16:00"}])
    assert ble.writes == before
    await _call(ha, DOMAIN, "reset_schedule", **selector)
    assert _payloads(ble, 5)[-1] == "28 ff ff"


async def test_partial_curve_failure_is_reported_and_cleaned_up(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Invalid data cannot touch the device; a partially written curve is cleared."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    auto = _entity(ha, entry, "switch", "led_schedule")
    await _call(ha, "switch", "turn_off", entity_id=auto)
    original = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="level must be between 0 and 100"):
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[480, 101]]})
    assert ble.writes == original
    assert ha.states.is_state(auto, "off")

    ble.expect(90, 6, [2, 17], fail=True)
    with pytest.raises(HomeAssistantError, match="previous curve may be lost"):
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[480, 50], [510, 100]]})
    assert _payloads(ble, 6) == ["02 10 64", "02 11 c8"] * 3
    assert _payloads(ble, 5)[-1] == "05 ff ff"  # custom curve reset, not an auto-mode switch
    assert ha.states.is_state(auto, "unknown")

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(auto, "unknown")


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
    await ha.async_block_till_done()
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
    assert ha.states.is_state(protection, "unknown")
    assert ha.states.is_state(indicator, "unknown")

    await _call(ha, "switch", "turn_on", entity_id=protection)
    assert ha.states.is_state(protection, "on")
    assert _payloads(ble, 5) == ["30 ff ff"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(protection, "on")
    assert ha.states.get(protection).attributes.get("assumed_state") is not True
    assert ha.states.is_state(indicator, "unknown")
    assert _payloads(ble, 5) == []  # Fan threshold restoration uses a separate command.


async def test_heater_restores_assumed_settings_and_commanded_mode(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Restore the last commanded mode and write-only settings without BLE writes."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    mode = _entity(ha, entry, "switch", "heater_schedule")
    unit = _entity(ha, entry, "select", "heater_temperature_unit")
    automatic_power = _entity(ha, entry, "switch", "heater_auto_heating")
    backlight = _entity(ha, entry, "switch", "heater_backlight")
    entities = (mode, unit, automatic_power, backlight)
    assert [ha.states.get(entity).state for entity in entities] == ["unknown"] * 4

    await _call(ha, "switch", "turn_on", entity_id=mode)
    await _call(ha, "select", "select_option", entity_id=unit, option="°F")
    await _call(ha, "switch", "turn_off", entity_id=backlight)
    assert _payloads(ble, 5) == ["12 ff ff", "2d ff ff"]
    assert _payloads(ble, 56) == ["64 64 64 64 7f"]
    assert [ha.states.get(entity).state for entity in entities] == ["on", "°F", "unknown", "off"]
    assert ha.states.get(mode).attributes.get("assumed_state") is not True

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert [ha.states.get(entity).state for entity in entities] == ["on", "°F", "unknown", "off"]
    assert ha.states.get(unit).attributes["assumed_state"] is True
    switches = (mode, automatic_power, backlight)
    assert all(ha.states.get(entity).attributes.get("assumed_state") is not True for entity in switches)
    assert [frame[5] for frame in ble.writes] == [4, 9, 4]

    power = _entity(ha, entry, "number", "heater_power")
    ble.expect(90, 43, fail=True)
    with pytest.raises(HomeAssistantError, match="Failed to set"):
        await _call(ha, "number", "set_value", entity_id=power, value=400)
    assert _payloads(ble, 5) == ["0b ff ff"] * 3
    assert ha.states.is_state(mode, "unknown")


async def test_heater_schedule_writes_scenes_like_the_app(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Turning the schedule on deletes the stored scenes, selects auto mode and writes the scenes set in HA."""
    ble = ScriptedResponder()
    proxy.advertise(HEATER, "DYHET-test", ble)
    entry = await _add_device(ha, HEATER)
    schedule = _entity(ha, entry, "switch", "heater_schedule")
    start = _entity(ha, entry, "time", "heater_scene_1_start")
    end = _entity(ha, entry, "time", "heater_scene_1_end")
    temperature = _entity(ha, entry, "number", "heater_scene_1_temperature")
    assert er.async_get(ha).async_get(temperature).entity_category is EntityCategory.CONFIG

    # Without scenes the switch only selects automatic mode.
    await _call(ha, "switch", "turn_on", entity_id=schedule)
    assert _payloads(ble, 5) == ["12 ff ff"]
    assert _payloads(ble, 25) == []

    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=start, time="08:00:00")
    await _call(ha, "time", "set_value", entity_id=end, time="20:30:00")
    await _call(ha, "number", "set_value", entity_id=temperature, value=26.5)
    # While on, every change rewrites the scenes: delete, auto mode, shared target (flag 1), scenes.
    frames = [(frame[0], frame[5], frame[6:-1].hex(" ")) for frame in ble.writes]
    last = frames[-4:]
    assert last[0] == (90, 5, "28 ff ff")
    assert last[1] == (90, 5, "12 ff ff")
    assert last[2][:2] == (90, 43) and last[2][2].startswith("01 ")
    assert last[3] == (165, 25, "08 00 14 1e 00 7f 1a 32 ff ff ff ff ff ff")

    await _call(ha, "switch", "turn_off", entity_id=schedule)
    assert _payloads(ble, 5)[-1] == "0b ff ff"
    assert ha.states.is_state(schedule, "off")
    with pytest.raises(ServiceValidationError):
        await _call(ha, "number", "set_value", entity_id=temperature, value=40)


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
    mode = _entity(ha, entry, "switch", "heater_schedule")
    await _call(ha, "number", "set_value", entity_id=target, value=25.2)
    assert ha.states.is_state(mode, "off")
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
    assert _payloads(pump, 27) == ["01 20 01 00 00 19"]  # Monday on a legacy pump.
    assert _payloads(stirrer, 27) == ["01 40 01 00 00 19"]  # Monday on an ISO stirrer.

    stirrer.expect(165, 27, [1], fail=True)
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=2, ml=3.5)
    assert [frame for frame in stirrer.writes if frame[5] == 27][-1] == pump.writes[-1]
    assert _payloads(stirrer, 27).count("01 00 02 00 23") == 1  # No replay after losing the slave's ACK.
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER)
    assert "master_address" not in stir.data
    before = list(stirrer.writes)
    await _call(ha, DOMAIN, "dose_ml", address=PUMP, pump=2, ml=3.5)
    assert stirrer.writes == before


async def test_legacy_pump_stages_and_resumes_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Disabled schedules stay dormant on both devices and survive a reload."""
    pump, stirrer = _pump(proxy), ScriptedResponder()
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
    assert _payloads(pump, 27) == ["01 60 01 00 00 19"]  # Daily settings don't install runnable slots.
    assert _payloads(stirrer, 27) == ["01 41 01 00 00 19"] * 2  # Live and full replay both translate.

    await _call(ha, DOMAIN, "set_channel_active", **selector, compensate=True)
    assert _payloads(pump, 32)[-1] == _payloads(stirrer, 32)[-1] == "01 01 01"
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"]
    assert _payloads(pump, 27)[-1] == "01 60 01 00 00 19"
    assert _payloads(stirrer, 27)[-1].split()[1] == "41"

    before = [len(ble.writes) for ble in (pump, stirrer)]
    await _call(ha, DOMAIN, "set_channel_active", **selector, enable=False)
    for ble, start in zip((pump, stirrer), before, strict=True):
        assert [(frame[5], frame[6:-1].hex(" ")) for frame in ble.writes[start:] if frame[0] == 165] == [
            (32, "01 00 00")
        ]
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    await _call(ha, DOMAIN, "set_channel_active", **selector)
    assert _payloads(pump, 21) == _payloads(stirrer, 21) == ["01 03 08 1e 00 19"] * 2
    assert _payloads(pump, 27)[-1] == "01 60 01 00 00 19"

    # Same-day reprogramming must clear the legacy inhibit latch even with first_setting=False.
    # Raw frequency, including its high bit, passes through to the pump unchanged.
    await _call(
        ha,
        DOMAIN,
        "set_dosing_schedule",
        **selector,
        mode="free",
        points=[{"start": "10:00", "end": "12:00"}],
        daily_ml=4,
        frequency=0xA0,
        first_setting=False,
    )
    assert _payloads(pump, 27)[-1] == "01 a0 01 00 00 28"
    assert _payloads(stirrer, 27)[-1] == "01 c0 01 01 00 28"
    assert _payloads(pump, 23) == _payloads(stirrer, 23) == ["01 0a 00 0c 00 02"]


async def test_legacy_pump_resumes_old_iso_record_without_changing_stirrer_days(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """An unmarked record stays ISO on a stirrer and converts on a legacy pump."""
    pump, stirrer = _pump(proxy), ScriptedResponder()
    proxy.advertise(STIRRER, "DYMIXR-test", stirrer)
    key = f"{DOMAIN}_dosing_programming_{PUMP.lower().replace(':', '_')}"
    await Store(ha, 1, key).async_save(
        {
            "channels": {
                "1": {
                    "active": True,
                    "mode": "timer",
                    "points": [{"start_hour": 8, "start_minute": 30, "volume_ml": 2.5}],
                    "dose_per_day_ml": 2.5,
                    "frequency": 0xC1,
                }
            }
        }
    )
    await _add_device(ha, PUMP, pump_count=2)
    await _add_device(ha, STIRRER, stirrer_channel_count=2)
    await _call(ha, DOMAIN, "set_stirrer_master", address=STIRRER, master_address=PUMP)
    assert _payloads(stirrer, 27) == ["01 c1 01 00 00 19"]
    await _call(ha, DOMAIN, "set_channel_active", address=PUMP, channel=2)
    assert _payloads(pump, 27) == ["01 e0 01 00 00 19"]
    await _call(ha, DOMAIN, "mirror_stirrer", address=STIRRER)
    assert _payloads(stirrer, 27) == ["01 c1 01 00 00 19"] * 3
    assert _payloads(stirrer, 21) == ["01 03 08 1e 00 19"] * 3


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
    """Legacy-only changes leave the generic pump's service and frame behavior intact."""
    pump = ScriptedResponder()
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
    assert ble.writes == before
    await _call(ha, DOMAIN, "set_stir_schedule", address=STIRRER, channel=2, points=points, weekdays=["monday"])
    assert _payloads(ble, 21) == ["01 03 08 00 00 1e"]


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


async def test_mode_select_replaces_auto_mode_and_schedule_switches(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The former Auto Mode and Light schedule switches leave the registry; the mode select replaces them."""
    proxy.advertise(LIGHT, "DYNC2N-test", ScriptedResponder())
    entry = await _add_device(ha, LIGHT)
    registry = er.async_get(ha)
    for suffix in ("auto_mode", "light_schedule"):
        registry.async_get_or_create("switch", DOMAIN, f"{entry.unique_id}_{suffix}", config_entry=entry)

    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    for suffix in ("auto_mode", "light_schedule"):
        assert registry.async_get_entity_id("switch", DOMAIN, f"{entry.unique_id}_{suffix}") is None
    assert _entity(ha, entry, "switch", "led_schedule")


async def test_entity_names_follow_the_user_language(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Channel entities start with the channel, so each pump's rows sort together, in the user's language."""
    ha.config.language = "hu"
    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    entry = await _add_device(ha, PUMP, pump_count=2)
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


async def test_heater_has_no_led_schedule_sensor(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """The LED-only schedule sensor is not created for heaters."""
    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    entry = await _add_device(ha, HEATER)
    assert er.async_get(ha).async_get_entity_id("sensor", DOMAIN, f"{entry.unique_id}_schedule_points") is None


async def test_co2_schedule_switch_writes_restores_and_resyncs(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Writing the CO2 schedule, then rewriting it when the controller comes back after a reload."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    start = _entity(ha, entry, "time", "co2_start")
    end = _entity(ha, entry, "time", "co2_end")
    assert ha.states.is_state(switch, "unknown")
    assert ble.writes == []

    await _call(ha, "time", "set_value", entity_id=start, time="12:30:00")
    await _call(ha, "time", "set_value", entity_id=end, time="19:00:00")
    assert ble.writes == []
    await _call(ha, "switch", "turn_on", entity_id=switch)
    assert _payloads(ble, 5) == ["07 ff ff"]
    assert _payloads(ble, 22) == ["0c 1e 64", "13 00 00"]
    assert ha.states.is_state(switch, "on")

    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=end, time="18:45:00")
    # Slots are keyed by time: the old 19:00 slot is emptied.
    assert _payloads(ble, 22) == ["13 00 6f", "0c 1e 64", "12 2d 00"]

    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(switch, "on")
    assert ha.states.is_state(end, "18:45:00")
    assert ha.states.get(switch).attributes["periods"][0] == "12:30-18:45"
    # The re-sync runs in the background so an unreachable controller never delays startup.
    for _ in range(50):
        if len(_payloads(ble, 22)) == 2:
            break
        await asyncio.sleep(0.1)
    assert _payloads(ble, 9), "the clock is synced again"
    assert _payloads(ble, 22) == ["0c 1e 64", "12 2d 00"]

    # A second daily period; overlapping periods are refused before anything is written.
    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=_entity(ha, entry, "time", "co2_start_2"), time="20:00:00")
    await _call(ha, "time", "set_value", entity_id=_entity(ha, entry, "time", "co2_end_2"), time="21:00:00")
    assert _payloads(ble, 22)[-4:] == ["0c 1e 64", "12 2d 00", "14 00 64", "15 00 00"]
    ble.writes.clear()
    with pytest.raises(HomeAssistantError, match="must not overlap"):
        await _call(ha, "time", "set_value", entity_id=_entity(ha, entry, "time", "co2_start_2"), time="18:00:00")
    assert ble.writes == []

    await _call(ha, "switch", "turn_off", entity_id=switch)
    assert _payloads(ble, 22) == ["0c 1e 6f", "12 2d 6f", "14 00 6f", "15 00 6f"]
    assert ha.states.is_state(switch, "off")
    for entity in (start, end, _entity(ha, entry, "time", "co2_start_2"), _entity(ha, entry, "time", "co2_end_2")):
        await _call(ha, "time", "set_value", entity_id=entity, time="00:00:00")
    with pytest.raises(HomeAssistantError, match="at least one CO2 period"):
        await _call(ha, "switch", "turn_on", entity_id=switch)


async def test_co2_schedule_survives_a_restart_while_the_controller_is_unreachable(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """A power cut can stop Home Assistant while the controller is unreachable; its schedule must still come back."""
    ble = ScriptedResponder()
    proxy.advertise(CO2, "DYPCO2-test", ble)
    entry = await _add_device(ha, CO2)
    switch = _entity(ha, entry, "switch", "co2_schedule")
    await _call(ha, "time", "set_value", entity_id=_entity(ha, entry, "time", "co2_start"), time="11:30:00")
    await _call(ha, "time", "set_value", entity_id=_entity(ha, entry, "time", "co2_end"), time="19:30:00")
    await _call(ha, "switch", "turn_on", entity_id=switch)

    assert await ha.config_entries.async_unload(entry.entry_id)
    # What Home Assistant saved when it shut down with the Bluetooth proxy already gone.
    saved = restore_state.async_get(ha).last_states[switch]
    restore_state.async_get(ha).last_states[switch] = restore_state.StoredState(
        State(switch, "unavailable"), saved.extra_data, saved.last_seen
    )
    ble.writes.clear()
    assert await ha.config_entries.async_setup(entry.entry_id)
    await ha.async_block_till_done()

    assert ha.states.is_state(switch, "on")
    assert ha.states.is_state(_entity(ha, entry, "time", "co2_start"), "11:30:00")
    for _ in range(50):
        if len(_payloads(ble, 22)) == 2:
            break
        await asyncio.sleep(0.1)
    assert _payloads(ble, 9), "the controller's clock is set again"
    assert _payloads(ble, 22) == ["0b 1e 64", "13 1e 00"]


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
    assert not [frame for frame in ble.writes if frame[5] == 5], "the pump's counters are never reset"


async def test_pump_counts_scheduled_and_manual_doses(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Without pump counters, Home Assistant counts its schedule's and its manual doses."""
    ble = ScriptedResponder()
    proxy.advertise(PUMP, "DYTDOS-test", ble)
    entry = await _add_device(ha, PUMP, pump_count=2)
    data = ha.data[DOMAIN][entry.entry_id]
    dose_time = _entity(ha, entry, "time", "dosing_pump_1_dose_time")
    await _call(ha, "time", "set_value", entity_id=dose_time, time="08:30:00")
    await _call(
        ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "dosing_pump_1_daily_dose"), value=2.5
    )
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "dosing_pump_1_schedule"))

    due_doses = importlib.import_module(f"custom_components.{DOMAIN}.dose_estimate").due_doses
    monday = dt_util.start_of_local_day(datetime.date(2026, 12, 7))
    at = lambda hour: monday + datetime.timedelta(hours=hour)  # noqa: E731
    assert due_doses(data, at(8), at(9)) == {0: 2.5}
    assert due_doses(data, at(9), at(10)) == {}
    assert due_doses(data, at(8), at(24 * 7 + 9)) == {0: 2.5 * 8}
    await _call(
        ha,
        "select",
        "select_option",
        entity_id=_entity(ha, entry, "select", "dosing_pump_1_schedule_days"),
        option="weekend",
    )
    assert due_doses(data, at(8), at(24 * 7 + 9)) == {0: 5.0}  # one Saturday and one Sunday
    await _call(
        ha,
        "select",
        "select_option",
        entity_id=_entity(ha, entry, "select", "dosing_pump_1_schedule_days"),
        option="everyday",
    )

    # The pump reports nothing, so the sensors show Home Assistant's count.
    today = _entity(ha, entry, "sensor", "dosing_pump_1_dosing_daily_ul")
    total = _entity(ha, entry, "sensor", "dosing_pump_1_dosing_lifetime_ul")
    assert ha.states.is_state(today, "0.0")
    assert ha.states.get(today).attributes["source"] == "home_assistant"
    await data.dosing_totals.async_add_scheduled({0: 2.5}, dt_util.now())
    await ha.async_block_till_done()
    assert ha.states.is_state(today, "2.5")
    assert ha.states.is_state(total, "2.5")

    # A manual dose counts too, and so does the container level; the days left follow the plan.
    await _call(
        ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "dosing_pump_1_container_size"), value=100
    )
    await _call(ha, DOMAIN, "dose_ml", entry_id=entry.entry_id, pump=1, ml=1)
    assert ha.states.is_state(today, "3.5")
    assert ha.states.is_state(_entity(ha, entry, "number", "dosing_pump_1_container_remaining"), "99.0")
    assert ha.states.is_state(_entity(ha, entry, "sensor", "dosing_pump_1_container_days_left"), "39.6")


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
    assert [channel["channel"] for channel in layout["channels"]] == [1, 2]
    assert layout["channels"][0]["entities"]["schedule"] == schedule
    assert layout["channels"][1]["entities"]["dosed_today"] == _entity(
        ha, pump, "sensor", "dosing_pump_2_dosing_daily_ul"
    )
    # Disabled settings of other schedule types are still listed, for when they are enabled.
    assert layout["channels"][1]["entities"]["timer_4_ml"] == _entity(ha, pump, "number", "dosing_pump_2_timer_4_ml")

    heater_schedule = _entity(ha, heater, "switch", "heater_schedule")
    layout = card.device_entities(ha, registry.async_get(heater_schedule).device_id)
    assert layout["kind"] == "heater"
    assert layout["parts"]["heater_schedule"] == heater_schedule
    assert layout["parts"]["heater_scene_5_temperature"] == _entity(ha, heater, "number", "heater_scene_5_temperature")
    assert card.device_entities(ha, "not-a-device") is None

    proxy.advertise(STIRRER, "DYMIXR-test", ScriptedResponder())
    stirrer = await _add_device(ha, STIRRER, stirrer_channel_count=2)
    stir_switch = _entity(ha, stirrer, "switch", "stir_channel_2")
    layout = card.device_entities(ha, registry.async_get(stir_switch).device_id)
    assert layout["kind"] == "stirrer"
    assert [channel["entities"]["switch"] for channel in layout["channels"]][1] == stir_switch
    assert layout["channels"][0]["entities"]["speed"] == _entity(ha, stirrer, "number", "stir_channel_1_speed")

    url = f"http://127.0.0.1:{ha.http.server_port}/{DOMAIN}_static/chihiros-card.js"
    async with async_get_clientsession(ha).get(url) as response:
        assert response.status == 200
        assert 'customElements.define("chihiros-card"' in await response.text()


def _schedule_payloads(ble: ScriptedResponder) -> list[str]:
    """Return the scene schedule entries: on, off, ramp, weekdays and the first channel level."""
    return [frame[6:13].hex(" ") for frame in ble.writes if frame[0] == 165 and frame[5] == 25]


async def test_light_transition_feeding_light_and_managed_schedule(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Home Assistant-side light features drive a white C II lamp with manual levels and one scene."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYNC2N-test", ble)
    entry = await _add_device(ha, LIGHT)
    light = _entity(ha, entry, "light", "white")
    feeding = _entity(ha, entry, "switch", "light_feeding")
    mode = _entity(ha, entry, "switch", "led_schedule")
    schedule_sensor = _entity(ha, entry, "sensor", "schedule_points")
    acclimatization = _entity(ha, entry, "switch", "light_acclimatization")
    on_time = _entity(ha, entry, "time", "light_on_time")
    off_time = _entity(ha, entry, "time", "light_off_time")
    brightness = _entity(ha, entry, "number", "light_brightness")
    ramp = _entity(ha, entry, "number", "light_ramp_minutes")
    assert _entity(ha, entry, "switch", "light_sun_cycle")
    # Translated names; settings sit under Configuration.
    assert ha.states.get(on_time).attributes["friendly_name"].endswith("Schedule on time")
    assert ha.states.get(mode).attributes["friendly_name"].endswith("Schedule")
    assert er.async_get(ha).async_get(on_time).entity_category is EntityCategory.CONFIG
    assert er.async_get(ha).async_get(feeding).entity_category is None
    assert ha.states.get(light).attributes["supported_features"] & 32  # LightEntityFeature.TRANSITION

    # A two-second transition from off writes one level per second, ending at full.
    await _call(ha, "light", "turn_on", entity_id=light, brightness=255, transition=2)
    for _ in range(40):
        if _payloads(ble, 7)[-1:] == ["00 64"]:
            break
        await asyncio.sleep(0.1)
    assert _payloads(ble, 7) == ["00 33", "00 64"]
    await _call(ha, "light", "turn_on", entity_id=light, brightness=128)
    assert _payloads(ble, 7)[-1] == "00 33"

    # The feeding light goes to full and afterwards restores the last manual level.
    ble.writes.clear()
    await _call(ha, "switch", "turn_on", entity_id=feeding)
    assert _payloads(ble, 7) == ["00 64"]
    assert ha.states.is_state(feeding, "on")
    assert ha.states.get(feeding).attributes["until"]
    await _call(ha, "switch", "turn_off", entity_id=feeding)
    assert _payloads(ble, 7) == ["00 64", "00 33"]
    assert ha.states.is_state(feeding, "off")

    # Settings alone never touch the lamp; enabling the managed schedule writes one scene.
    ble.writes.clear()
    await _call(ha, "time", "set_value", entity_id=on_time, time="12:00:00")
    await _call(ha, "time", "set_value", entity_id=off_time, time="19:00:00")
    await _call(ha, "number", "set_value", entity_id=brightness, value=80)
    await _call(ha, "number", "set_value", entity_id=ramp, value=30)
    assert _schedule_payloads(ble) == []
    await _call(ha, "switch", "turn_on", entity_id=mode)
    assert _schedule_payloads(ble) == ["0c 00 13 00 1e 7f 50"]
    assert ha.states.is_state(mode, "on")
    assert ha.states.get(mode).attributes["on_today"] == "12:00"
    assert ha.states.is_state(schedule_sensor, "12:00–19:00, 80%")

    # Acclimatization starts at half brightness today and is rewritten at once.
    await _call(ha, "switch", "turn_on", entity_id=acclimatization)
    assert _schedule_payloads(ble)[-1] == "0c 00 13 00 1e 7f 28"
    assert ha.states.get(acclimatization).attributes["factor"] == 0.5

    # The sun cycle follows today's sunrise and sunset within the on and off times.
    await _call(ha, "time", "set_value", entity_id=on_time, time="00:30:00")
    await _call(ha, "time", "set_value", entity_id=off_time, time="23:30:00")
    await _call(ha, "switch", "turn_on", entity_id=_entity(ha, entry, "switch", "light_sun_cycle"))
    today = dt_util.now().date()
    sunrise = dt_util.as_local(get_astral_event_date(ha, SUN_EVENT_SUNRISE, today)).strftime("%H:%M")
    sunset = dt_util.as_local(get_astral_event_date(ha, SUN_EVENT_SUNSET, today)).strftime("%H:%M")
    attributes = ha.states.get(mode).attributes
    assert (attributes["on_today"], attributes["off_today"]) == (sunrise, sunset)
    on_hour, on_minute = map(int, sunrise.split(":"))
    assert _schedule_payloads(ble)[-1].startswith(f"{on_hour:02x} {on_minute:02x}")
    await _call(ha, "time", "set_value", entity_id=on_time, time="12:00:00")
    await _call(ha, "time", "set_value", entity_id=off_time, time="19:00:00")

    # Settings survive a reload without being written again.
    ble.writes.clear()
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done()
    assert ha.states.is_state(mode, "on")
    assert ha.states.is_state(on_time, "12:00:00")
    assert _schedule_payloads(ble) == []
    with pytest.raises(HomeAssistantError, match="before it switches off"):
        await _call(ha, "time", "set_value", entity_id=on_time, time="20:00:00")

    # Manual levels turn the schedule off; turning it on writes the schedule again.
    await _call(ha, "light", "turn_on", entity_id=light, brightness=128)
    assert ha.states.is_state(mode, "off")
    assert ha.data[DOMAIN][entry.entry_id].light_controls.settings.schedule is False
    ble.writes.clear()
    await _call(ha, "switch", "turn_on", entity_id=mode)
    assert ha.states.is_state(mode, "on")
    assert len(_schedule_payloads(ble)) == 1
    await _call(ha, "switch", "turn_off", entity_id=mode)
    assert ha.states.is_state(mode, "off")
    assert _payloads(ble, 5)[-1] == "0b ff ff"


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

    def channels() -> dict:
        return ha.data[DOMAIN][entry.entry_id].dosing_programming.channels  # current after reloads

    await _call(ha, "text", "set_value", entity_id=liquid, value="P. Carbo")
    assert ha.states.is_state(liquid, "P. Carbo")
    assert ha.states.get(liquid).attributes["friendly_name"].endswith("Pump 1")
    assert ha.states.get(remaining).attributes["friendly_name"].endswith("Pump 1 container remaining")
    assert ha.states.is_state(schedule, "off")

    # Every type's settings stay enabled, ready the moment a type is chosen.
    assert ha.states.get(_entity(ha, entry, "time", "dosing_pump_1_timer_1_time")) is not None

    # Drafts touch nothing; enabling the schedule programs one dose a day.
    await _call(ha, "time", "set_value", entity_id=dose_time, time="08:30:00")
    await _call(ha, "number", "set_value", entity_id=daily, value=2.5)
    assert 0 not in channels()
    writes_before = len(ble.writes)
    await _call(ha, "switch", "turn_on", entity_id=schedule)
    assert len(ble.writes) > writes_before
    record = channels()[0]
    assert (record["active"], record["mode"], record["dose_per_day_ml"]) == (True, "single", 2.5)
    assert (record["points"][0]["start_hour"], record["points"][0]["start_minute"]) == (8, 30)
    assert ha.states.is_state(schedule, "on")
    assert er.async_get(ha).async_get(schedule).entity_category is None
    assert er.async_get(ha).async_get(schedule_type).entity_category is EntityCategory.CONFIG

    # While active, a change is written at once; off deactivates the channel.
    await _call(ha, "number", "set_value", entity_id=daily, value=3)
    assert channels()[0]["dose_per_day_ml"] == 3.0
    assert ha.states.is_state(daily, "3.0")
    await _call(ha, "switch", "turn_off", entity_id=schedule)
    assert channels()[0]["active"] is False
    assert ha.states.is_state(schedule, "off")
    await _call(ha, "switch", "turn_on", entity_id=schedule)

    # The other schedule types, while on: each change is written at once; invalid settings are refused.
    with pytest.raises(HomeAssistantError, match="at least 4.8 mL a day"):
        await _choose_type(ha, entry, schedule_type, "auto")
    await _call(ha, "number", "set_value", entity_id=daily, value=12)
    await _call(
        ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "dosing_pump_1_hourly_minute"), value=15
    )
    record = channels()[0]
    assert (record["mode"], record["points"][0]["start_minute"], record["points"][0]["volume_ml"]) == ("auto", 15, 0.5)

    with pytest.raises(HomeAssistantError, match="at least one dose time"):
        await _choose_type(ha, entry, schedule_type, "timer")
    # Slot 1 keeps its 08:00 default; slot 2 moves to 20:00 before getting a volume.
    await _call(
        ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "dosing_pump_1_timer_1_ml"), value=1.5
    )
    await _call(
        ha, "time", "set_value", entity_id=_entity(ha, entry, "time", "dosing_pump_1_timer_2_time"), time="20:00:00"
    )
    await _call(ha, "number", "set_value", entity_id=_entity(ha, entry, "number", "dosing_pump_1_timer_2_ml"), value=2)
    record = channels()[0]
    assert record["mode"] == "timer"
    assert [(point["start_hour"], point["volume_ml"]) for point in record["points"]] == [(8, 1.5), (20, 2.0)]
    assert record["dose_per_day_ml"] == 3.5

    with pytest.raises(HomeAssistantError, match="at least one window"):
        await _choose_type(ha, entry, schedule_type, "free")
    count = _entity(ha, entry, "number", "dosing_pump_1_window_1_count")
    await _call(ha, "number", "set_value", entity_id=count, value=6)
    assert channels()[0]["mode"] == "free"
    await _call(ha, "select", "select_option", entity_id=days, option="weekend")
    assert channels()[0]["mode"] == "free"
    assert ha.data[DOMAIN][entry.entry_id].containers.channel(0).dose_time == "08:30"
