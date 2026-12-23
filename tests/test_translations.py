"""The translation files carry every translated entity name."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_translations.py"


def _expected_files() -> dict[Path, str]:
    spec = importlib.util.spec_from_file_location("sync_translations", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.expected_files()


def test_translation_files_are_in_sync() -> None:
    """Run ``scripts/sync_translations.py`` after changing the translation catalog."""
    for path, content in _expected_files().items():
        assert path.read_text(encoding="utf-8") == content, path.name


def test_generated_day_options_and_override_translations() -> None:
    """Generated translations retain weekday labels and the CO2 override name in every language."""
    files = _expected_files()
    expected = {
        "strings.json": ("Monday", "Mon, Wed, Fri", "CO2 temporary override"),
        "en.json": ("Monday", "Mon, Wed, Fri", "CO2 temporary override"),
        "hu.json": ("Hétfő", "H, Sze, P", "CO2 ideiglenes felülbírálás"),
        "de.json": ("Montag", "Mo, Mi, Fr", "Temporäre CO2-Übersteuerung"),
    }
    for path, content in files.items():
        entity = json.loads(content)["entity"]
        labels = entity["select"]["pump_schedule_days"]["state"]
        monday, alternate_days, override = expected[path.name]
        assert len(labels) == 127
        assert labels["monday"] == monday
        assert labels["mon_wed_fri"] == alternate_days
        assert entity["sensor"]["co2_temporary_override"]["name"] == override
