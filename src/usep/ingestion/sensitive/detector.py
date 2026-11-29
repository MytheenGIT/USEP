"""The sensitive-data detector: a pure function returning counts and reason codes.

See D3 and section 5.6.

It never returns matched text, and its result must never be logged or stored beyond the counts
themselves.
"""

from __future__ import annotations

from usep.ingestion.domain.codes import QuarantineReason
from usep.ingestion.domain.sensitive import DetectionResult
from usep.ingestion.sensitive import patterns as p


def _count_secrets(text: str) -> int:
    return sum(len(pattern.findall(text)) for pattern in p.SECRET_PATTERNS.values())


def _digits(text: str) -> str:
    """The decimal digits of `text` as ASCII, so digits from other scripts are checked too."""
    return "".join(str(int(ch)) for ch in text if ch.isdecimal())


def _groups(candidate: str) -> list[str]:
    """Split a run of digits and separators into its digit groups."""
    for separator in p.CARD_GROUP_SEPARATORS:
        candidate = candidate.replace(separator, " ")
    return candidate.split()


def _holds_card_number(candidate: str) -> bool:
    """Whether some run of whole digit groups in `candidate` is a card number.

    Trying each run of groups, not only the whole candidate, finds a card that sits next to
    another number, such as `4111111111111111 5`.
    """
    groups = _groups(candidate)
    for start in range(len(groups)):
        digits = ""
        for group in groups[start:]:
            digits += _digits(group)
            if (
                len(digits) >= p.CARD_MIN_DIGITS
                and p.plausible_card_prefix(digits)
                and p.luhn_is_valid(digits)
            ):
                return True
    return False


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
