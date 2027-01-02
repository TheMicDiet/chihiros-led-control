"""Generic Chihiros command framing primitives.

This module deliberately knows nothing about a device family.  Family codecs
supply command ids and payloads, while this module owns the common wire frame,
checksum, timestamp, and message-id rules.
"""

from __future__ import annotations

import datetime

RESERVED_BYTE = 0x5A
# Sequence bytes skip only 0x5A (the app's dataMaker.dart); 0x5B is the legacy
# notification header but remains a valid sequence byte.
RESERVED_MESSAGE_ID_BYTES = (RESERVED_BYTE,)


def next_message_id(current_msg_id: tuple[int, int] = (0, 0)) -> tuple[int, int]:
    """Generate the next Bluetooth message id."""
    msg_id_higher_byte, msg_id_lower_byte = current_msg_id
    while True:
        if msg_id_higher_byte == 255 and msg_id_lower_byte == 255:
            msg_id_higher_byte, msg_id_lower_byte = 0, 1
        elif msg_id_lower_byte == 255:
            msg_id_higher_byte = (msg_id_higher_byte + 1) % 256
            msg_id_lower_byte = 0
        else:
            msg_id_lower_byte += 1

        if msg_id_higher_byte not in RESERVED_MESSAGE_ID_BYTES and msg_id_lower_byte not in RESERVED_MESSAGE_ID_BYTES:
            return (msg_id_higher_byte, msg_id_lower_byte)


def calculate_checksum(input_bytes: bytes | bytearray) -> int:
    """Calculate the command checksum."""
    length = len(input_bytes)
    if length < 7:
        raise ValueError("Commands must contain at least 7 bytes")
    checksum = input_bytes[1]
    for index in range(2, length):
        checksum ^= input_bytes[index]
    return checksum


def normalize_message_id(msg_id: tuple[int, int]) -> tuple[int, int]:
    """Skip reserved sequence bytes independently of payload and checksum."""
    if msg_id[0] in RESERVED_MESSAGE_ID_BYTES or msg_id[1] in RESERVED_MESSAGE_ID_BYTES:
        return next_message_id(msg_id)
    return msg_id


def create_command_encoding(
    cmd_id: int,
    cmd_mode: int,
    msg_id: tuple[int, int],
    parameters: list[int],
) -> bytearray:
    """Encode a command, preserving all parameter and checksum bytes verbatim."""
    param_len = len(parameters)
    if param_len == 0:
        raise ValueError("Commands must contain at least 7 bytes")
    safe_hi, safe_lo = normalize_message_id(msg_id)
    payload_len = param_len + 5
    command = bytearray(param_len + 7)
    command[0] = cmd_id
    command[1] = 1
    command[2] = payload_len
    command[3] = safe_hi
    command[4] = safe_lo
    command[5] = cmd_mode
    checksum = 1 ^ payload_len ^ safe_hi ^ safe_lo ^ cmd_mode
    command[6 : 6 + param_len] = parameters
    for param in parameters:
        checksum ^= param
    command[6 + param_len] = checksum
    return command


def encode_timestamp(ts: datetime.datetime) -> list[int]:
    """Encode a timestamp with ISO weekdays (Monday=1)."""
    return [ts.year - 2000, ts.month, ts.isoweekday(), ts.hour, ts.minute, ts.second]


__all__ = [
    "RESERVED_BYTE",
    "RESERVED_MESSAGE_ID_BYTES",
    "calculate_checksum",
    "create_command_encoding",
    "encode_timestamp",
    "normalize_message_id",
    "next_message_id",
]
