"""Regressions for dosing history and persisted accounting."""

from datetime import timedelta

import pytest

pytest.importorskip("homeassistant")

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers.storage import Store  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402

from custom_components.chihiros.container import PumpScheduleConfig, PumpScheduleDraft  # noqa: E402
from custom_components.chihiros.dose_history import DoseHistory  # noqa: E402
from custom_components.chihiros.dosing import (  # noqa: E402
    CALIBRATION_STORAGE_KEY,
    PROGRAMMING_STORAGE_KEY,
    DosingCalibrationTracker,
    DosingDailyTotals,
    DosingProgrammingTracker,
    ScheduledDose,
)

pytestmark = [pytest.mark.homeassistant, pytest.mark.component]


async def test_persisted_dosing_migration_calibration_and_container_accounting(tmp_path):
    """Legacy alert migration, non-ASCII calibration keys, idle checkpoints, and container baselines work."""
    hass = HomeAssistant(str(tmp_path))

    prog_key = f"{PROGRAMMING_STORAGE_KEY}_aa_bb"
    await Store(hass, 1, prog_key, atomic_writes=True).async_save(
        {"channels": {"0": {"active": False, "volume_alert": False}}}
    )
    tracker = DosingProgrammingTracker(hass, "AA:BB")
    await tracker.async_load()
    assert tracker.channel_record(0) == {"active": False} and tracker.volume_alert(0) is False
    assert (await Store(hass, 1, prog_key).async_load())["channels"] == {"0": {"active": False}}
    again = DosingProgrammingTracker(hass, "AA:BB")
    await again.async_load()
    assert again.channel_record(0) == {"active": False} and again.volume_alert(0) is False

    cal_key = f"{CALIBRATION_STORAGE_KEY}_aa_bb"
    await Store(hass, 1, cal_key).async_save(
        {
            "channels": {
                "²": {"calibrated": "2026-01-01T00:00:00+00:00"},
                "1": {"calibrated": "2026-01-02T00:00:00+00:00"},
            }
        }
    )
    calibration = DosingCalibrationTracker(hass, "AA:BB")
    await calibration.async_load()
    assert (
        calibration.calibrated_at(1).isoformat() == "2026-01-02T00:00:00+00:00" and calibration.calibrated_at(0) is None
    )

    totals = DosingDailyTotals(hass, "AA:BB")
    await totals.async_load()
    now = dt_util.utcnow()
    await totals.async_add_scheduled([], now)
    await totals.async_add_scheduled([], now + timedelta(minutes=1))
    assert totals.estimated_until == now + timedelta(minutes=1)
    totals.containers.async_observe([5000])
    assert totals.containers.channel(0).last_counter_ul is None
    await totals.containers.async_set_size(0, 100)
    totals.containers.async_observe([6000])
    totals.containers.async_observe([7000])
    assert totals.containers.remaining_ml(0) == 99
    await totals.async_add_scheduled([ScheduledDose(0, now, 2)], now + timedelta(minutes=2))
    assert totals.scheduled_lifetime_ml(0) == 2
    await totals.async_close()


def test_dose_history_encoding_changes_and_corrupt_draft_fallbacks():
    """Encoding changes split runnable periods, stale starts prune, and corrupt drafts fall back."""
    now = dt_util.utcnow().timestamp()
    history = DoseHistory(legacy_pump=True)
    record = {"active": True, "mode": "single", "frequency": 1, "frequency_sunday_first": True}
    assert history.load(
        {
            "channels": {"0": record, "1": {"active": False}},
            "schedule_started": {"0": now - 60, "1": now - 60, "9": now - 60},
        }
    )
    assert set(history.as_dict()["schedule_started"]) == {"0"}
    history.update(0, {"monday_first_settings_written": True})
    periods = list(history.runnable(now - 120, dt_util.utcnow().timestamp() + 1))
    assert len(periods) == 2
    assert periods[0].record.get("monday_first_settings_written") is None
    assert periods[1].record["monday_first_settings_written"] is True

    assert PumpScheduleDraft.from_dict({"dose_time": "not a time"}).dose_time == "09:00"
    assert PumpScheduleConfig.from_dict({"minute": True}).minute == 0
