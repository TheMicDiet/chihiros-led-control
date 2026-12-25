"""The translation files carry every translated entity name."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT = REPO_ROOT / "custom_components" / "chihiros"
SCRIPT = REPO_ROOT / "scripts" / "sync_translations.py"


def _services_yaml_fields() -> dict[str, set[str]]:
    """Extract service and field names from ``services.yaml`` without requiring PyYAML."""
    services: dict[str, set[str]] = {}
    current: str | None = None
    in_fields = False
    for line in (COMPONENT / "services.yaml").read_text(encoding="utf-8").splitlines():
        if match := re.match(r"^([a-z0-9_]+):$", line):
            current = match.group(1)
            services[current] = set()
            in_fields = False
        elif current is not None and line == "  fields:":
            in_fields = True
        elif current is not None and in_fields and re.match(r"^  [a-z0-9_]+:", line):
            in_fields = False
        elif current is not None and in_fields and (field := re.match(r'^    "?([a-z0-9_]+)"?:$', line)):
            services[current].add(field.group(1))
    return services


def test_service_translations_match_services_yaml() -> None:
    """Service translations stay aligned with ``services.yaml`` without partial English duplication."""
    defined = _services_yaml_fields()
    for path in (COMPONENT / "strings.json", COMPONENT / "translations" / "en.json"):
        assert "services" not in json.loads(path.read_text(encoding="utf-8")), path.name
    for path in sorted((COMPONENT / "translations").glob("*.json")):
        translated = json.loads(path.read_text(encoding="utf-8")).get("services", {})
        assert set(translated) <= set(defined), path.name
        for service, payload in translated.items():
            assert set(payload.get("fields", {})) <= defined[service], (path.name, service)
    german = json.loads((COMPONENT / "translations" / "de.json").read_text(encoding="utf-8"))["services"]
    assert set(german) == set(defined)
    hungarian = json.loads((COMPONENT / "translations" / "hu.json").read_text(encoding="utf-8"))["services"]
    assert set(hungarian) == set(defined)
    for path in (
        COMPONENT / "strings.json",
        COMPONENT / "translations" / "en.json",
        COMPONENT / "translations" / "de.json",
        COMPONENT / "translations" / "hu.json",
    ):
        fix_flow = json.loads(path.read_text(encoding="utf-8"))["issues"]["calibrate_pump"]["fix_flow"]
        assert "cannot_connect" in fix_flow["error"], path.name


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


def test_container_size_and_override_translations() -> None:
    """Translations drop pump_schedule_days and retain container size and CO2 override names."""
    files = _expected_files()
    expected = {
        "strings.json": ("Pump {pump} container size", "CO2 temporary override"),
        "en.json": ("Pump {pump} container size", "CO2 temporary override"),
        "hu.json": ("{pump}. pumpa: tartály mérete", "CO2 ideiglenes felülbírálás"),
        "de.json": ("Pumpe {pump}: Behältervolumen", "Temporäre CO2-Übersteuerung"),
    }
    for path, content in files.items():
        entity = json.loads(content)["entity"]
        assert "pump_schedule_days" not in entity.get("select", {})
        container_size, override = expected[path.name]
        assert entity["number"]["pump_container_size"]["name"] == container_size
        assert entity["sensor"]["co2_temporary_override"]["name"] == override
