#!/usr/bin/env python3
"""Write the ``entity`` sections of the integration's translation files from the catalog."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT = REPO_ROOT / "custom_components" / "chihiros"


def _load_data(name: str, path: Path) -> ModuleType:
    """Load a standalone data module without importing the Home Assistant integration."""
    spec = importlib.util.spec_from_file_location(f"chihiros_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# Full names for single days, abbreviations for combinations (Monday first).
_WEEKDAY_LABELS = {
    "monday": (("Monday", "Hétfő", "Montag"), ("Mon", "H", "Mo")),
    "tuesday": (("Tuesday", "Kedd", "Dienstag"), ("Tue", "K", "Di")),
    "wednesday": (("Wednesday", "Szerda", "Mittwoch"), ("Wed", "Sze", "Mi")),
    "thursday": (("Thursday", "Csütörtök", "Donnerstag"), ("Thu", "Cs", "Do")),
    "friday": (("Friday", "Péntek", "Freitag"), ("Fri", "P", "Fr")),
    "saturday": (("Saturday", "Szombat", "Samstag"), ("Sat", "Szo", "Sa")),
    "sunday": (("Sunday", "Vasárnap", "Sonntag"), ("Sun", "V", "So")),
}


def _day_labels() -> dict[str, tuple[str, str, str]]:
    options = _load_data("pump_weekdays", COMPONENT / "pump_weekdays.py").PUMP_DAY_OPTIONS
    special = {
        "everyday": ("Every day", "Minden nap", "Täglich"),
        "weekdays": ("Weekdays", "Hétköznap", "Montag bis Freitag"),
        "weekend": ("Weekend", "Hétvége", "Wochenende"),
        **{day: values[0] for day, values in _WEEKDAY_LABELS.items()},
    }
    labels = {}
    for key, option in options.items():
        if key in special:
            labels[key] = special[key]
        else:
            by_language = zip(*(_WEEKDAY_LABELS[day][1] for day in option.days), strict=True)
            labels[key] = tuple(", ".join(parts) for parts in by_language)
    return labels


def expected_files() -> dict[Path, str]:
    """Return each translation file's expected content."""
    names = _load_data("names", REPO_ROOT / "scripts" / "translation_names.py")
    day_labels = _day_labels()
    files: dict[Path, str] = {}
    targets = {
        COMPONENT / "strings.json": ("en", 2),
        **{COMPONENT / "translations" / f"{language}.json": (language, 4) for language in names.LANGUAGES},
    }
    for path, (language, indent) in targets.items():
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data["entity"] = names.translation_entities(language, day_labels)
        files[path] = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    return files


def main() -> int:
    """Write, or with ``--check`` verify, the translation files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if a file is out of date")
    args = parser.parse_args()
    stale = []
    for path, content in expected_files().items():
        if path.exists() and path.read_text(encoding="utf-8") == content:
            continue
        stale.append(path)
        if not args.check:
            path.write_text(content, encoding="utf-8")
    if args.check and stale:
        print("Out of date: " + ", ".join(str(path.relative_to(REPO_ROOT)) for path in stale))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
