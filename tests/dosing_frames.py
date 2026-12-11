"""DYDOSE-8 counter fixtures shared by the BLE, CLI and Home Assistant tests."""

from functools import reduce
from operator import xor

# Official app BLE capture, analysis/dydose_decoded.txt:1129 in chihiros_xapk.
DYDOSE_CAPTURED_DAILY = bytes.fromhex("5b 01 0a 00 01 22 00 05 08 04 01 53 00 c3 20")


def dydose_daily_frame(first: int = 0, second: int = 0) -> bytes:
    """Return a complete reply with the supplied counters in tenths of a mL."""
    frame = bytes.fromhex("5b 01 0a 00 01 22") + first.to_bytes(2, "big") + second.to_bytes(2, "big") + bytes(4)
    return frame + bytes([reduce(xor, frame[1:11])])
