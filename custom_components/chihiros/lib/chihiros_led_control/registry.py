"""Device profile registry and advertised-name resolution."""

from __future__ import annotations

from types import MappingProxyType

from .models import (
    COMMANDER_CHANNELS,
    NOVA_CHANNELS,
    RGB_CHANNELS,
    TINY_TERRARIUM_EGG_CHANNELS,
    WHITE_CHANNELS,
    WRGB_CHANNELS,
    X300_CHANNELS,
    Z_LIGHT_TINY_CHANNELS,
    Co2ControllerSpec,
    DeviceModel,
    DosingPumpSpec,
    FanSpec,
    HeaterSpec,
    LedFeature,
    LedLevelScale,
    LedProtocol,
    LedSpec,
    MagStirrerSpec,
)


def _led(
    name: str,
    codes: tuple[str, ...],
    channels,
    *,
    protocol: LedProtocol = LedProtocol.BLE_LED,
    channel_maxima=None,
    level_scale: LedLevelScale = LedLevelScale.RAW,
    features: frozenset[LedFeature] = frozenset(),
    min_fan_speed: int = 0,
    needs_device_type: bool = False,
    fallback: bool = False,
) -> DeviceModel:
    return DeviceModel(
        name,
        codes,
        LedSpec(
            channels,
            protocol,
            features,
            min_fan_speed,
            channel_maxima=channel_maxima or {},
            level_scale=level_scale,
        ),
        needs_device_type=needs_device_type,
        fallback=fallback,
    )


GENERIC_WHITE = _led("Generic White LED", (), WHITE_CHANNELS)
GENERIC_RGB = _led("Generic RGB", (), RGB_CHANNELS)
GENERIC_WRGB = _led("Generic WRGB", (), WRGB_CHANNELS)
FALLBACK = _led("fallback", (), COMMANDER_CHANNELS, needs_device_type=True, fallback=True)
DYDOSE_PUMP = DeviceModel("Dosing Pump", ("DYDOSE", "DYDOSED"), DosingPumpSpec(channel_limit=4, dydose_8=True))
DOSING_PUMP = DeviceModel("Dosing Pump", ("DYTDOS", "DYNDOS"), DosingPumpSpec())
MAG_STIRRER = DeviceModel("Mag Stirrer", ("DYMIXR",), MagStirrerSpec())
HEATER = DeviceModel("Heater", ("DYHET", "DYH1T"), HeaterSpec())
CO2_CONTROLLER = DeviceModel("CO2 Controller", ("DYPCO2",), Co2ControllerSpec(replay_on_availability=True))
APRO_CO2_CONTROLLER = DeviceModel(
    "CO2 Controller", ("DYAPRCO2",), Co2ControllerSpec(replay_on_availability=True, supports_temporary_override=True)
)
LEGACY_CO2_CONTROLLER = DeviceModel("CO2 Controller", ("DYCO2",), Co2ControllerSpec())
NEW_CO2_CONTROLLER = DeviceModel("CO2 Controller", ("DYNCO2", "DYNSCO2"), Co2ControllerSpec(supports_linked_co2=True))
COOLING_FAN = DeviceModel("Cooling Fan", ("DYFAN", "DYNFAN"), FanSpec())

SUPPORTED_MODELS: tuple[DeviceModel, ...] = (
    _led("Z Light TINY", ("DYSSD", "DYZSD"), Z_LIGHT_TINY_CHANNELS),
    _led(
        "Tiny Terrarium Egg",
        ("DYDD",),
        TINY_TERRARIUM_EGG_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 125, 1: 125},
        level_scale=LedLevelScale.MAGNETIC,
    ),
    _led(
        "Magnetic Light",
        ("DYCXD",),
        TINY_TERRARIUM_EGG_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 125, 1: 125},
        level_scale=LedLevelScale.MAGNETIC,
    ),
    _led(
        "ECO Ping",
        ("DYECO",),
        TINY_TERRARIUM_EGG_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 125, 1: 125},
        level_scale=LedLevelScale.MAGNETIC,
    ),
    _led("Magnetic Light 2", ("DYMNC",), WRGB_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("A II", ("DYNA2", "DYNA2N"), WHITE_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led(
        "A2 Max",
        ("DYNCM",),
        WHITE_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 125},
        level_scale=LedLevelScale.NEW_A_SERIES,
    ),
    _led("A Series", ("DYA",), WHITE_CHANNELS),
    _led("LED DIMMER Lite", ("DYLITE",), WHITE_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("New C", ("DYC",), WHITE_CHANNELS),
    _led("New C", ("DYNC2",), WHITE_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("FSeries", ("DYFISHDL", "DYOFIS"), RGB_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("RGB+APLUS", ("DYARGB", "DYRGBA+", "DYRGBA"), RGB_CHANNELS),
    _led("RGB+APLUS", ("DYNARGB",), RGB_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("RGB VIVID", ("DYREE",), RGB_CHANNELS),
    _led("VIVID mini", ("DYNXSP",), RGB_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led(
        "RGB VIVID II",
        ("DYRGBV",),
        RGB_CHANNELS,
        protocol=LedProtocol.NEW_BLE_LED,
        channel_maxima={0: 115, 1: 130, 2: 200},
    ),
    _led(
        "RGB VIVID II",
        ("DYNVVD", "DYNV"),
        RGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 115, 1: 130, 2: 200},
    ),
    _led("NOVA", ("DYSEA",), NOVA_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("Commander X", ("DYONE",), WHITE_CHANNELS),
    _led("X300", ("DYTWO",), X300_CHANNELS),
    _led("WRGB II", ("DYWRGB",), RGB_CHANNELS),
    _led(
        "WRGB II",
        ("DYNT90", "DYNW30", "DYNW45", "DYNW60", "DYNW90", "DYNW120", "DYNW12P", "DYNWRGB"),
        RGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
    ),
    _led(
        "WRGB II Pro",
        ("DYWPRO30", "DYWPRO45", "DYWPRO60", "DYWPRO80", "DYWPRO90", "DYWPR120"),
        WRGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 140, 1: 140, 2: 140, 3: 140},
    ),
    _led(
        "WRGB II Slim",
        ("DYSL60",),
        RGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 139, 1: 115, 2: 136},
    ),
    _led(
        "WRGB II Slim",
        ("DYSILN", "DYSL30", "DYSL45", "DYSL90", "DYSL120", "DYSL12"),
        RGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
    ),
    _led(
        "WRGB VIVID III",
        ("DYVVD3",),
        WRGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        features=frozenset({LedFeature.FAN, LedFeature.TEMPERATURE_PROTECTION, LedFeature.INDICATOR_LED}),
        min_fan_speed=25,
        channel_maxima={0: 130, 1: 130, 2: 145, 3: 250},
    ),
    _led("C II", ("DYNC2N",), WHITE_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("C II RGB", ("DYNCRGB",), RGB_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led(
        "C II RGB",
        ("DYNCRGP",),
        RGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 140, 1: 140, 2: 140},
    ),
    _led(
        "Universal WRGB",
        ("DYU550", "DYU600", "DYU700", "DYU800", "DYU920", "DYU1000", "DYU1200", "DYU1500"),
        WRGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 140, 1: 140, 2: 140, 3: 140},
    ),
    _led(
        "Magnetic Light 2",
        ("DYMNC",),
        WRGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 140, 1: 140, 2: 140, 3: 140},
    ),
    _led(
        "VIVID mini",
        ("DYNXSP",),
        RGB_CHANNELS,
        protocol=LedProtocol.SEA_LED,
        channel_maxima={0: 140, 1: 140, 2: 140},
    ),
    _led("Commander X", ("DYCOM",), WHITE_CHANNELS, protocol=LedProtocol.SEA_LED),
    _led("Commander 4", ("DYLED",), WRGB_CHANNELS),
    _led("Commander 4", ("DYNLED",), WRGB_CHANNELS, protocol=LedProtocol.SEA_LED),
    DYDOSE_PUMP,
    DOSING_PUMP,
    MAG_STIRRER,
    HEATER,
    CO2_CONTROLLER,
    APRO_CO2_CONTROLLER,
    LEGACY_CO2_CONTROLLER,
    NEW_CO2_CONTROLLER,
    COOLING_FAN,
)

GENERIC_MODELS_BY_DEVICE_TYPE = MappingProxyType({"white": GENERIC_WHITE, "rgb": GENERIC_RGB, "wrgb": GENERIC_WRGB})
MODEL_BY_CODE = MappingProxyType({code: model for model in SUPPORTED_MODELS for code in model.advertised_codes})
KNOWN_UNSUPPORTED_DEVICE_PREFIXES = ("DYCHIL",)


_MODEL_CODES_BY_SPECIFICITY: tuple[tuple[str, DeviceModel], ...] = tuple(
    sorted(MODEL_BY_CODE.items(), key=lambda code_model: len(code_model[0]), reverse=True)
)


def iter_model_codes_by_specificity() -> tuple[tuple[str, DeviceModel], ...]:
    """Return model codes sorted so longer prefixes win."""
    return _MODEL_CODES_BY_SPECIFICITY


def is_known_unsupported_device(device_name: str | None) -> bool:
    """Return whether an advertised name belongs to a known unsupported family."""
    return bool(device_name and any(device_name.startswith(prefix) for prefix in KNOWN_UNSUPPORTED_DEVICE_PREFIXES))


def detect_model(device_name: str | None) -> DeviceModel:
    """Detect a profile from an advertised device name."""
    if not device_name or is_known_unsupported_device(device_name):
        return FALLBACK
    for advertised_code, model in iter_model_codes_by_specificity():
        if device_name.startswith(advertised_code):
            return model
    return FALLBACK
