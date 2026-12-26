"""App-derived lamp card profiles in the integration's channel names.

My Chihiros 2.8.59 SceneSetting and DefaultLedSliderSetting select an
advertised-prefix override first, then a channel-count default. Where a preset
exceeds verified channel maxima, all channels are scaled uniformly to preserve
the mix as closely as integer percentages permit.
"""

from __future__ import annotations

from collections.abc import Mapping

from .lib.chihiros_led_control.models import DeviceModel, LedSpec

# SceneSetting.normalScene; tuples are in device channel order.
_DEFAULTS: dict[int, dict[str, tuple[int, ...]]] = {
    2: {
        "red": (80, 100),
        "green": (100, 0),
        "purple": (100, 100),
        "fish": (60, 100),
        "shrimp": (60, 100),
        "all": (100, 100),
    },
    3: {
        "red": (100, 60, 60),
        "green": (80, 100, 100),
        "purple": (81, 65, 100),
        "fish": (80, 40, 61),
        "shrimp": (100, 84, 79),
        "all": (100, 100, 100),
    },
    4: {
        "red": (100, 20, 88, 90),
        "green": (10, 100, 10, 100),
        "purple": (50, 64, 100, 32),
        "fish": (100, 100, 100, 0),
        "shrimp": (80, 100, 100, 0),
        "all": (100, 100, 100, 100),
    },
}

_WHITE_WARM = {
    "white": (100, 30),
    "cool_white": (100, 0),
    "warm_white": (0, 100),
    "overclock": (100, 100),
}
_UNIVERSAL = {
    "flesh": (80, 110, 101, 100),
    "nature": (108, 88, 120, 90),
    "gorgeous": (122, 85, 108, 78),
    "bucephalandra": (50, 64, 100, 32),
    "rgb": (119, 109, 112, 0),
    "all": (100, 100, 100, 100),
}
_VIVID3 = {
    "flesh": (82, 111, 102, 100),
    "nature": (107, 91, 120, 90),
    "gorgeous": (115, 76, 115, 102),
    "bucephalandra": (115, 90, 137, 50),
    "rgb": (115, 114, 119, 0),
    "all": (100, 100, 100, 100),
}
_PRO = {
    "DYWPRO30": ((137, 88, 112, 38), (75, 133, 102, 85), (120, 113, 116, 0), (120, 86, 119, 57), (120, 80, 120, 73)),
    "DYWPRO45": ((136, 88, 119, 50), (77, 133, 107, 89), (124, 121, 130, 0), (133, 85, 132, 56), (121, 87, 133, 75)),
    "DYWPRO60": ((136, 88, 111, 49), (75, 133, 101, 91), (121, 119, 125, 0), (133, 84, 126, 57), (120, 88, 138, 67)),
    "DYWPRO80": ((135, 86, 106, 36), (76, 129, 105, 52), (117, 110, 114, 0), (127, 84, 115, 53), (121, 83, 130, 50)),
    "DYWPRO90": ((136, 88, 114, 63), (75, 133, 102, 85), (120, 113, 116, 0), (133, 84, 129, 65), (121, 88, 138, 65)),
    "DYWPR120": ((136, 88, 110, 55), (76, 127, 103, 65), (120, 113, 121, 0), (130, 88, 126, 50), (127, 88, 136, 46)),
}
_OVERRIDES = {
    "DYSSD": _WHITE_WARM,
    "DYZSD": _WHITE_WARM,
    "DYDD": {"standard": (100, 100), "flesh": (100, 125), "gorgeous": (120, 50), "overclock": (125, 125)},
    "DYVVD3": _VIVID3,
    **{
        code: {
            **dict(zip(("red", "green", "purple", "fish", "shrimp"), values, strict=True)),
            "all": (100, 100, 100, 100),
        }
        for code, values in _PRO.items()
    },
    **{
        code: _UNIVERSAL for code in ("DYU550", "DYU600", "DYU700", "DYU800", "DYU920", "DYU1000", "DYU1200", "DYU1500")
    },
}


# DeviceInfo.powerArg. Each channel has voltage at levels 1 and 100 and current
# at level 100. The card never requests levels above 100 on these models.
_POWER_PROFILES = {
    "DYWPRO30": (2, 1.09, ((11.65, 19.03, 0.427), (18.59, 25.01, 0.495), (22.9, 26.65, 0.186), (21.2, 26.7, 0.204))),
    "DYWPRO45": (3.4, 1, ((12.97, 19.25, 0.687), (18.91, 25.2, 0.744), (23.1, 27.55, 0.290), (22.44, 27.29, 0.317))),
    "DYWPRO60": (5.05, 1, ((13.41, 19.57, 0.799), (18.73, 25.75, 1.033), (23.09, 27.83, 0.373), (22.91, 27.06, 0.382))),
    "DYWPRO80": (6.01, 1, ((14.22, 19.74, 1.135), (19.05, 25.68, 1.354), (23.11, 27.19, 0.482), (23.1, 26.92, 0.510))),
    "DYWPRO90": (5.01, 1, ((14.51, 20.2, 1.254), (19.03, 25.81, 1.468), (23.26, 27.66, 0.544), (23.28, 27.46, 0.610))),
    "DYWPR120": (7.5, 1, ((14.45, 20.08, 1.626), (18.97, 25.44, 1.850), (23.1, 27.5, 0.711), (23.31, 27.23, 0.742))),
    "DYSL60": (3.94, 1, ((14.89, 20.38, 0.690), (19.88, 26.72, 0.871), (23.88, 28.14, 0.310))),
    "DYNCRGP": (1.564, 1, ((13.09, 18.16, 0.290), (18.88, 23.01, 0.308), (22.85, 26.12, 0.118))),
}


# ColorTemperatureWidget's 101 RGB rows, 3000 K to 13000 K, in 100 K steps.
# At full brightness the app rounds each 8-bit component * 100 / 255.
_CCT_RGB = (
    (255, 185, 105),
    (255, 189, 111),
    (255, 192, 118),
    (255, 195, 124),
    (255, 198, 130),
    (255, 201, 135),
    (255, 203, 141),
    (255, 206, 146),
    (255, 208, 151),
    (255, 211, 156),
    (255, 213, 161),
    (255, 215, 166),
    (255, 217, 171),
    (255, 219, 175),
    (255, 221, 180),
    (255, 223, 184),
    (255, 225, 188),
    (255, 226, 192),
    (255, 228, 196),
    (255, 229, 200),
    (255, 231, 204),
    (255, 232, 208),
    (255, 234, 211),
    (255, 235, 215),
    (255, 237, 218),
    (255, 238, 222),
    (255, 239, 225),
    (255, 240, 228),
    (255, 241, 231),
    (255, 243, 234),
    (255, 244, 237),
    (255, 245, 240),
    (255, 246, 243),
    (255, 247, 245),
    (255, 248, 248),
    (255, 249, 251),
    (255, 249, 253),
    (254, 250, 255),
    (252, 248, 255),
    (250, 247, 255),
    (247, 245, 255),
    (245, 244, 255),
    (243, 243, 255),
    (241, 241, 255),
    (239, 240, 255),
    (238, 239, 255),
    (236, 238, 255),
    (234, 237, 255),
    (233, 236, 255),
    (231, 234, 255),
    (229, 233, 255),
    (228, 233, 255),
    (227, 232, 255),
    (225, 231, 255),
    (224, 230, 255),
    (223, 229, 255),
    (221, 228, 255),
    (220, 227, 255),
    (219, 226, 255),
    (218, 226, 255),
    (217, 225, 255),
    (216, 224, 255),
    (215, 223, 255),
    (214, 223, 255),
    (213, 222, 255),
    (212, 221, 255),
    (211, 221, 255),
    (210, 220, 255),
    (209, 220, 255),
    (208, 219, 255),
    (207, 218, 255),
    (207, 218, 255),
    (206, 217, 255),
    (205, 217, 255),
    (204, 216, 255),
    (204, 216, 255),
    (203, 215, 255),
    (202, 215, 255),
    (202, 214, 255),
    (201, 214, 255),
    (200, 213, 255),
    (200, 213, 255),
    (199, 212, 255),
    (198, 212, 255),
    (198, 212, 255),
    (197, 211, 255),
    (197, 211, 255),
    (196, 210, 255),
    (196, 210, 255),
    (195, 210, 255),
    (195, 209, 255),
    (194, 209, 255),
    (194, 208, 255),
    (193, 208, 255),
    (193, 208, 255),
    (192, 207, 255),
    (192, 207, 255),
    (191, 207, 255),
    (191, 206, 255),
    (190, 206, 255),
    (190, 206, 255),
)


def lamp_card_options(name: str, model: DeviceModel, channels: Mapping[str, int]) -> dict[str, object]:
    """Return optional card metadata for a positively identified lamp.

    ``color_presets`` maps stable app IDs to channel percentages. RGB CCT
    anchors describe app-generated channel levels, not lamp telemetry.
    """
    if not isinstance(model.spec, LedSpec) or not model.advertised_codes:
        return {}
    code = next((code for code in sorted(model.advertised_codes, key=len, reverse=True) if name.startswith(code)), None)
    if code is None:
        return {}
    presets = _OVERRIDES.get(code, _DEFAULTS.get(len(channels), {}))
    ordered = sorted(channels, key=channels.__getitem__)
    available = {}
    for key, values in presets.items():
        if len(values) != len(ordered):
            continue
        fractions = [
            value / model.spec.max_level(channels[channel]) for channel, value in zip(ordered, values, strict=True)
        ]
        scale = max(1.0, *fractions)
        available[key] = {
            channel: round(100 * fraction / scale) for channel, fraction in zip(ordered, fractions, strict=True)
        }
    options: dict[str, object] = {}
    if available:
        options["color_presets"] = available
    if dict(channels) == {"red": 0, "green": 1, "blue": 2} and all(
        model.spec.max_level(index) == 100 for index in channels.values()
    ):
        options["cct_anchors"] = [
            {
                "kelvin": 3000 + index * 100,
                "levels": dict(zip(ordered, ((value * 100 + 127) // 255 for value in rgb), strict=True)),
            }
            for index, rgb in enumerate(_CCT_RGB)
        ]
    if profile := _POWER_PROFILES.get(code):
        overhead, multiplier, calibration = profile
        options["power_profile"] = {
            "overhead": overhead,
            "multiplier": multiplier,
            "channels": dict(zip(ordered, calibration, strict=True)),
        }
    return options
