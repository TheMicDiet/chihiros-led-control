"""Validate Home Assistant translation JSON files directly."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT = REPO_ROOT / "custom_components" / "chihiros"
TRANSLATIONS = COMPONENT / "translations"
FRONTEND_LOCALES = REPO_ROOT / "frontend" / "locales"
COMPLETE_LANGUAGES = {"de.json", "hu.json"}
PLACEHOLDER_RE = re.compile(r"\{[a-z0-9_]+\}")


def _load_translation(path: Path) -> dict[str, Any]:
    """Load a translation file and verify its root is a JSON object."""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path.name
    return data


def _collect_strings(value: Any, prefix: str = "") -> tuple[dict[str, str], dict[str, int]]:
    """Flatten nested translation dicts and lists to strings plus recorded list lengths."""
    strings: dict[str, str] = {}
    list_lengths: dict[str, int] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            sub_strings, sub_lengths = _collect_strings(item, f"{prefix}.{key}" if prefix else key)
            strings.update(sub_strings)
            list_lengths.update(sub_lengths)
    elif isinstance(value, list):
        list_lengths[prefix] = len(value)
        for index, item in enumerate(value):
            sub_strings, sub_lengths = _collect_strings(item, f"{prefix}[{index}]")
            strings.update(sub_strings)
            list_lengths.update(sub_lengths)
    else:
        assert isinstance(value, str) and value.strip(), prefix
        assert "[%key:" not in value, prefix
        strings[prefix] = value
    return strings, list_lengths


def _leaf_strings(data: dict[str, Any]) -> dict[str, str]:
    """Flatten nested translation dicts to dotted keys with non-empty string values."""
    strings, list_lengths = _collect_strings(data)
    assert not list_lengths, f"Unexpected list in HA translation: {sorted(list_lengths)}"
    return strings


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


def _check_locale_subset(
    name: str,
    localized: dict[str, str],
    english: dict[str, str],
    *,
    require_complete: bool,
) -> None:
    """Assert no unknown keys, matching placeholders, and completeness for maintained locales."""
    assert set(localized) <= set(english), name
    if require_complete:
        assert set(localized) == set(english), name
    for key, text in localized.items():
        assert set(PLACEHOLDER_RE.findall(text)) == set(PLACEHOLDER_RE.findall(english[key])), (name, key)


def test_translation_files_match_english_keys() -> None:
    """Maintained HA locales match ``en.json``; partial locales use valid subsets and placeholders."""
    english = _leaf_strings(_load_translation(TRANSLATIONS / "en.json"))
    for path in sorted(TRANSLATIONS.glob("*.json")):
        if path.name == "en.json":
            continue
        data = {key: value for key, value in _load_translation(path).items() if key != "services"}
        localized = _leaf_strings(data)
        _check_locale_subset(path.name, localized, english, require_complete=path.name in COMPLETE_LANGUAGES)


def test_frontend_locales_match_ha_languages_and_english_keys() -> None:
    """Maintained card locales match ``en.json``; partial locales fall back cleanly per key."""
    ha_languages = {path.name for path in TRANSLATIONS.glob("*.json")}
    frontend_languages = {path.name for path in FRONTEND_LOCALES.glob("*.json")}
    assert {"en.json", *COMPLETE_LANGUAGES} <= frontend_languages <= ha_languages
    en_strings, en_lengths = _collect_strings(_load_translation(FRONTEND_LOCALES / "en.json"))
    for path in sorted(FRONTEND_LOCALES.glob("*.json")):
        if path.name == "en.json":
            continue
        strings, lengths = _collect_strings(_load_translation(path))
        complete = path.name in COMPLETE_LANGUAGES
        if complete:
            assert lengths == en_lengths, path.name
        else:
            for list_key, length in lengths.items():
                assert length == en_lengths.get(list_key), (path.name, list_key)
        _check_locale_subset(path.name, strings, en_strings, require_complete=complete)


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
