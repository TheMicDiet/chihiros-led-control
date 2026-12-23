"""Dosing weekday choices shared by the entities and frontend."""

from itertools import combinations
from typing import NamedTuple


class PumpDayOption(NamedTuple):
    """Weekdays represented by a pump schedule option."""

    days: tuple[str, ...]


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _day_options() -> dict[str, PumpDayOption]:
    options = {
        "everyday": PumpDayOption(("everyday",)),
        "weekdays": PumpDayOption(_WEEKDAYS[:5]),
        "weekend": PumpDayOption(_WEEKDAYS[5:]),
        "mon_wed_fri": PumpDayOption(("monday", "wednesday", "friday")),
        "tue_thu_sat": PumpDayOption(("tuesday", "thursday", "saturday")),
        **{day: PumpDayOption((day,)) for day in _WEEKDAYS},
    }
    preset_days = {option.days for option in options.values()}
    options.update(
        ("_".join(days), PumpDayOption(days))
        for count in range(2, 7)
        for days in combinations(_WEEKDAYS, count)
        if days not in preset_days
    )
    return options


PUMP_DAY_OPTIONS = _day_options()
