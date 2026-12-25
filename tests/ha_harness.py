"""Shared Home Assistant integration harness, fixtures, and peripheral helpers."""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

from dosing_frames import dydose_daily_frame  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.bootstrap import async_load_base_functionality  # noqa: E402
from homeassistant.components.bluetooth import async_register_scanner  # noqa: E402
from homeassistant.config_entries import SOURCE_USER, ConfigEntries, ConfigEntry, ConfigEntryState  # noqa: E402
from homeassistant.const import CONF_ADDRESS  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.core_config import async_process_ha_core_config  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.loader import async_setup as setup_loader  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

DOMAIN = "chihiros"
LIGHT = "AA:BB:CC:00:00:02"
PUMP = "AA:BB:CC:00:00:04"
FAN = "AA:BB:CC:00:00:05"
STIRRER = "AA:BB:CC:00:00:0F"
HEATER = "AA:BB:CC:00:00:10"
CO2 = "AA:BB:CC:00:00:11"
APRO_CO2 = "AA:BB:CC:00:00:12"
STANDALONE_FAN = "AA:BB:CC:00:00:15"


async def _unload_domain_entries(hass: HomeAssistant) -> None:
    """Unload loaded Chihiros entries while Bluetooth proxies are still active."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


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
        await _unload_domain_entries(hass)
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
        await _unload_domain_entries(ha)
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


def _pump_store(hass: HomeAssistant, key: str, address: str = PUMP) -> Store:
    """Open one pump storage record for a restart snapshot."""
    return Store(hass, 1, f"chihiros_dosing_{key}_{address.lower().replace(':', '_')}")
