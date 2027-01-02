"""App-derived lamp card profiles in the integration's channel names.

Color recipes come from the model-specific entries in My Chihiros 2.8.59
SceneSetting.extraScene. The card uses them as mixes, not brightness targets.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from .lib.chihiros_led_control.models import DeviceModel, LedSpec
from .lib.chihiros_led_control.power_profiles import get_power_profile

# Tuples are in hardware channel order: red, green, blue, white.
_UNIVERSAL = {
    "flesh": (80, 110, 101, 100),
    "nature": (108, 88, 120, 90),
    "gorgeous": (122, 85, 108, 78),
    "bucephalandra": (50, 64, 100, 32),
    "rgb": (119, 109, 112, 0),
}
_VIVID3 = {
    "flesh": (82, 111, 102, 100),
    "nature": (107, 91, 120, 90),
    "gorgeous": (115, 76, 115, 102),
    "bucephalandra": (115, 90, 137, 50),
    "rgb": (115, 114, 119, 0),
}
_PRO = {
    "DYWPRO30": ((137, 88, 112, 38), (75, 133, 102, 85), (120, 113, 116, 0), (120, 86, 119, 57), (120, 80, 120, 73)),
    "DYWPRO45": ((136, 88, 119, 50), (77, 133, 107, 89), (124, 121, 130, 0), (133, 85, 132, 56), (121, 87, 133, 75)),
    "DYWPRO60": ((136, 88, 111, 49), (75, 133, 101, 91), (121, 119, 125, 0), (133, 84, 126, 57), (120, 88, 138, 67)),
    "DYWPRO80": ((135, 86, 106, 36), (76, 129, 105, 52), (117, 110, 114, 0), (127, 84, 115, 53), (121, 83, 130, 50)),
    "DYWPRO90": ((136, 88, 114, 63), (75, 133, 102, 85), (120, 113, 116, 0), (133, 84, 129, 65), (121, 88, 138, 65)),
    "DYWPR120": ((136, 88, 110, 55), (76, 127, 103, 65), (120, 113, 121, 0), (130, 88, 126, 50), (127, 88, 136, 46)),
}
_COLOR_PRESETS = {
    "DYVVD3": _VIVID3,
    **{
        code: dict(zip(("red", "green", "purple", "fish", "shrimp"), values, strict=True))
        for code, values in _PRO.items()
    },
    **{
        code: _UNIVERSAL for code in ("DYU550", "DYU600", "DYU700", "DYU800", "DYU920", "DYU1000", "DYU1200", "DYU1500")
    },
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


_RGB_CCT_ANCHORS: tuple[dict[str, object], ...] = tuple(
    {
        "kelvin": 3000 + index * 100,
        "levels": {
            "red": (rgb[0] * 100 + 127) // 255,
            "green": (rgb[1] * 100 + 127) // 255,
            "blue": (rgb[2] * 100 + 127) // 255,
        },
    }
    for index, rgb in enumerate(_CCT_RGB)
)


@lru_cache(maxsize=64)
def _cached_lamp_card_options(
    name: str,
    advertised_codes: tuple[str, ...],
    maxima_items: tuple[tuple[int, int], ...],
    channel_items: tuple[tuple[str, int], ...],
) -> dict[str, object]:
    """Compute and cache static color presets and CCT anchors for a lamp identity."""
    code = next((code for code in sorted(advertised_codes, key=len, reverse=True) if name.startswith(code)), None)
    if code is None:
        return {}
    channels = dict(channel_items)
    maxima = dict(maxima_items)
    ordered = sorted(channels, key=channels.__getitem__)
    power_limited = get_power_profile(name) is not None

    def _native_max(channel_id: int) -> int:
        maximum = maxima.get(channel_id, 100)
        return min(maximum, 100) if power_limited else maximum

    options: dict[str, object] = {}
    if presets := _COLOR_PRESETS.get(code):
        mixes = {}
        for key, values in presets.items():
            fractions = [
                _value / _native_max(channels[channel]) for channel, _value in zip(ordered, values, strict=True)
            ]
            peak = max(fractions)
            mixes[key] = {
                channel: round(100 * fraction / peak) for channel, fraction in zip(ordered, fractions, strict=True)
            }
        options["color_presets"] = mixes
    if channels == {"red": 0, "green": 1, "blue": 2} and all(_native_max(index) == 100 for index in channels.values()):
        options["cct_anchors"] = _RGB_CCT_ANCHORS
    return options


def lamp_card_options(name: str, model: DeviceModel, channels: Mapping[str, int]) -> dict[str, object]:
    """Return optional card metadata for a positively identified lamp.

    ``color_presets`` maps app IDs to mixes with the strongest channel at 100%.
    RGB CCT anchors describe app-generated channel levels, not lamp telemetry.
    """
    if not isinstance(model.spec, LedSpec) or not model.advertised_codes:
        return {}
    return dict(
        _cached_lamp_card_options(
            name,
            model.advertised_codes,
            tuple(model.spec.channel_maxima.items()),
            tuple(channels.items()),
        )
    )
