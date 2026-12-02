"""Masks secrets and restricted personal data (card, Aadhaar, PAN, SSN) in every string of a stored JSON payload.

Each value becomes ``[REDACTED:<NAME>]``. The result carries counts by name only, never the values. Names and emails
are kept as they are.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from usep.ingestion.sensitive import patterns as p

def _is_card(text: str) -> bool:
    digits = "".join(ch for ch in text if ch.isdigit())
    return 13 <= len(digits) <= 19 and p.luhn_is_valid(digits)


def _any(_text: str) -> bool:
    return True


_PATTERNS: list[tuple[str, re.Pattern[str], Callable[[str], bool]]] = [
    *((name.upper(), rx, _any) for name, rx in p.SECRET_PATTERNS.items()),
    ("CARD", p.CARD_CANDIDATE_RE, _is_card),
    ("AADHAAR", p.AADHAAR_CANDIDATE_RE, p.verhoeff_is_valid),
    ("PAN", p.PAN_RE, _any),
    ("SSN", p.SSN_CANDIDATE_RE, p.ssn_is_plausible),
]


def _mask_text(text: str, counts: Counter) -> str:
    for name, rx, valid in _PATTERNS:

        def replace(match: re.Match[str], name: str = name, valid: Callable[[str], bool] = valid) -> str:
            if not valid(match.group()):
                return match.group()
            counts[name] += 1
            return f"[REDACTED:{name}]"

        text = rx.sub(replace, text)
    return text


def mask_payload(value: Any, counts: Counter) -> Any:
    if isinstance(value, str):
        return _mask_text(value, counts)
    if isinstance(value, dict):
        return {k: mask_payload(v, counts) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_payload(v, counts) for v in value]
    return value
