#!/usr/bin/env python3
"""Write the ``entity`` sections of the integration's translation files from ``names.py``."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENT = REPO_ROOT / "custom_components" / "chihiros"


def _load_names():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("chihiros_names", COMPONENT / "names.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def expected_files() -> dict[Path, str]:
    """Return each translation file's expected content."""
    names = _load_names()
    files: dict[Path, str] = {}
    # (language, indent, sort keys) as each file has always been formatted.
    targets = {
        COMPONENT / "strings.json": ("en", 2, False),
        COMPONENT / "translations" / "en.json": ("en", 4, False),
        COMPONENT / "translations" / "hu.json": ("hu", 4, False),
    }
    for path, (language, indent, sort_keys) in targets.items():
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data["entity"] = names.translation_entities(language)
        files[path] = json.dumps(data, ensure_ascii=False, indent=indent, sort_keys=sort_keys) + "\n"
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
