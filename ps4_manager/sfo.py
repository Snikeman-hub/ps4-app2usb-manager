"""Pure-Python parser for PS4 param.sfo metadata files."""

from __future__ import annotations

import struct
from typing import Any


def parse_sfo(data: bytes) -> dict[str, Any]:
    """Parse a PS4 param.sfo binary blob into a key/value dictionary."""
    if len(data) < 20 or data[:4] != b"\x00PSF":
        return {}

    key_table_start, data_table_start, entries_count = struct.unpack("<III", data[8:20])
    result: dict[str, Any] = {}

    for i in range(entries_count):
        offset = 20 + i * 16
        if offset + 16 > len(data):
            break
        k_off, fmt, length, _max_len, d_off = struct.unpack("<HHIII", data[offset : offset + 16])

        k_start = key_table_start + k_off
        try:
            k_end = data.index(b"\x00", k_start)
        except ValueError:
            continue
        key = data[k_start:k_end].decode("utf-8", errors="replace")

        v_start = data_table_start + d_off
        v_end = v_start + length
        if v_end > len(data):
            continue
        val_bytes = data[v_start:v_end]

        if fmt == 0x0204:  # UTF-8 string
            result[key] = val_bytes.rstrip(b"\x00").decode("utf-8", errors="replace")
        elif fmt == 0x0404 and len(val_bytes) >= 4:  # uint32
            result[key] = struct.unpack("<I", val_bytes[:4])[0]
        else:
            result[key] = val_bytes.hex()

    return result
