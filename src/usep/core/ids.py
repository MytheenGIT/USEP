"""UUID v7 generator (knowledge/CLAUDE rule: generated IDs are UUID v7).

Standard library only. IDs created in one process sort in creation order, even inside the same
millisecond, because a 12-bit counter follows the timestamp.
"""
from __future__ import annotations

import os
import threading
import time
import uuid

_lock = threading.Lock()
_last_ms = 0
_seq = 0


def uuid7() -> str:
    global _last_ms, _seq
    with _lock:
        ms = time.time_ns() // 1_000_000
        if ms <= _last_ms:
            ms = _last_ms
            _seq += 1
            if _seq > 0xFFF:
                ms += 1
                _seq = 0
        else:
            _seq = int.from_bytes(os.urandom(2), "big") & 0x7FF
        _last_ms = ms
        seq = _seq
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = ((ms & ((1 << 48) - 1)) << 80) | (0x7 << 76) | (seq << 64) | (0b10 << 62) | rand_b
    return str(uuid.UUID(int=value))


def new_id() -> uuid.UUID:
    """A fresh, time-ordered UUID v7 as a UUID object. The connector service imports this name."""
    return uuid.UUID(uuid7())
