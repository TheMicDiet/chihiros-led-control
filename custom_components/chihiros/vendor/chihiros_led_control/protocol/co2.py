"""CO2 controller command codec.

The DYCO2, DYPCO2, and DYAPRCO2 share the official app's Classic CO2 schedule protocol.
A full replacement clears the schedule, writes two timed points, then sends
the app's window frame. Slot writes were also captured by chihiros-esphome:

* ``5a 01 08 00 <seq> 05 07 ff ff <crc>``: reset the schedule
* ``5a 01 08 00 <seq> 16 <hour> <minute> <value> <crc>``: one schedule slot,
  where value ``0x64`` opens the valve, ``0x00`` closes it and ``0x6f`` marks
  the slot unused.
* ``5f/01 [sh sm eh em enabled]``: the app's window frame, with ``01`` to
  enable or ``00`` to disable the window. The DYPCO2/DYAPRCO2 version-3 firmware ignores it.
"""

from __future__ import annotations

import datetime

from .frame import create_command_encoding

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
        raise ValueError("CO2 on time must be before off time on the same day")


def create_schedule_window_command(
    msg_id: tuple[int, int], start: datetime.time, end: datetime.time, *, enabled: bool
) -> bytearray:
    """Encode the Classic app's window state after both point writes."""
    parameters = [start.hour, start.minute, end.hour, end.minute, int(enabled)]
    return create_command_encoding(CO2_WINDOW_COMMAND_ID, CO2_WINDOW_COMMAND, msg_id, parameters)


__all__ = [
    "CO2_SLOT_EMPTY",
    "CO2_SLOT_OFF",
    "CO2_SLOT_ON",
    "create_reset_schedule_command",
    "create_schedule_slot_command",
    "create_schedule_window_command",
    "validate_schedule_window",
]
