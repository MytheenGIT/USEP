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
    # the scheme name is case-insensitive (RFC 7235); token characters per RFC 6750
    "bearer_token": re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]{20,}=*", re.IGNORECASE),
    # Number runs inside a path or a SHA are left alone: one touching '/', '\', '.', a hex letter or a digit before
    # it, or '/', '\', '.', '_', a hex letter or a digit after it. Other letters and '_' before it ('card_', 'acct')
    # don't stop a match. Which runs are cards is decided in _card_end.
    "card_number": re.compile(
        r"(?<![\d/\\.a-fA-F])\d(?:[ -]?\d){12,18}(?![\d/\\._a-fA-F])"
    ),
    "ssn": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "pan": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    # 12 digits starting 2-9, not part of a longer digit run (so a 16-digit number is not read as 12 digits + 4);
    # the Verhoeff checksum is checked on each match, as Aadhaar numbers carry one
    "aadhaar": re.compile(
        r"(?<![\d/\\.a-fA-F])(?<!\d[ -])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\d -]?\d)(?![/\\._a-fA-F])"
    ),
}


def _card_prefix_ok(digits: str) -> bool:
    """Issuer prefixes: 2-6 (Mastercard, Visa, Amex, Discover, ...), RuPay 81/82, UzCard 8600, Troy 9792, Humo 9860,
    and UATP 1 with exactly 15 digits. Other runs starting 1 (13, 16 and 19-digit epoch timestamps) are not cards."""
    return (
        digits[0] in "23456"
        or digits[:2] in ("81", "82")
        or digits[:4] in ("8600", "9792", "9860")
        or (digits[0] == "1" and len(digits) == 15)
    )


def _card_end(value: str) -> int | None:
    """End index of the longest card at the start of a matched run, or None. The card may end before the run does,
    at a separator: a card followed by its expiry or security code ('... 1111 12 27') is one longer run."""
    digits = re.sub(r"\D", "", value)
    seen = 0
    ends: list[tuple[int, int]] = []
    for i, ch in enumerate(value):
        if ch.isdigit():
            seen += 1
            if 13 <= seen <= 19 and (i + 1 == len(value) or value[i + 1] in " -"):
                ends.append((i + 1, seen))
    for end, n in reversed(ends):
        if _card_prefix_ok(digits[:n]) and _luhn_ok(digits[:n]):
            return end
    return None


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


_PEM_BEGIN = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"
)  # PEM and armored PGP
_PEM_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")
_PEM_PLACEHOLDER = "[REDACTED:pem_private_key]"
_PEM_START = re.compile(f"{_PEM_BEGIN.pattern}|{re.escape(_PEM_PLACEHOLDER)}")
# The base64 lines (and an END) that follow a BEGIN with no END in the same text, or an earlier pass's placeholder.
# A key pasted over several Jira ADF paragraphs is redacted field by field first (the BEGIN line becomes the
# placeholder); once chunking joins the fields, the body lines after the placeholder are caught here.
_PEM_BODY = re.compile(
    # key lines are long (64 characters); a short line counts only as the key's last line, right before its END, so
    # a short word on the line after a redacted key ("Done") is kept
    r"(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/=]{16,}[ \t]*(?=\r?\n|$))*"
    rf"(?:(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/=]{{1,15}}[ \t]*)?\s*{_PEM_END.pattern})?"
)


def _redact_pem(text: str, counts: dict[str, int]) -> str:
    """A private key from BEGIN to its END, or to the end of the base64 lines after it when no END follows. Linear in
    the text: once no END follows one BEGIN, none follows a later one, so the END is never searched for again."""
    out: list[str] = []
    pos, has_end = 0, True
    for start in _PEM_START.finditer(text):
        if start.start() < pos:  # inside a key already redacted
            continue
        real = start.group(0) != _PEM_PLACEHOLDER
        end = _PEM_END.search(text, start.end()) if real and has_end else None
        if real:
            has_end = end is not None
        body = None if end else _PEM_BODY.match(text, start.end())
        stop = end.end() if end else (body.end() if body else start.end())
        if not real and stop == start.end():  # a placeholder with no key lines after it
            continue
        out += [text[pos : start.start()], _PEM_PLACEHOLDER]
        pos = stop
        if real:
            counts["pem_private_key"] = counts.get("pem_private_key", 0) + 1
    return "".join(out) + text[pos:]


def redact(text: str) -> FilterResult:
    counts: dict[str, int] = {}

    def make_sub(kind: str) -> Callable[[re.Match[str]], str]:
        def sub(match: re.Match[str]) -> str:
            value = match.group(0)
            if kind == "card_number":
                end = _card_end(value)
                if end is None:
                    return value
                counts[kind] = counts.get(kind, 0) + 1
                return f"[REDACTED:{kind}]{value[end:]}"
            if kind == "aadhaar" and not _verhoeff_ok(re.sub(r"\D", "", value)):
                return value
            counts[kind] = counts.get(kind, 0) + 1
            return f"[REDACTED:{kind}]"

        return sub

    out = _redact_pem(text, counts)
    for kind, pattern in _PATTERNS.items():
        out = pattern.sub(make_sub(kind), out)
    return FilterResult(text=out, counts=counts)
