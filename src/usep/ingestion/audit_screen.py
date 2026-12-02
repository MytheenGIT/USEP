"""Screening of ingestion audit details before they are stored.

A value the rules refuse is replaced by "withheld", and the key is logged, never the value.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from typing import Any

from usep.ingestion.ports.audit import AuditEvent
from usep.ingestion.sensitive.detector import detect

logger = logging.getLogger(__name__)
_KEY = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:@/+=-]{1,128}$")  # status values and reason codes
_MAX_TEXT = 256
_MAX_WORDS = 8  # heuristic: prose has more words; the detector is the real guard
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def check_details(details: Mapping[str, Any]) -> None:
    """Reject values that are not identifiers, counts or flags, and any string the detector flags.

    Identifiers may hold spaces and non-ASCII characters (source object names do). Control characters
    and secret or personal-data shapes are always refused.
    """
    for key, value in details.items():
        if not _KEY.fullmatch(key):
            raise ValueError(f"audit detail key {key!r} is not a plain identifier")
        if isinstance(value, dict):
            for inner_key, count in value.items():
                if not _IDENTIFIER.fullmatch(str(inner_key)):
                    raise ValueError(f"audit detail {key!r}: count key {inner_key!r} is not plain")
                if not isinstance(count, int) or isinstance(count, bool):
                    raise ValueError(f"audit detail {key!r}: a mapping must hold counts only")  # noqa: TRY004
        elif isinstance(value, str):
            if (
                len(value) > _MAX_TEXT
                or len(value.split()) > _MAX_WORDS
                or _CONTROL.search(value)
                or detect(value).matched
            ):
                raise ValueError(f"audit detail {key!r} must be an identifier, count or flag")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"audit detail {key!r} must be a finite number")  # Postgres jsonb refuses NaN and Infinity
        elif value is not None and not isinstance(value, bool | int | float):
            raise ValueError(f"audit detail {key!r} must be an identifier, count or flag")


def screen_details(event: AuditEvent) -> dict[str, Any]:
    """The event's details as they may be stored. A value the rules refuse becomes "withheld"."""
    storable: dict[str, Any] = {}
    for index, (key, value) in enumerate({**event.details, "source": event.source}.items()):
        if not _KEY.fullmatch(key):
            # The key may be the secret itself, so a refused key is replaced by a numbered placeholder, not kept.
            key, value = f"withheld_{index}", "withheld"  # noqa: PLW2901 - replace the refused pair
            logger.warning("audit detail withheld", extra={"outcome": key})
        else:
            try:
                check_details({key: value})
            except ValueError:
                value = "withheld"  # noqa: PLW2901 - replace the refused value
                logger.warning("audit detail withheld", extra={"outcome": key})  # the key only, never the value
        storable[key] = value
    return storable


def stored_details(event: AuditEvent) -> dict[str, Any]:
    """`screen_details` plus the digest, for backends that store the details as the record."""
    details = screen_details(event)
    if event.content_hash is not None:
        details["content_hash"] = event.content_hash
    return details
