"""The sensitive-data detector: a pure function returning counts and reason codes.

See D3 and section 5.6.

It never returns matched text, and its result must never be logged or stored beyond the counts
themselves.
"""

from __future__ import annotations

import re
from typing import Any

from usep.ingestion.domain.codes import QuarantineReason
from usep.ingestion.domain.sensitive import DetectionResult
from usep.ingestion.sensitive import patterns as p


def _count_secrets(text: str) -> int:
    """Count secret matches.

    A generic key-name match that sits on a credential a specific pattern already matched is the same secret, so it is
    not counted twice.
    """
    specific = [
        m.span()
        for name, pattern in p.SECRET_PATTERNS.items()
        if name != "generic_secret_assignment"
        for m in pattern.finditer(text)
    ]
    count = sum(
        len(pattern.findall(text))
        for name, pattern in p.SECRET_PATTERNS.items()
        if name != "generic_secret_assignment"
    )
    for m in p.GENERIC_SECRET_ASSIGNMENT_RE.finditer(text):
        if not any(start < m.end() and m.start() < end for start, end in specific):
            count += 1
    return count


def _digits(text: str) -> str:
    """The decimal digits of `text` as ASCII, so digits from other scripts are checked too."""
    return "".join(str(int(ch)) for ch in text if ch.isdecimal())


def _groups(candidate: str) -> list[str]:
    """Split a run of digits and separators into its digit groups."""
    for separator in p.CARD_GROUP_SEPARATORS:
        candidate = candidate.replace(separator, " ")
    return candidate.split()


def _holds_card_number(candidate: str) -> bool:
    """Whether a 13 to 19 digit card number is in `candidate`, separators ignored.

    Two checks. Runs of whole digit groups: a card next to another number (`4111111111111111 5`). And the start or the
    end of the joined digits: a card glued to a longer run (`41111111111111111234`). Interior windows of one unbroken
    run are not tried, because they find cards inside long numbers (timestamps, IDs) too often.
    """
    groups = _groups(candidate)
    for start in range(len(groups)):
        digits = ""
        for group in groups[start:]:
            digits += _digits(group)
            if len(digits) > p.CARD_MAX_DIGITS:
                break  # a longer run cannot be a card; stopping here keeps this linear in the number of groups
            if _is_card(digits):
                return True
    joined = "".join(_digits(group) for group in groups)
    ends = {joined[:n] for n in range(p.CARD_MIN_DIGITS, min(p.CARD_MAX_DIGITS, len(joined)) + 1)}
    ends |= {joined[-n:] for n in range(p.CARD_MIN_DIGITS, min(p.CARD_MAX_DIGITS, len(joined)) + 1)}
    return any(_is_card(window) for window in ends)


def _is_card(digits: str) -> bool:
    return (
        p.CARD_MIN_DIGITS <= len(digits) <= p.CARD_MAX_DIGITS
        and p.plausible_card_prefix(digits)
        and p.luhn_is_valid(digits)
    )


def _count_cards(text: str) -> int:
    return sum(1 for match in p.CARD_CANDIDATE_RE.finditer(text) if _holds_card_number(match.group()))


def _count_aadhaar(text: str) -> int:
    return sum(
        1 for match in p.AADHAAR_CANDIDATE_RE.finditer(text) if p.verhoeff_is_valid(_digits(match.group()))
    )


def _ascii_digits(text: str) -> str:
    """`text` with digits from other scripts written as ASCII, so the SSN rules treat them alike."""
    return "".join(str(int(ch)) if ch.isdecimal() else ch for ch in text)


def _count_ssn(text: str) -> int:
    return sum(
        1 for match in p.SSN_CANDIDATE_RE.finditer(text) if p.ssn_is_plausible(_ascii_digits(match.group()))
    )


def _count_pii(text: str) -> int:
    return _count_cards(text) + _count_aadhaar(text) + len(p.PAN_RE.findall(text)) + _count_ssn(text)


def detect(text: str) -> DetectionResult:
    """Scan `text` for secret and personal-data shapes.

    Returns counts keyed by reason code (`Q-SECRET`, `Q-PII`) with zero-count keys omitted, and
    `matched` true if either count is non-zero.

    Passport, driver's-licence and patient-record identifiers are not detected —
    no format is defined in any source document (section 5.6: "Do not guess").
    """
    raw_counts: dict[str, int] = {
        QuarantineReason.SECRET: _count_secrets(text),
        QuarantineReason.PII: _count_pii(text),
    }
    counts = {code: count for code, count in raw_counts.items() if count}
    return DetectionResult(counts=counts, matched=bool(counts))


# Key words that suggest sensitive data. An integer is scanned only under one. Words match whole, so `shipping` is
# not `pin` and `monkey` is not `key`.
_SENSITIVE_KEY_WORDS = frozenset(
    {
        "card",
        "pan",
        "account",
        "acct",
        "aadhaar",
        "adhaar",
        "ssn",
        "national",
        "passport",
        "pin",
        "secret",
        "password",
        "passwd",
        "token",
        "key",
        "number",
        "cc",
    }
)
_KEY_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
_AADHAAR_DIGITS = 12  # the shortest integer scanned under any key: an Aadhaar-length number
# Pagination tokens (`nextPageToken`, `page_token`, `continuation_token`) are not credentials; they are renamed.
_PAGINATION_TOKEN_KEY = re.compile(
    r"(?i)next[_-]?page[_-]?token|page[_-]?token|next[_-]?token|continuation[_-]?token"
)


_SSN_DIGITS = 9


def _has_key_word(key: str, word: str) -> bool:
    return any(w.lower() == word for w in _KEY_WORD.findall(key))


def _is_sensitive_key(key: str) -> bool:
    words = {word.lower() for word in _KEY_WORD.findall(key)}
    return any(word in _SENSITIVE_KEY_WORDS or word.rstrip("s") in _SENSITIVE_KEY_WORDS for word in words)


def _scan_label(key: str) -> str:
    """The key as the scan sees it: a pagination token keeps no credential-looking name."""
    return "page_cursor" if _PAGINATION_TOKEN_KEY.fullmatch(key) else key


def payload_text(payload: Any, key: str | None = None) -> str:  # noqa: PLR0911 - one branch per JSON type
    """The string values of a JSON-like payload, one per line, each written as `key=value` under its key.

    The key is kept so a secret named by its key (`"password": "..."`) is scanned in context.

    Integers are scanned only under a sensitive key name (see `_SENSITIVE_KEY_WORDS`); a bare integer under a neutral
    key is a recorded gap (docs/plans/ASSUMPTIONS.md). Floats, booleans and nulls are not scanned: long decimals (Figma
    colours, timestamps) pass the card checksum by chance.
    """
    if isinstance(payload, bool):
        return ""
    if isinstance(payload, int):
        # An integer is scanned only under a sensitive key. Scanning every long integer would quarantine about one in ten
        # snowflake, tweet and database IDs (they pass the checksum by chance), which costs more than the rare card sent
        # as a bare number under a neutral key. That residual gap is recorded in docs/plans/ASSUMPTIONS.md.
        if key is not None and _is_sensitive_key(key):
            digits = str(abs(payload))
            if len(digits) == _SSN_DIGITS and _has_key_word(key, "ssn"):
                # Written with the separators the SSN rule matches, so its area/group/serial checks apply to the number.
                return f"{key}={digits[:3]}-{digits[3:5]}-{digits[5:]}"
            return f"{key}={payload}"
        # Under any other key an integer is checked exactly as its string form is: a 12-19 digit number goes through the
        # Aadhaar, card, prefix and checksum rules. That quarantines about one numeric ID in ten, as the string form
        # always has (ASSUMPTIONS.md). Anything shorter stays unscanned.
        if _AADHAAR_DIGITS <= len(str(abs(payload))) <= p.CARD_MAX_DIGITS:
            return str(payload) if key is None else f"{key}={payload}"
        return ""
    if isinstance(payload, str):
        return payload if key is None else f"{key}={payload}"
    if isinstance(payload, dict):
        parts: list[str] = []
        for k, v in payload.items():
            label = _scan_label(str(k))
            # A value nested under a sensitive key takes that key's name: `{"password": {"value": "x"}}` is a password.
            if key is not None and _is_sensitive_key(key) and not _is_sensitive_key(label):
                label = key
            parts.append(label)  # a card or Aadhaar number can be a key, whatever its value is
            if t := payload_text(v, label):
                parts.append(t)
        return "\n".join(parts)
    if isinstance(payload, (list, tuple)):
        return "\n".join(t for v in payload if (t := payload_text(v, key)))
    return ""
