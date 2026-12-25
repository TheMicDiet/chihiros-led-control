"""Validate Home Assistant translation JSON files directly."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "chihiros"
TRANSLATIONS = COMPONENT / "translations"
PLACEHOLDER_RE = re.compile(r"\{[a-z0-9_]+\}")


def _load_translation(path: Path) -> dict[str, Any]:
    """Load a translation file and verify its root is a JSON object."""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path.name
    return data


def _leaf_strings(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten nested translation dicts to dotted keys with non-empty string values."""
    leaves: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            leaves.update(_leaf_strings(value, path))
        else:
            assert isinstance(value, str) and value.strip(), path
            assert "[%key:" not in value, path
            leaves[path] = value
    return leaves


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
    """Service translations stay aligned with ``services.yaml`` without English duplication."""
    defined = _services_yaml_fields()
    assert "services" not in _load_translation(TRANSLATIONS / "en.json"), "en.json"
    for path in sorted(TRANSLATIONS.glob("*.json")):
        data = _load_translation(path)
        translated = data.get("services", {})
        assert set(translated) <= set(defined), path.name
        for service, payload in translated.items():
            assert set(payload.get("fields", {})) <= defined[service], (path.name, service)
        assert "cannot_connect" in data["issues"]["calibrate_pump"]["fix_flow"]["error"], path.name
    for language in ("de.json", "hu.json"):
        translated = _load_translation(TRANSLATIONS / language)["services"]
        assert set(translated) == set(defined), language


def test_translation_files_match_english_keys() -> None:
    """Every translation matches ``en.json`` keys and format placeholders."""
    english = _leaf_strings(_load_translation(TRANSLATIONS / "en.json"))
    for path in sorted(TRANSLATIONS.glob("*.json")):
        if path.name == "en.json":
            continue
        data = {key: value for key, value in _load_translation(path).items() if key != "services"}
        localized = _leaf_strings(data)
        assert set(localized) == set(english), path.name
        for key, en_text in english.items():
            assert set(PLACEHOLDER_RE.findall(localized[key])) == set(PLACEHOLDER_RE.findall(en_text)), (path.name, key)


def test_container_size_and_override_translations() -> None:
    """Translations drop pump_schedule_days and retain container size and CO2 override names."""
    expected = {
        "en.json": ("Pump {pump} container size", "CO2 temporary override"),
        "hu.json": ("{pump}. pumpa: tartály mérete", "CO2 ideiglenes felülbírálás"),
        "de.json": ("Pumpe {pump}: Behältervolumen", "Temporäre CO2-Übersteuerung"),
    }
    for filename, (container_size, override) in expected.items():
        entity = _load_translation(TRANSLATIONS / filename)["entity"]
        assert "pump_schedule_days" not in entity.get("select", {}), filename
        assert entity["number"]["pump_container_size"]["name"] == container_size
        assert entity["sensor"]["co2_temporary_override"]["name"] == override
