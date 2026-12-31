"""CO2 controller command codec.

The DYCO2, DYPCO2, and DYAPRCO2 share the official app's Classic CO2 schedule protocol.
A full replacement clears the schedule, then writes two timed points and the
app's window frame for each window. Slot writes were also captured by chihiros-esphome:

* ``5a 01 08 00 <seq> 05 07 ff ff <crc>``: reset the schedule
* ``5a 01 08 00 <seq> 16 <hour> <minute> <value> <crc>``: one schedule slot,
  where value ``0x64`` opens the valve, ``0x00`` closes it and ``0x6f`` marks
  the slot unused.
* ``5f/01 [sh sm eh em enabled]``: the app's window frame, with ``01`` to
  enable or ``00`` to disable the window. The DYPCO2/DYAPRCO2 version-3 firmware ignores it.
"""

from __future__ import annotations

import datetime
from collections.abc import Sequence
from itertools import pairwise

from .frame import create_command_encoding

Co2Window = tuple[datetime.time, datetime.time]
CO2_MAX_WINDOWS = 5

CO2_COMMAND_ID = 90
CO2_MODE_COMMAND = 5
CO2_SCHEDULE_SLOT_COMMAND = 22
CO2_WINDOW_COMMAND_ID = 0x5F
CO2_WINDOW_COMMAND = 0x01
CO2_RESET_SCHEDULE = 0x07
CO2_SKIP = 0xFF

CO2_SLOT_ON = 0x64
CO2_SLOT_OFF = 0x00
CO2_SLOT_EMPTY = 0x6F

# APRO (DYAPRCO2) temporary override frame (0xA5, 0x14).
CO2_OVERRIDE_COMMAND_ID = 0xA5
CO2_OVERRIDE_COMMAND = 0x14
CO2_OVERRIDE_MIN_MINUTES = 1
CO2_OVERRIDE_MAX_MINUTES = 180
CO2_OVERRIDE_FILL = [CO2_SKIP] * 7

# New/Smart CO2 linked-master scene frame (0xA5, 0x26) and manual toggle (0x5A, 0x27).
CO2_LINKED_SCENE_COMMAND = 0x26
CO2_LINKED_MANUAL_COMMAND = 0x27
CO2_LINKED_STATE_ON = 0x64
CO2_LINKED_STATE_OFF = 0x00
CO2_LINKED_STATE_CANCEL = 0xFF


def create_new_co2_manual_command(msg_id: tuple[int, int], *, on: bool) -> bytearray:
    """Encode ``setNewCo2ManualCode`` (``0x5A, 0x27, [0x64|0x00]``).

    Matches ``ChihirosNewCo2::onMasterDeviceDataChange``: sends ``100`` when
    the linked master output is above zero and ``0`` otherwise.
    """
    state = CO2_LINKED_STATE_ON if on else CO2_LINKED_STATE_OFF
    return create_command_encoding(CO2_COMMAND_ID, CO2_LINKED_MANUAL_COMMAND, msg_id, [state])


def validate_temporary_override(duration_minutes: int, duration_seconds: int = 0) -> None:
    """Validate an APRO override duration before constructing a frame."""
    if not CO2_OVERRIDE_MIN_MINUTES <= duration_minutes <= CO2_OVERRIDE_MAX_MINUTES:
        raise ValueError(
            f"Override duration must be between {CO2_OVERRIDE_MIN_MINUTES} and {CO2_OVERRIDE_MAX_MINUTES} minutes"
        )
    if not 0 <= duration_seconds <= 59:
        raise ValueError("Override seconds must be between 0 and 59")


def create_temporary_override_command(
    msg_id: tuple[int, int],
    duration_minutes: int,
    *,
    on: bool,
    duration_seconds: int = 0,
) -> bytearray:
    """Encode an APRO CO2 temporary override (``A5/14 [min, sec, 64|00, FF×7]``)."""
    validate_temporary_override(duration_minutes, duration_seconds)
    state = CO2_SLOT_ON if on else CO2_SLOT_OFF
    parameters = [duration_minutes, duration_seconds, state, *CO2_OVERRIDE_FILL]
    return create_command_encoding(CO2_OVERRIDE_COMMAND_ID, CO2_OVERRIDE_COMMAND, msg_id, parameters)


def create_cancel_override_command(msg_id: tuple[int, int]) -> bytearray:
    """Cancel an active APRO CO2 temporary override (``A5/14 [FF, FF, FF]``)."""
    return create_command_encoding(
        CO2_OVERRIDE_COMMAND_ID, CO2_OVERRIDE_COMMAND, msg_id, [CO2_SKIP, CO2_SKIP, CO2_SKIP]
    )


def shift_window_minutes(start: datetime.time, end: datetime.time, offset_minutes: int) -> Co2Window:
    """Shift a linked-master CO2 window by ``offset_minutes`` (wrapping modulo 24h)."""
    start_min = (start.hour * 60 + start.minute + offset_minutes) % 1440
    end_min = (end.hour * 60 + end.minute + offset_minutes) % 1440
    return (
        datetime.time(start_min // 60, start_min % 60),
        datetime.time(end_min // 60, end_min % 60),
    )


def validate_linked_scene(
    start: datetime.time, end: datetime.time, weekdays: int = 0x7F, *, offset_minutes: int = 0
) -> tuple[datetime.time, int, int]:
    """Validate a linked scene and return its normalized wire times."""
    if not 1 <= weekdays <= 0x7F:
        raise ValueError("Weekdays mask must be between 1 and 127")
    shifted_start, shifted_end = shift_window_minutes(start, end, offset_minutes)
    if shifted_start == shifted_end:
        raise ValueError("Linked CO2 scene start and end times must differ")
    # Exact midnight end encodes as 23:59 per CO2_CONTROL.md.
    end_hour, end_minute = (
        (23, 59)
        if (shifted_end.hour, shifted_end.minute) == (0, 0)
        else (
            shifted_end.hour,
            shifted_end.minute,
        )
    )
    wire_end = datetime.time(end_hour, end_minute)
    if shifted_start == wire_end:
        raise ValueError("Linked CO2 scene start and end times must differ")
    # The direct CLI accepts explicit overnight scenes. A light's same-day
    # period must not silently become one as a side effect of its offset.
    if shifted_start > wire_end and (start < end or (end.hour, end.minute) == (0, 0)):
        raise ValueError("Offset would create an overnight CO2 scene")
    return shifted_start, end_hour, end_minute


def create_linked_scene_command(
    msg_id: tuple[int, int],
    start: datetime.time,
    end: datetime.time,
    weekdays: int = 0x7F,
    *,
    cancel: bool = False,
    offset_minutes: int = 0,
) -> bytearray:
    """Encode a New/Smart CO2 linked-master scene frame (``A5/26``)."""
    if cancel:
        if not 1 <= weekdays <= 0x7F:
            raise ValueError("Weekdays mask must be between 1 and 127")
        shifted_start, shifted_end = shift_window_minutes(start, end, offset_minutes)
        end_hour, end_minute = shifted_end.hour, shifted_end.minute
        if (end_hour, end_minute) == (0, 0):
            end_hour, end_minute = 23, 59
    else:
        shifted_start, end_hour, end_minute = validate_linked_scene(start, end, weekdays, offset_minutes=offset_minutes)
    days = ((start.hour * 60 + start.minute + offset_minutes) // 1440) % 7
    weekdays = ((weekdays >> days) | (weekdays << (7 - days))) & 0x7F
    state = CO2_LINKED_STATE_CANCEL if cancel else CO2_LINKED_STATE_ON
    parameters = [shifted_start.hour, shifted_start.minute, end_hour, end_minute, weekdays, state]
    return create_command_encoding(CO2_OVERRIDE_COMMAND_ID, CO2_LINKED_SCENE_COMMAND, msg_id, parameters)


def create_reset_schedule_command(msg_id: tuple[int, int]) -> bytearray:
    """Reset the controller's schedule before writing replacement slots."""
    parameters = [CO2_RESET_SCHEDULE, CO2_SKIP, CO2_SKIP]
    return create_command_encoding(CO2_COMMAND_ID, CO2_MODE_COMMAND, msg_id, parameters)


def create_schedule_slot_command(msg_id: tuple[int, int], at: datetime.time, value: int) -> bytearray:
    """Encode one schedule slot at a wall-clock time."""
    if value not in (CO2_SLOT_ON, CO2_SLOT_OFF, CO2_SLOT_EMPTY):
        raise ValueError(f"Unknown CO2 slot value: {value:#x}")
    return create_command_encoding(CO2_COMMAND_ID, CO2_SCHEDULE_SLOT_COMMAND, msg_id, [at.hour, at.minute, value])


def validate_schedule_window(start: datetime.time, end: datetime.time) -> None:
    """Require the Classic app's start-before-end order at wire precision."""
    if (start.hour, start.minute) >= (end.hour, end.minute):
        raise ValueError("Start Time must be before End Time on the same day")


def validate_schedule_windows(windows: Sequence[Co2Window]) -> None:
    """Validate enabled windows at the minute precision used by the controller."""
    if len(windows) > CO2_MAX_WINDOWS:
        raise ValueError(f"At most {CO2_MAX_WINDOWS} CO2 windows are allowed")
    intervals = []
    for start, end in windows:
        validate_schedule_window(start, end)
        intervals.append((start.hour * 60 + start.minute, end.hour * 60 + end.minute))
    intervals.sort()
    if any(start <= previous_end for (_, previous_end), (start, _) in pairwise(intervals)):
        raise ValueError("CO2 windows must not overlap or share endpoints")


def create_schedule_window_command(
    msg_id: tuple[int, int], start: datetime.time, end: datetime.time, *, enabled: bool
) -> bytearray:
    """Encode the Classic app's window state after both point writes."""
    parameters = [start.hour, start.minute, end.hour, end.minute, int(enabled)]
    return create_command_encoding(CO2_WINDOW_COMMAND_ID, CO2_WINDOW_COMMAND, msg_id, parameters)


__all__ = [
    "CO2_MAX_WINDOWS",
    "CO2_OVERRIDE_MAX_MINUTES",
    "CO2_OVERRIDE_MIN_MINUTES",
    "CO2_SLOT_EMPTY",
    "CO2_SLOT_OFF",
    "CO2_SLOT_ON",
    "Co2Window",
    "create_cancel_override_command",
    "create_linked_scene_command",
    "create_new_co2_manual_command",
    "create_reset_schedule_command",
    "create_schedule_slot_command",
    "create_schedule_window_command",
    "create_temporary_override_command",
    "shift_window_minutes",
    "validate_linked_scene",
    "validate_schedule_window",
    "validate_schedule_windows",
    "validate_temporary_override",
]
