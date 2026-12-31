"""Home Assistant schedule and curve levels for dynamic power models."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

from ha_harness import DOMAIN, LIGHT, _add_device, _call, _entity, _payloads, _running_ha  # noqa: E402
from ha_harness import ha as ha  # noqa: E402
from ha_harness import proxy as proxy  # noqa: E402
from ha_peripheral import PeripheralProxy  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

from chihiros_led_control.testing import ScriptedResponder  # noqa: E402

pytestmark = [pytest.mark.homeassistant, pytest.mark.integration]


async def test_dynamic_scene_levels_survive_restart(tmp_path: Path) -> None:
    """Dynamic levels are written and persisted in app units, including below 100."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        sent = _entity(ha, entry, "sensor", "last_schedule_sent")
        period = {"start": "08:00", "end": "17:00", "levels": {"red": 140, "green": 20}}
        await _call(ha, DOMAIN, "set_schedule", entry_id=entry.entry_id, periods=[period])
        assert _payloads(ble, 25)[-1] == "08 00 11 00 00 7f 8c 14 ff ff ff ff ff ff"
        assert ha.states.get(sent).attributes["periods"][0]["brightness"] == {"red": 140, "green": 20}

    async with _running_ha(tmp_path, peripheral) as ha:
        await ha.async_block_till_done(wait_background_tasks=True)
        assert ha.states.get(sent).attributes["periods"][0]["brightness"] == {"red": 140, "green": 20}


async def test_dynamic_curve_levels_and_invalid_replacements(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Reject invalid maxima and power budgets before replacing an accepted curve or scene."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYWPRO60-test", ble)
    entry = await _add_device(ha, LIGHT)
    sent = _entity(ha, entry, "sensor", "last_schedule_sent")
    curve = {"0": [[480, 140], [540, 50]]}
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve=curve)
    assert _payloads(ble, 6)[-2:] == ["00 08 00 8c", "00 09 00 32"]
    assert ha.states.get(sent).attributes["curve"] == curve
    assert await ha.config_entries.async_reload(entry.entry_id)
    await ha.async_block_till_done(wait_background_tasks=True)
    assert ha.states.get(sent).attributes["curve"] == curve
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="between 0 and 140"):
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"0": [[480, 141]]})
    with pytest.raises(HomeAssistantError, match="between 0 and 140"):
        await _call(
            ha,
            DOMAIN,
            "set_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "17:00", "levels": {"red": 141}}],
        )
    with pytest.raises(HomeAssistantError):
        await _call(
            ha,
            DOMAIN,
            "set_schedule",
            entry_id=entry.entry_id,
            periods=[
                {"start": "08:00", "end": "17:00", "levels": {"red": 140, "green": 140, "blue": 140, "white": 140}}
            ],
        )
    with pytest.raises(HomeAssistantError):
        await _call(
            ha,
            DOMAIN,
            "set_auto_curve",
            entry_id=entry.entry_id,
            curve={str(channel): [[480, 140]] for channel in range(4)},
        )
    assert ble.writes == before
    assert ha.states.get(sent).attributes["curve"] == curve


async def test_non_dynamic_schedule_and_curve_remain_percentages(ha: HomeAssistant, proxy: PeripheralProxy) -> None:
    """Non-dynamic models still reject overdrive and convert valid percentages."""
    ble = ScriptedResponder()
    proxy.advertise(LIGHT, "DYRGBV-test", ble)
    entry = await _add_device(ha, LIGHT)
    await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[480, 50]]})
    assert _payloads(ble, 6)[-1] == "02 10 64"
    before = list(ble.writes)
    with pytest.raises(HomeAssistantError, match="between 0 and 100"):
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve={"2": [[480, 101]]})
    with pytest.raises(HomeAssistantError, match="between 0 and 100"):
        await _call(
            ha,
            DOMAIN,
            "set_schedule",
            entry_id=entry.entry_id,
            periods=[{"start": "08:00", "end": "17:00", "brightness": 101}],
        )
    assert ble.writes == before


async def test_over_budget_schedule_and_curve_skip_storage_write(tmp_path: Path) -> None:
    """Over-budget replacements fail before writing 'writing' to storage."""
    ble = ScriptedResponder()
    peripheral = (LIGHT, "DYWPRO60-test", ble)
    async with _running_ha(tmp_path, peripheral) as ha:
        entry = await _add_device(ha, LIGHT)
        curve = {"0": [[480, 140], [540, 50]]}
        await _call(ha, DOMAIN, "set_auto_curve", entry_id=entry.entry_id, curve=curve)
        await ha.data[DOMAIN][entry.entry_id].light_schedule.async_flush()
        path = tmp_path / ".storage" / f"chihiros_light_controls_{LIGHT.lower().replace(':', '_')}"
        before_bytes = path.read_bytes()
        before_mtime = path.stat().st_mtime_ns
        before_writes = list(ble.writes)

        with pytest.raises(HomeAssistantError, match="exceed power limit"):
            await _call(
                ha,
                DOMAIN,
                "set_schedule",
                entry_id=entry.entry_id,
                periods=[
                    {
                        "start": "08:00",
                        "end": "17:00",
                        "levels": {"red": 140, "green": 140, "blue": 140, "white": 140},
                    }
                ],
            )
        with pytest.raises(HomeAssistantError, match="exceed power limit"):
            await _call(
                ha,
                DOMAIN,
                "set_auto_curve",
                entry_id=entry.entry_id,
                curve={str(channel): [[480, 140]] for channel in range(4)},
            )
        assert ble.writes == before_writes
        assert path.stat().st_mtime_ns == before_mtime
        assert path.read_bytes() == before_bytes
