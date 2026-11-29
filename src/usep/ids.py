"""Generated IDs and timestamps (USEP README and LLD: UUID v7 for generated IDs, UTC ISO 8601 with milliseconds).

Python 3.13 has no uuid7, so it is built here to RFC 9562: 48-bit millisecond time, version 7, random rest.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime


def new_id() -> uuid.UUID:
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(
        os.urandom(10)
    )  # 80 random bits: 12 for rand_a, 62 for rand_b
    value = (
        (ms << 80)
        | (0x7 << 76)
        | ((rand >> 68) << 64)
        | (0b10 << 62)
        | (rand & ((1 << 62) - 1))
    )
    return uuid.UUID(int=value)


def check_tenant_id(value: str) -> str:
    """Tenant IDs are UUID v7 values (USEP standards, section 4). Raises ValueError for anything else."""
    parsed = uuid.UUID(value)
    if parsed.version != 7:
        raise ValueError("tenant_id must be a UUID v7")
    return str(parsed)


def utc_iso(moment: datetime | None = None) -> str:
    """Now, or the given moment, as UTC ISO 8601 with milliseconds, for example 2026-11-25T09:14:03.120Z."""
    return (
        (moment or datetime.now(UTC))
        .astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
