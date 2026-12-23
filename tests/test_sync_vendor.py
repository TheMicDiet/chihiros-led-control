"""The vendor-sync command against a temporary on-disk package tree."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.component
SYNC_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_vendor.py"


def test_vendor_sync_and_check(tmp_path: Path) -> None:
    """Sync ships only runtime files; check detects a stale install without rewriting it."""
    script = tmp_path / "scripts" / SYNC_SCRIPT.name
    script.parent.mkdir()
    shutil.copyfile(SYNC_SCRIPT, script)
    source = tmp_path / "src" / "chihiros_led_control"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "cli.py").touch()
    (source / "testing.py").touch()
    vendor = tmp_path / "custom_components" / "chihiros" / "vendor" / "chihiros_led_control"

    command = [sys.executable, str(script)]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=5)
    assert [file.name for file in vendor.iterdir()] == ["__init__.py"]
    subprocess.run([*command, "--check"], check=True, capture_output=True, text=True, timeout=5)

    (source / "__init__.py").write_text("VALUE = 2\n", encoding="utf-8")
    result = subprocess.run([*command, "--check"], check=False, capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert "changed: __init__.py" in result.stdout
    assert (vendor / "__init__.py").read_text(encoding="utf-8") == "VALUE = 1\n"


@pytest.mark.parametrize("extra", ["cli.py", "testing.py", "PKG-INFO", "unexpected.egg-info"])
def test_check_rejects_excluded_vendor_entries(tmp_path: Path, extra: str) -> None:
    """Forbidden runtime entries must not hide behind source-side exclusions."""
    script = tmp_path / "scripts" / SYNC_SCRIPT.name
    script.parent.mkdir()
    shutil.copyfile(SYNC_SCRIPT, script)
    source = tmp_path / "src" / "chihiros_led_control"
    source.mkdir(parents=True)
    (source / "__init__.py").touch()
    vendor = tmp_path / "custom_components" / "chihiros" / "vendor" / "chihiros_led_control"
    vendor.mkdir(parents=True)
    (vendor / "__init__.py").touch()
    (vendor / extra).touch()
    result = subprocess.run([sys.executable, str(script), "--check"], capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert extra in result.stdout


@pytest.mark.parametrize("extra", ["cli.py", "testing.py", "PKG-INFO"])
def test_check_rejects_forbidden_entries_on_both_sides_nested(tmp_path: Path, extra: str) -> None:
    """Excluded source entries must still be diagnosed when also present in a nested vendor package."""
    script = tmp_path / "scripts" / SYNC_SCRIPT.name
    script.parent.mkdir()
    shutil.copyfile(SYNC_SCRIPT, script)
    source = tmp_path / "src" / "chihiros_led_control" / "nested"
    vendor = tmp_path / "custom_components" / "chihiros" / "vendor" / "chihiros_led_control" / "nested"
    source.mkdir(parents=True)
    vendor.mkdir(parents=True)
    (source / extra).touch()
    (vendor / extra).touch()
    result = subprocess.run([sys.executable, str(script), "--check"], capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert f"forbidden in vendor: nested/{extra}" in result.stdout


def test_check_reports_file_directory_mismatch(tmp_path: Path) -> None:
    """A runtime module replaced by a directory is not a synchronized package."""
    script = tmp_path / "scripts" / SYNC_SCRIPT.name
    script.parent.mkdir()
    shutil.copyfile(SYNC_SCRIPT, script)
    source = tmp_path / "src" / "chihiros_led_control"
    source.mkdir(parents=True)
    (source / "device.py").touch()
    vendor = tmp_path / "custom_components" / "chihiros" / "vendor" / "chihiros_led_control"
    (vendor / "device.py").mkdir(parents=True)
    result = subprocess.run([sys.executable, str(script), "--check"], capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert "type mismatch: device.py" in result.stdout
