"""Dosing weekday choices shared by the entities and translation generator."""

from itertools import combinations
from typing import NamedTuple


class PumpDayOption(NamedTuple):
    """Weekdays and labels in the translation catalog's language order."""

    days: tuple[str, ...]
    labels: tuple[str, ...]


# Full names for single days, abbreviations for combinations (Monday first).
_WEEKDAYS = {
    "monday": (("Monday", "Hétfő", "Montag"), ("Mon", "H", "Mo")),
    "tuesday": (("Tuesday", "Kedd", "Dienstag"), ("Tue", "K", "Di")),
    "wednesday": (("Wednesday", "Szerda", "Mittwoch"), ("Wed", "Sze", "Mi")),
    "thursday": (("Thursday", "Csütörtök", "Donnerstag"), ("Thu", "Cs", "Do")),
    "friday": (("Friday", "Péntek", "Freitag"), ("Fri", "P", "Fr")),
    "saturday": (("Saturday", "Szombat", "Samstag"), ("Sat", "Szo", "Sa")),
    "sunday": (("Sunday", "Vasárnap", "Sonntag"), ("Sun", "V", "So")),
}


def _combination(days: tuple[str, ...]) -> PumpDayOption:
    by_language = zip(*(_WEEKDAYS[day][1] for day in days), strict=True)
    return PumpDayOption(days, tuple(", ".join(labels) for labels in by_language))


def _day_options() -> dict[str, PumpDayOption]:
    weekdays = tuple(_WEEKDAYS)
    options = {
        "everyday": PumpDayOption(("everyday",), ("Every day", "Minden nap", "Täglich")),
        "weekdays": PumpDayOption(weekdays[:5], ("Weekdays", "Hétköznap", "Montag bis Freitag")),
        "weekend": PumpDayOption(weekdays[5:], ("Weekend", "Hétvége", "Wochenende")),
        "mon_wed_fri": _combination(("monday", "wednesday", "friday")),
        "tue_thu_sat": _combination(("tuesday", "thursday", "saturday")),
        **{day: PumpDayOption((day,), labels) for day, (labels, _) in _WEEKDAYS.items()},
    }
    preset_days = {option.days for option in options.values()}
    options.update(
        ("_".join(days), _combination(days))
        for count in range(2, 7)
        for days in combinations(weekdays, count)
        if days not in preset_days
    )
    return options


PUMP_DAY_OPTIONS = _day_options()
