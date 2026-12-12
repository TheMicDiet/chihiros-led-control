"""Tests that the Home Assistant manifest covers all advertised model codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chihiros_led_control.registry import SUPPORTED_MODELS

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "custom_components" / "chihiros" / "manifest.json"


def _manifest_local_name_prefixes() -> list[str]:
    """Return the local_name matcher prefixes from the HA manifest."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return [matcher["local_name"].removesuffix("*") for matcher in manifest["bluetooth"] if "local_name" in matcher]


def test_manifest_bluetooth_matchers_follow_app_prefix_discovery() -> None:
    """The manifest matches only the device families this repository supports.

    Home Assistant rejects local name matchers shorter than three literal
    characters, and the vendor app scans by `DY*` prefix. To avoid surfacing
    unsupported Chihiros families (CO2 controllers, chillers, fans, gateways,
    power outlets) in discovery, the manifest pins one matcher per supported
    family instead of using broad `DY?*` buckets.
    """
    prefixes = _manifest_local_name_prefixes()
    assert all(len(prefix) >= 3 for prefix in prefixes)
    codes = [code for model in SUPPORTED_MODELS for code in model.advertised_codes]
    assert all(any(code.startswith(prefix) for code in codes) for prefix in prefixes)
    missing = [code for code in codes if not any(code.startswith(prefix) for prefix in prefixes)]
    assert not missing, f"model codes missing from manifest.json bluetooth matchers: {missing}"


def test_manifest_bluetooth_matchers_exclude_unsupported_families() -> None:
    """Unsupported Chihiros families are not discovered by name.

    ``DYCHIL`` and ``DYCO2`` are unavoidably matched by ``DYC*``.
    Other unsupported families must not be matched.
    """
    prefixes = _manifest_local_name_prefixes()
    unavoidable = {"DYCHIL", "DYCO2"}
    unsupported = (
        "DYCHIL",  # chiller
        "DYCO2",  # CO2 controller
        "DYECO",  # eco device
        "DYFAN",  # cooling fan
        "DYGATE",  # gateway
        "DYPWR",  # power outlet
        "DYPWSK",  # power socket
        "DYNDOC",  # doctor
        "DYNFAN",  # new-gen cooling fan
        "DYNGATE",  # new-gen gateway
        "DYNCO2",  # new-gen CO2
        "DYNSCO2",  # smart CO2
        "DYLITE",  # unsupported light
        "DYSET",  # unknown accessory
        "DYTEST",  # test device
    )
    matched = {name for name in unsupported if any(name.startswith(prefix) for prefix in prefixes)}
    assert matched == unavoidable
