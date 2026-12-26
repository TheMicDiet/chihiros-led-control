"""Home Assistant integration journeys for card discovery, localization, and recovery."""

from __future__ import annotations

import importlib

import pytest

pytest.importorskip("homeassistant")

import aiohttp  # noqa: E402
from ha_harness import (  # noqa: E402
    CO2,
    DOMAIN,
    HEATER,
    LIGHT,
    PUMP,
    STIRRER,
    _add_device,
    _call,
    _entity,
    _pump_store,
)
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.components.bluetooth import async_ble_device_from_address  # noqa: E402
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.const import CONF_ADDRESS  # noqa: E402
from homeassistant.core import HomeAssistant, callback  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.helpers.translation import async_get_translations  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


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
            ("number", "dosing_pump_1_container_size"),
        )
    }
    assert names["dosing_pump_1_liquid"].endswith(" 1. pumpa")
    assert names["dosing_pump_2_container_remaining"].endswith(" 2. pumpa: tartály maradék")
    assert names["dosing_pump_1_dose"].endswith(" 1. pumpa: adagolás most")
    assert names["dosing_pump_1_container_size"].endswith(" 1. pumpa: tartály mérete")

    labels = await async_get_translations(ha, "hu", "entity", [DOMAIN])
    assert not any(key.startswith("component.chihiros.entity.select.pump_schedule_days.") for key in labels)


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


async def test_card_is_served_and_finds_each_devices_entities(
    ha: HomeAssistant, proxy: PeripheralProxy, caplog: pytest.LogCaptureFixture
) -> None:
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
    assert "day_options" not in layout
    assert "schedule_save" not in layout["channels"][0]["entities"]
    assert "timer_4_ml" not in layout["channels"][1]["entities"]
    assert "days" not in layout["channels"][0]["entities"]

    heater_mode = _entity(ha, heater, "select", "heater_mode")
    layout = card.device_entities(ha, registry.async_get(heater_mode).device_id)
    assert layout["kind"] == "heater"
    assert layout["parts"]["heater_mode"] == heater_mode
    assert "heater_schedule_save" not in layout["parts"]
    assert "heater_scene_5_temperature" not in layout["parts"]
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
    assert "light_schedule_apply" not in layout["parts"]
    assert "light_curve_channel" not in layout["parts"]
    assert layout["curve_channels"] == {"red": 0, "green": 1, "blue": 2, "white": 3}
    assert layout["curve_time_step"] == 1
    assert layout["scene_channels"] == ["red", "green", "blue", "white"]
    assert layout["supports_weekdays"] is True
    assert layout["parts"]["light_temporary_light"] == _entity(ha, light, "switch", "light_temporary_light")

    proxy.advertise(CO2, "DYPCO2-test", ScriptedResponder())
    co2 = await _add_device(ha, CO2)
    await _call(
        ha,
        DOMAIN,
        "set_co2_schedule",
        entry_id=co2.entry_id,
        expected=[{"row_id": 1, "start": "09:00", "end": "17:00", "enabled": False}],
        periods=[
            {"row_id": 1, "start": "09:00", "end": "17:00", "enabled": False},
            {"start": "13:00", "end": "14:00", "enabled": False},
        ],
    )
    co2_switch = _entity(ha, co2, "switch", "co2_schedule")
    layout = card.device_entities(ha, registry.async_get(co2_switch).device_id)
    assert layout["kind"] == "co2"
    assert layout["parts"]["co2_schedule"] == co2_switch
    assert "co2_schedule_2" not in layout["parts"]
    assert "co2_start" not in layout["parts"]
    assert "co2_end" not in layout["parts"]
    assert "DeviceEntry.config_entries" not in caplog.text

    assert card.CARD_MODULE_URL.startswith(f"/{DOMAIN}_static/{card.CARD_FILE}?v=")
    assert len(card.CARD_MODULE_URL.split("?v=", 1)[1]) == 12
    url = f"http://127.0.0.1:{ha.http.server_port}{card.CARD_MODULE_URL}"
    bare_url = f"http://127.0.0.1:{ha.http.server_port}/{DOMAIN}_static/chihiros-card.js"
    async with aiohttp.ClientSession() as session:
        async with session.get(bare_url) as response:
            assert response.status == 200
        async with session.get(url) as response:
            assert response.status == 200
            assert response.content_type in {"application/javascript", "text/javascript"}
            assert response.headers["Cache-Control"] == "no-cache"
            etag = response.headers["ETag"]
        async with session.get(url, headers={"If-None-Match": etag}) as response:
            assert response.status == 304


async def test_corrupt_stores_load_without_crashing(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Corrupt persisted snapshots degrade cleanly on startup."""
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
    mode = _entity(ha, heater_entry, "select", "heater_mode")
    assert ha.states.get(mode).attributes["saved_heater_schedule"] is None


async def test_services_support_native_device_target_and_valid_descriptions(
    ha: HomeAssistant, proxy: PeripheralProxy
) -> None:
    """Services accept HA target device_id lists, reject multi-device targets, and expose valid metadata."""
    from pathlib import Path

    import voluptuous as vol
    from homeassistant.util.yaml import load_yaml

    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    proxy.advertise(HEATER, "DYHET-test", ScriptedResponder())
    pump_entry = await _add_device(ha, PUMP, pump_count=2)
    heater_entry = await _add_device(ha, HEATER)
    registry = er.async_get(ha)
    pump_device_id = registry.async_get(_entity(ha, pump_entry, "switch", "dosing_pump_1_schedule")).device_id
    heater_device_id = registry.async_get(_entity(ha, heater_entry, "select", "heater_mode")).device_id

    yaml_path = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN / "services.yaml"
    descriptions = await ha.async_add_executor_job(load_yaml, str(yaml_path))
    assert descriptions
    for name, spec in descriptions.items():
        assert "target" not in spec, name
        assert spec["fields"]["device_id"]["selector"] == {"device": {"filter": [{"integration": DOMAIN}]}}, name
    assert descriptions["co2_override"]["fields"]["mode"]["selector"]["select"]["options"] == ["on", "off", "cancel"]
    for removed in (
        "add_schedule",
        "remove_schedule",
        "reset_schedule",
        "set_container_remaining",
        "co2_set_manual",
        "co2_temporary_override",
        "co2_cancel_override",
    ):
        assert removed not in descriptions
        assert not ha.services.has_service(DOMAIN, removed)

    await ha.services.async_call(
        DOMAIN,
        "set_volume_alert",
        {"device_id": pump_device_id, "channel": 1, "enabled": False},
        blocking=True,
    )
    schedule_entity = _entity(ha, pump_entry, "switch", "dosing_pump_1_schedule")
    assert ha.states.get(schedule_entity).attributes["volume_alert"] is False

    await ha.services.async_call(
        DOMAIN,
        "set_volume_alert",
        {"channel": 1, "enabled": True},
        target={"device_id": [pump_device_id]},
        blocking=True,
    )
    assert ha.states.get(schedule_entity).attributes["volume_alert"] is True

    with pytest.raises(vol.Invalid, match="Select a single Chihiros device"):
        await ha.services.async_call(
            DOMAIN,
            "set_volume_alert",
            {"channel": 1, "enabled": False},
            target={"device_id": [pump_device_id, heater_device_id]},
            blocking=True,
        )


async def test_removing_dosing_entry_cleans_up_stores(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Removing a dosing pump config entry deletes its persisted stores, including legacy containers."""
    from pathlib import Path

    proxy.advertise(PUMP, "DYTDOS-test", ScriptedResponder())
    safe_addr = PUMP.lower().replace(":", "_")
    await _pump_store(ha, "daily_totals").async_save({"totals_ml": [1.0, 0.0]})
    await _pump_store(ha, "containers").async_save({"channels": [{"size_ml": 500.0}]})
    await _pump_store(ha, "calibration").async_save(
        {"channels": {"0": {"calibrated": "2026-01-01T00:00:00+00:00", "seconds": 5, "volume_ml": 4.0}}}
    )
    entry = await _add_device(ha, PUMP, pump_count=2)
    await _call(ha, DOMAIN, "set_volume_alert", entry_id=entry.entry_id, channel=1, enabled=False)
    await Store(ha, 1, f"{DOMAIN}.commanded_mode.{entry.entry_id}").async_save({"mode": "manual"})

    storage_dir = Path(ha.config.path(".storage"))
    store_files = [
        storage_dir / f"{DOMAIN}.commanded_mode.{entry.entry_id}",
        storage_dir / f"{DOMAIN}_dosing_daily_totals_{safe_addr}",
        storage_dir / f"{DOMAIN}_dosing_programming_{safe_addr}",
        storage_dir / f"{DOMAIN}_dosing_calibration_{safe_addr}",
        storage_dir / f"{DOMAIN}_dosing_containers_{safe_addr}",
    ]
    for path in store_files:
        assert path.exists(), f"Expected store file to exist before removal: {path.name}"

    await ha.config_entries.async_remove(entry.entry_id)
    await ha.async_block_till_done()

    for path in store_files:
        assert not path.exists(), f"Expected store file to be removed: {path.name}"
