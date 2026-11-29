"""Sensitive-data filter (spec section 8). Runs before storage, prompt storage and any LLM call.

PROVISIONAL: the pattern list must be agreed with the security team (spec section 10).
The filter records counts by type, never the matched value.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

_PATTERNS: dict[str, re.Pattern[str]] = {
    # Secrets come first and are not personal data: any kind outside PERSONAL_DATA_KINDS counts as a secret downstream.
    # Private keys are handled by _redact_pem, before these.
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "gitlab_token": re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
    "atlassian_token": re.compile(r"ATATT3[A-Za-z0-9+/_=-]{20,}"),
    "bearer_token": re.compile(r"Bearer\s+[A-Za-z0-9\-_.=]{20,}"),
    "card_number": re.compile(
        r"(?<!\d)[2-6](?:[ -]?\d){12,18}(?!\d)"
    ),  # cards start with 2-6
    "ssn": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "pan": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    # 12 digits starting 2-9, not part of a longer digit run (so a 16-digit number is not read as 12 digits + 4);
    # the Verhoeff checksum is checked on each match, as Aadhaar numbers carry one
    "aadhaar": re.compile(
        r"(?<!\d)(?<!\d[ -])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\d -]?\d)"
    ),
}


_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def _verhoeff_ok(digits: str) -> bool:
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _VERHOEFF_D[check][_VERHOEFF_P[i % 8][int(ch)]]
    return check == 0


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass
class FilterResult:
    text: str
    counts: dict[str, int] = field(default_factory=dict)


# Free-text fields of the raw source payloads (Jira, Confluence, GitLab, Figma). Identifiers, URLs, SHAs and
# paths are left alone: the 12-digit pattern would otherwise rewrite a Confluence page ID inside a URL.
FREE_TEXT_KEYS = frozenset(
    {
        "summary",
        "description",
        "text",
        "value",
        "title",
        "message",
        "diff",
        "body",
        "characters",
    }
)


def redact_payload(payload: Any) -> tuple[Any, dict[str, int]]:
    """Runs the filter over the free-text fields of a raw payload. Returns (clean copy, counts by type)."""
    counts: dict[str, int] = {}

    def walk(node: Any, key: str | None = None) -> Any:
        if isinstance(node, str):
            if key not in FREE_TEXT_KEYS:
                return node
            result = redact(node)
            for kind, n in result.counts.items():
                counts[kind] = counts.get(kind, 0) + n
            return result.text
        if isinstance(node, dict):
            return {
                k: (
                    {
                        path: walk(text, "text") for path, text in v.items()
                    }  # GitLab: path -> full file text
                    if k == "files" and isinstance(v, dict)
                    else walk(v, k)
                )
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        return node

    return walk(payload), counts


_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _redact_pem(text: str, counts: dict[str, int]) -> str:
    """A private key from BEGIN to its END (or the BEGIN line alone when no END follows). Linear in the text: once no
    END follows one BEGIN, none follows a later one, so the END is never searched for again."""
    out: list[str] = []
    pos, has_end = 0, True
    for begin in _PEM_BEGIN.finditer(text):
        if begin.start() < pos:  # inside a key already redacted
            continue
        end = _PEM_END.search(text, begin.end()) if has_end else None
        has_end = end is not None
        out += [text[pos : begin.start()], "[REDACTED:pem_private_key]"]
        pos = end.end() if end else begin.end()
        counts["pem_private_key"] = counts.get("pem_private_key", 0) + 1
    return "".join(out) + text[pos:]


def redact(text: str) -> FilterResult:
    counts: dict[str, int] = {}

    def make_sub(kind: str) -> Callable[[re.Match[str]], str]:
        def sub(match: re.Match[str]) -> str:
            value = match.group(0)
            if kind == "card_number":
                digits = re.sub(r"\D", "", value)
                if not (13 <= len(digits) <= 19 and _luhn_ok(digits)):
                    return value
            if kind == "aadhaar" and not _verhoeff_ok(re.sub(r"\D", "", value)):
                return value
            counts[kind] = counts.get(kind, 0) + 1
            return f"[REDACTED:{kind}]"

        return sub

    out = _redact_pem(text, counts)
    for kind, pattern in _PATTERNS.items():
        out = pattern.sub(make_sub(kind), out)
    return FilterResult(text=out, counts=counts)
