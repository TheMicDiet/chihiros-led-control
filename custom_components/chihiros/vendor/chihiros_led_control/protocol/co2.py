"""CO2 controller command codec.

The CO2 controller (advertised as ``DYPCO2``) switches its solenoid from an
internal schedule. Home Assistant drives it by rewriting that schedule: an
"evaluate schedule" mode frame followed by one on slot and one off slot.

Wire format reverse engineered by the chihiros-esphome and chihiros-ble-proxy
projects (btsnoop captures of the vendor app):

* ``5a 01 08 00 <seq> 05 07 ff ff <crc>``: evaluate the schedule now
* ``5a 01 08 00 <seq> 16 <hour> <minute> <value> <crc>``: one schedule slot,
  where value ``0x64`` opens the valve, ``0x00`` closes it and ``0x6f`` marks
  the slot unused.
"""

from __future__ import annotations

import datetime

from .frame import create_command_encoding

CO2_COMMAND_ID = 90
CO2_MODE_COMMAND = 5
CO2_SCHEDULE_SLOT_COMMAND = 22
CO2_EVALUATE_SCHEDULE = 0x07
CO2_SKIP = 0xFF

CO2_SLOT_ON = 0x64
CO2_SLOT_OFF = 0x00
CO2_SLOT_EMPTY = 0x6F


def create_evaluate_schedule_command(msg_id: tuple[int, int]) -> bytearray:
    """Ask the controller to re-evaluate its schedule before slots are written."""
    parameters = [CO2_EVALUATE_SCHEDULE, CO2_SKIP, CO2_SKIP]
    return create_command_encoding(CO2_COMMAND_ID, CO2_MODE_COMMAND, msg_id, parameters)


def create_schedule_slot_command(msg_id: tuple[int, int], at: datetime.time, value: int) -> bytearray:
    """Encode one schedule slot at a wall-clock time."""
    if value not in (CO2_SLOT_ON, CO2_SLOT_OFF, CO2_SLOT_EMPTY):
        raise ValueError(f"Unknown CO2 slot value: {value:#x}")
    return create_command_encoding(CO2_COMMAND_ID, CO2_SCHEDULE_SLOT_COMMAND, msg_id, [at.hour, at.minute, value])


__all__ = [
    "CO2_SLOT_EMPTY",
    "CO2_SLOT_OFF",
    "CO2_SLOT_ON",
    "create_evaluate_schedule_command",
    "create_schedule_slot_command",
]
