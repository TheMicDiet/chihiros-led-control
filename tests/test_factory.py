"""Tests for Chihiros device model detection and factory helpers."""

from __future__ import annotations

import asyncio

import pytest

from chihiros_led_control import ChihirosDosingPump, ChihirosFan, ChihirosMagStirrer
from chihiros_led_control.exceptions import UnsupportedDeviceError
from chihiros_led_control.factory import (
    create_device,
    detect_model,
    needs_device_type,
    resolve_model,
)
from chihiros_led_control.models import DeviceKind, LedFeature, LedProtocol
from chihiros_led_control.registry import FALLBACK

pytestmark = pytest.mark.unit


class FakeBLEDevice:
    """Small BLEDevice stand-in for factory tests."""

    def __init__(self, name: str | None = None) -> None:
        """Create a fake BLE device."""
        self.name = name
        self.address = "AA:BB:CC:DD:EE:FF"


def test_direct_family_constructors_use_matching_metadata() -> None:
    """Public family constructors default to their matching device profiles."""
    assert ChihirosDosingPump(FakeBLEDevice()).device_kind is DeviceKind.DOSING_PUMP  # type: ignore[arg-type]
    assert ChihirosFan(FakeBLEDevice()).device_kind is DeviceKind.FAN  # type: ignore[arg-type]
    assert ChihirosMagStirrer(FakeBLEDevice()).device_kind is DeviceKind.MAG_STIRRER  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["DYFAN1234567890", "DYNFAN1234567890"])
def test_factory_created_fan_uses_fan_client(name: str) -> None:
    """Standalone cooling fan advertisements construct ChihirosFan."""
    device = create_device(FakeBLEDevice(name))  # type: ignore[arg-type]
    assert isinstance(device, ChihirosFan)
    assert device.device_kind is DeviceKind.FAN
    assert device.model_name == "Cooling Fan"


def test_detect_model_wrgb2_generation_split() -> None:
    """WRGB2 new-gen codes are SeaLed; legacy DYWRGB is BleLed."""
    assert detect_model("DYWRGB1234567890").spec.protocol is not LedProtocol.SEA_LED
    # DYN-prefixed new gen (length suffixes are light sizes): SeaLed
    for name in (
        "DYNT901234567890",
        "DYNW301234567890",
        "DYNW451234567890",
        "DYNW601234567890",
        "DYNW901234567890",
        "DYNW120CDA1ECD07A4D",
        "DYNW12P1234567890",
        "DYNWRGB1234567890",
    ):
        model = detect_model(name)
        assert model.name == "WRGB II"
        assert model.spec.protocol is LedProtocol.SEA_LED
        assert needs_device_type(name) is False


def test_detect_model_new_gen_families_are_sea_led() -> None:
    """Pro/Slim/Universal/C II/C II RGB are SeaLed (length suffix = light size)."""
    sea_led_cases = {
        "DYWPRO301234567890": "WRGB II Pro",
        "DYWPRO901234567890": "WRGB II Pro",
        "DYWPR1201234567890": "WRGB II Pro",
        "DYSILN1234567890": "WRGB II Slim",
        "DYSL301234567890": "WRGB II Slim",
        "DYSL120-short": "WRGB II Slim",
        "DYNC2N1234567890": "C II",
        "DYNCRGP1234567890": "C II RGB",
        "DYNCRGB1234567890": "C II RGB",
        "DYU5501234567890": "Universal WRGB",
        "DYU15001234567890": "Universal WRGB",
    }
    for name, expected in sea_led_cases.items():
        model = detect_model(name)
        assert model.name == expected
        assert model.spec.protocol is LedProtocol.SEA_LED, name
    # WRGB VIVID III: device_type "NewVivid3" is not in {BleLed, NewBleLed},
    # so _judgeNewLed sets field_147 true → SeaLed family (binary-verified).
    assert detect_model("DYVVD31234567890").spec.protocol is LedProtocol.SEA_LED


def test_detect_model_matches_wrgb_vivid_iii_prefix() -> None:
    """Model detection matches WRGB VIVID III advertisements and enables fan support."""
    model = detect_model("DYVVD3CDA1ECD07A4D")

    assert model.name == "WRGB VIVID III"
    assert dict(model.color_channels) == {"white": 3, "red": 0, "green": 1, "blue": 2}
    assert LedFeature.FAN in model.spec.features


def test_unknown_model_needs_device_type() -> None:
    """Unknown models use fallback metadata and need a type."""
    assert detect_model("UNKNOWN").fallback is True
    assert needs_device_type("UNKNOWN") is True


def test_commander_model_needs_device_type() -> None:
    """Legacy Commander 1 (unknown layout) still asks for a generic type."""
    assert needs_device_type("DYCOM123456789") is True


def test_resolve_fallback_device_type() -> None:
    """Fallback models resolve to a generic device type."""
    model = resolve_model("UNKNOWN", FALLBACK, "rgb")

    assert model.name == "Generic RGB"
    assert dict(model.color_channels) == {"red": 0, "green": 1, "blue": 2}


def test_factory_created_device_uses_generic_wrgb_model() -> None:
    """Factory-created devices expose generic WRGB metadata."""

    async def create() -> tuple[str, dict[str, int]]:
        device = create_device(FakeBLEDevice("UNKNOWN"), device_type="wrgb")  # type: ignore[arg-type]
        return device.model_name, device.colors

    model_name, colors = asyncio.run(create())

    assert model_name == "Generic WRGB"
    assert colors == {"white": 3, "red": 0, "green": 1, "blue": 2}


@pytest.mark.parametrize("prefix", ["DYNCO2", "DYNSCO2"])
def test_factory_created_new_co2_uses_co2_client(prefix: str) -> None:
    """New/Smart CO2 devices construct ChihirosCo2Controller with linked CO2 support."""
    device = create_device(FakeBLEDevice(f"{prefix}-123"))  # type: ignore[arg-type]

    assert device.device_kind is DeviceKind.CO2_CONTROLLER
    assert device.model_name == "CO2 Controller"
    assert device.supports_linked_co2 is True


def test_factory_rejects_known_unsupported_devices() -> None:
    """Unsupported chiller devices cannot be constructed as fallback LED clients."""

    async def create() -> None:
        create_device(FakeBLEDevice("DYCHIL-123"))  # type: ignore[arg-type]

    with pytest.raises(UnsupportedDeviceError, match="Unsupported Chihiros device"):
        asyncio.run(create())


def test_factory_created_dosing_pump_uses_dosing_client() -> None:
    """Every pump alias resolves matching metadata and the dosing client class."""
    for name in ("DYDOSE1234567890", "DYNDOSCDA1ECD07A4D"):
        device = create_device(FakeBLEDevice(name))  # type: ignore[arg-type]

        assert isinstance(device, ChihirosDosingPump)
        assert device.device_kind is DeviceKind.DOSING_PUMP
        assert device.model_name == "Dosing Pump"


def test_detect_model_matches_rgb_aplus_prefixes() -> None:
    """RGB+APLUS advertisements (old and new generation) resolve to a 3-channel RGB model."""
    for name in ("DYARGB1234567890", "DYRGBA+1234567890", "DYRGBA1234567890", "DYNARGB1234567890"):
        model = detect_model(name)

        assert model.name == "RGB+APLUS"
        assert dict(model.color_channels) == {"red": 0, "green": 1, "blue": 2}


def test_detect_model_matches_rgb_vivid_prefixes() -> None:
    """RGB VIVID and RGB VIVID II advertisements resolve to RGB models.

    DYRGBV is NewBleLed device_type; DYNVVD/DYNV are SeaLed (2.8.59 registry
    "RGB VIVID2"), which selects the [ch, hour, minute, level] auto-point form.
    """
    assert detect_model("DYREE1234567890").name == "RGB VIVID"
    dyrgbv = detect_model("DYRGBV1234567890")
    assert dyrgbv.name == "RGB VIVID II"
    assert dict(dyrgbv.color_channels) == {"red": 0, "green": 1, "blue": 2}
    assert dyrgbv.spec.protocol is not LedProtocol.SEA_LED
    for name in ("DYNVVD1234567890", "DYNV1234567890"):
        model = detect_model(name)

        assert model.name == "RGB VIVID II"
        assert dict(model.color_channels) == {"red": 0, "green": 1, "blue": 2}
        assert model.spec.protocol is LedProtocol.SEA_LED


def test_detect_model_matches_single_channel_white_prefixes() -> None:
    """A series, New C, and Commander X are single-channel white devices."""
    assert dict(detect_model("DYA1234567890").color_channels) == {"white": 0}
    assert detect_model("DYA1234567890").name == "A Series"
    assert detect_model("DYC1234567890").name == "New C"
    assert dict(detect_model("DYNC2CDA1ECD07A4D").color_channels) == {"white": 0}
    assert detect_model("DYONE1234567890").name == "Commander X"


def test_detect_model_rejects_unsupported_short_prefix_collisions() -> None:
    """A chiller must not be classified as a New C light."""
    assert detect_model("DYCHIL-123") is FALLBACK


def test_detect_model_matches_x300_two_channel_prefix() -> None:
    """X300 is a two-channel white plus warm device."""
    model = detect_model("DYTWO1234567890")

    assert model.name == "X300"
    assert dict(model.color_channels) == {"white": 0, "warm": 1}


def test_detect_model_matches_sea_led_prefix() -> None:
    """SEA_LED is a four-channel WRGB device."""
    model = detect_model("DYSEA1234567890")

    assert model.name == "SEA_LED"
    assert dict(model.color_channels) == {"white": 3, "red": 0, "green": 1, "blue": 2}


def test_detect_model_matches_new_gen_commander_prefix() -> None:
    """Commander 4 auto-detects its verified 4-channel layout (no generic type prompt)."""
    dyled = detect_model("DYLED1234567890")
    assert dyled.name == "Commander 4"
    assert dict(dyled.color_channels) == {"white": 3, "red": 0, "green": 1, "blue": 2}
    assert dyled.needs_device_type is False
    assert dyled.spec.protocol is not LedProtocol.SEA_LED  # BleLed device_type → [ch, minutes/30, level] auto points

    dynled = detect_model("DYNLED1234567890")
    assert dynled.name == "Commander 4"
    assert dict(dynled.color_channels) == {"white": 3, "red": 0, "green": 1, "blue": 2}
    assert needs_device_type("DYNLED1234567890") is False
    assert dynled.spec.protocol is LedProtocol.SEA_LED  # SeaLed device_type → [ch, hour, minute, level] auto points
