"""Tests for Chihiros device model detection and factory helpers."""

from __future__ import annotations

import pytest

from chihiros_led_control import ChihirosDosingPump, ChihirosFan, ChihirosMagStirrer
from chihiros_led_control.exceptions import UnsupportedDeviceError
from chihiros_led_control.factory import create_device, detect_model, needs_device_type, resolve_model
from chihiros_led_control.models import DeviceKind, LedFeature, LedLevelScale, LedProtocol
from chihiros_led_control.registry import FALLBACK

pytestmark = pytest.mark.unit


class FakeBLEDevice:
    """Small BLEDevice stand-in for factory tests."""

    def __init__(self, name: str | None = None) -> None:
        """Create a fake BLE device."""
        self.name = name
        self.address = "AA:BB:CC:DD:EE:FF"


def _assert_sea_led_families() -> None:
    """Verify new-generation SeaLed model prefixes and WRGB2 generation split."""
    assert detect_model("DYWRGB1234567890").spec.protocol is not LedProtocol.SEA_LED
    sea_led_cases = {
        "DYNT901234567890": "WRGB II",
        "DYNW301234567890": "WRGB II",
        "DYNW451234567890": "WRGB II",
        "DYNW601234567890": "WRGB II",
        "DYNW901234567890": "WRGB II",
        "DYNW120CDA1ECD07A4D": "WRGB II",
        "DYNW12P1234567890": "WRGB II",
        "DYNWRGB1234567890": "WRGB II",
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
        "DYMNC1234567890": "Magnetic Light 2",
        "DYNXSP1234567890": "VIVID mini",
        "DYFISHDL1234567890": "FSeries",
        "DYOFIS1234567890": "FSeries",
        "DYLITE1234567890": "LED DIMMER Lite",
    }
    for name, expected in sea_led_cases.items():
        model = detect_model(name)
        assert model.name == expected
        assert model.spec.protocol is LedProtocol.SEA_LED, name
        assert needs_device_type(name) is False


def _assert_rgb_and_white_families() -> None:
    """Verify RGB+APLUS, RGB VIVID, white-only, X300, NOVA, and Commander 4 profiles."""
    rgb = {"red": 0, "green": 1, "blue": 2}
    for name in ("DYARGB1234567890", "DYRGBA+1234567890", "DYRGBA1234567890", "DYNARGB1234567890"):
        model = detect_model(name)
        assert (model.name, dict(model.color_channels)) == ("RGB+APLUS", rgb)

    assert detect_model("DYREE1234567890").name == "RGB VIVID"
    dyrgbv = detect_model("DYRGBV1234567890")
    assert (dyrgbv.name, dict(dyrgbv.color_channels)) == ("RGB VIVID II", rgb)
    assert dyrgbv.spec.protocol is not LedProtocol.SEA_LED
    for name in ("DYNVVD1234567890", "DYNV1234567890"):
        model = detect_model(name)
        assert (model.name, dict(model.color_channels), model.spec.protocol) == (
            "RGB VIVID II",
            rgb,
            LedProtocol.SEA_LED,
        )

    assert (detect_model("DYA1234567890").name, dict(detect_model("DYA1234567890").color_channels)) == (
        "A Series",
        {"white": 0},
    )
    assert detect_model("DYC1234567890").name == "New C"
    assert dict(detect_model("DYNC2CDA1ECD07A4D").color_channels) == {"white": 0}
    assert detect_model("DYONE1234567890").name == "Commander X"
    assert (detect_model("DYTWO1234567890").name, dict(detect_model("DYTWO1234567890").color_channels)) == (
        "X300",
        {"white": 0, "warm": 1},
    )
    assert (detect_model("DYSEA1234567890").name, dict(detect_model("DYSEA1234567890").color_channels)) == (
        "NOVA",
        {
            "red": 0,
            "green": 1,
            "cool_white": 2,
            "uv": 3,
            "violet": 4,
            "blue": 5,
            "warm_white": 6,
            "royal_blue": 7,
        },
    )

    for name, expected in (
        ("DYDD1234567890", "Tiny Terrarium Egg"),
        ("DYCXD1234567890", "Magnetic Light"),
        ("DYECO1234567890", "ECO Ping"),
    ):
        model = detect_model(name)
        assert (model.name, dict(model.color_channels), model.spec.protocol, model.spec.level_scale) == (
            expected,
            {"red": 0, "green": 1},
            LedProtocol.SEA_LED,
            LedLevelScale.MAGNETIC,
        )

    a2_max = detect_model("DYNCM1234567890")
    assert (a2_max.name, dict(a2_max.color_channels), a2_max.spec.protocol, a2_max.spec.level_scale) == (
        "A2 Max",
        {"white": 0},
        LedProtocol.SEA_LED,
        LedLevelScale.NEW_A_SERIES,
    )


def test_detect_model_led_families() -> None:
    """Verified LED prefixes resolve expected model names, channels, protocols, and features."""
    wrgb = {"white": 3, "red": 0, "green": 1, "blue": 2}
    _assert_sea_led_families()
    _assert_rgb_and_white_families()

    vivid3 = detect_model("DYVVD3CDA1ECD07A4D")
    assert (vivid3.name, dict(vivid3.color_channels), vivid3.spec.protocol) == (
        "WRGB VIVID III",
        wrgb,
        LedProtocol.SEA_LED,
    )
    assert LedFeature.FAN in vivid3.spec.features

    dyled = detect_model("DYLED1234567890")
    dynled = detect_model("DYNLED1234567890")
    assert (dyled.name, dict(dyled.color_channels), dyled.needs_device_type) == ("Commander 4", wrgb, False)
    assert dyled.spec.protocol is not LedProtocol.SEA_LED
    assert (dynled.name, dict(dynled.color_channels), needs_device_type("DYNLED1234567890")) == (
        "Commander 4",
        wrgb,
        False,
    )
    assert dynled.spec.protocol is LedProtocol.SEA_LED


def test_detect_model_fallbacks_and_unsupported_collisions() -> None:
    """Unknown, Commander X (DYCOM), fallback resolution, and unsupported chiller collisions work."""
    assert detect_model("UNKNOWN").fallback is True
    assert needs_device_type("UNKNOWN") is True
    dycom = detect_model("DYCOM123456789")
    assert (dycom.name, dict(dycom.color_channels), dycom.spec.protocol) == (
        "Commander X",
        {"white": 0},
        LedProtocol.SEA_LED,
    )
    assert needs_device_type("DYCOM123456789") is False
    assert not dycom.supports_weekdays
    assert detect_model("DYCHIL-123") is FALLBACK

    resolved = resolve_model("UNKNOWN", FALLBACK, "rgb")
    assert resolved.name == "Generic RGB"
    assert dict(resolved.color_channels) == {"red": 0, "green": 1, "blue": 2}


def test_create_device_constructs_family_clients() -> None:
    """Direct constructors and factory build matching family clients and reject unsupported devices."""
    assert ChihirosDosingPump(FakeBLEDevice()).device_kind is DeviceKind.DOSING_PUMP  # type: ignore[arg-type]
    assert ChihirosFan(FakeBLEDevice()).device_kind is DeviceKind.FAN  # type: ignore[arg-type]
    assert ChihirosMagStirrer(FakeBLEDevice()).device_kind is DeviceKind.MAG_STIRRER  # type: ignore[arg-type]

    generic = create_device(FakeBLEDevice("UNKNOWN"), device_type="wrgb")  # type: ignore[arg-type]
    assert (generic.model_name, generic.colors) == ("Generic WRGB", {"white": 3, "red": 0, "green": 1, "blue": 2})

    for name in ("DYFAN1234567890", "DYNFAN1234567890"):
        fan = create_device(FakeBLEDevice(name))  # type: ignore[arg-type]
        assert isinstance(fan, ChihirosFan) and fan.device_kind is DeviceKind.FAN and fan.model_name == "Cooling Fan"

    for prefix in ("DYNCO2", "DYNSCO2"):
        co2 = create_device(FakeBLEDevice(f"{prefix}-123"))  # type: ignore[arg-type]
        assert (co2.device_kind, co2.model_name, co2.supports_linked_co2) == (
            DeviceKind.CO2_CONTROLLER,
            "CO2 Controller",
            True,
        )

    for name in ("DYDOSE1234567890", "DYNDOSCDA1ECD07A4D"):
        pump = create_device(FakeBLEDevice(name))  # type: ignore[arg-type]
        assert (
            isinstance(pump, ChihirosDosingPump)
            and pump.device_kind is DeviceKind.DOSING_PUMP
            and pump.model_name == "Dosing Pump"
        )

    with pytest.raises(UnsupportedDeviceError, match="Unsupported Chihiros device"):
        create_device(FakeBLEDevice("DYCHIL-123"))  # type: ignore[arg-type]
