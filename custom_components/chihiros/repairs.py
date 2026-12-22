"""Repairs platform: expose the dosing pump calibration wizard as a repair.

Home Assistant never opens a config-flow dialog that was started outside the
frontend, so a "Calibrate pump" button press alone would look like a no-op.
Instead the button raises a fixable repairs issue (see
``calibration_flow.async_start_calibration_issue``); the frontend surfaces it
as a clickable notification and opening it runs the wizard dialog directly —
the same core pattern used e.g. by unifiprotect.
"""

from __future__ import annotations

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant

from .calibration_flow import ChihirosCalibrationRepairFlow


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the calibration wizard flow for one repair issue."""
    del issue_id  # the issue id is only bookkeeping; the wizard reads its data
    entry_id = str(data["entry_id"]) if data and data.get("entry_id") else None
    return ChihirosCalibrationRepairFlow(entry_id)
