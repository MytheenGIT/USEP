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
    "pem_private_key": re.compile(
        r"(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----)?"
    ),
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "gitlab_token": re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
    "atlassian_token": re.compile(r"ATATT3[A-Za-z0-9+/_=-]{20,}"),
    "bearer_token": re.compile(r"Bearer\s+[A-Za-z0-9\-_.=]{20,}"),
    "card_number": re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)"),
    "ssn": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "pan": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    # 12 digits; not part of a longer digit run (so a 16-digit number is not read as 12 digits + 4)
    "aadhaar": re.compile(r"(?<!\d)(?<!\d[ -])\d{4}[ -]?\d{4}[ -]?\d{4}(?![\d -]?\d)"),
}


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


def redact(text: str) -> FilterResult:
    counts: dict[str, int] = {}

    def make_sub(kind: str) -> Callable[[re.Match[str]], str]:
        def sub(match: re.Match[str]) -> str:
            value = match.group(0)
            if kind == "card_number":
                digits = re.sub(r"\D", "", value)
                if not (13 <= len(digits) <= 19 and _luhn_ok(digits)):
                    return value
            counts[kind] = counts.get(kind, 0) + 1
            return f"[REDACTED:{kind}]"

        return sub

    out = text
    for kind, pattern in _PATTERNS.items():
        out = pattern.sub(make_sub(kind), out)
    return FilterResult(text=out, counts=counts)
