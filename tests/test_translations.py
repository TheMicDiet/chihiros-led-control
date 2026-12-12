"""The translation files carry every translated entity name."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_translations.py"


def test_translation_files_are_in_sync() -> None:
    """Run ``scripts/sync_translations.py`` after changing ``names.py``."""
    spec = importlib.util.spec_from_file_location("sync_translations", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for path, content in module.expected_files().items():
        assert path.read_text(encoding="utf-8") == content, path.name
