"""Pattern and checksum definitions for the sensitive-data detector (section 5.6).

Every pattern here detects a *shape*, never confirms identity — a Luhn- or
Verhoeff-valid number is still just a number that could plausibly be a real one, and
is treated as a match regardless. Passport, driver's-licence and patient-record
identifiers have no format defined in any source document and are deliberately not
implemented (open item, final report).
"""

from __future__ import annotations

import re

# ---- secrets (Q-SECRET) -----------------------------------------------------------
GITLAB_PAT_RE = re.compile(r"glpat-[A-Za-z0-9_-]{20,}")
ATLASSIAN_TOKEN_RE = re.compile(r"ATATT3[A-Za-z0-9+/_=-]{20,}")
AWS_ACCESS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
PEM_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")
BEARER_TOKEN_RE = re.compile(r"Bearer\s+[A-Za-z0-9\-_.=+/~]{20,}", re.IGNORECASE)
GITHUB_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")
SLACK_TOKEN_RE = re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")
STRIPE_LIVE_KEY_RE = re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{24,}\b")
# The 40-character secret half of an AWS key pair is only recognisable by the name next to it.
AWS_SECRET_KEY_RE = re.compile(
    r"(?i)aws_secret_access_key[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])"
)
# A value that is a placeholder or a reference, not a secret. Each exemption must cover the whole value, so a real
# password that merely starts with a placeholder-looking word is still caught. A value ends at whitespace or a
# delimiter; `_END` is that boundary.
_END = r"(?=[\s\"',;}]|$)"
GENERIC_SECRET_ASSIGNMENT_RE = re.compile(
    # Key names. A `token` or `secret` with any vendor prefix counts (`GITLAB_TOKEN`, `db_secret`). Pagination fields
    # such as `nextPageToken` are renamed to a neutral key by `payload_text` before this scan.
    r"(?i)(?:passwords?|passwd|(?<![A-Za-z])pwd|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret"
    r"|secret[_-]?key|(?<![A-Za-z0-9])[A-Za-z0-9]*[_-]?secret|(?<![A-Za-z0-9])[A-Za-z0-9]*[_-]?token)[\"']?[ \t]*[:=][ \t]*[\"']?"
    r"(?!"
    r"(?:\*+|[xX]+|\.+|-+)"
    + _END  # masked: ********, xxxxxxxx
    + r"|<[^>]*(?i:redact|placeholder|your|value|changeme|todo)[^>]*>"  # <redacted-value>
    + r"|(?-i:\$\{[A-Z_][A-Z0-9_]*\})"
    + _END  # ${DB_PASSWORD}: a braced template reference; a bare $NAME can be a literal
    + r"|(?-i:env:[A-Z_][A-Z0-9_]*)"
    + _END  # env:NAME, an all-caps environment variable name
    + r"|vault:[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+"
    + _END  # vault:path/to/secret: a Vault path has a slash
    + r"|process\.env\.[A-Za-z_]\w*|os\.environ|getenv\("
    + _END  # code that reads a secret
    + r"|(?-i:(?:config|settings|secrets|self|process|os)\.[a-z_][a-z0-9_.]*)"
    + _END  # config.api_key
    + r"|(?-i:[A-Za-z_][\w.]*\(\))"
    + _END  # secret_manager.get(), get_secret_key()
    + r"|(?-i:YOUR_[A-Z0-9_]+|REPLACE_[A-Z0-9_]+)"
    + _END  # YOUR_API_KEY_HERE
    + r"|(?i:change[_-]me(?:[_-]\w+)*|example|placeholder|todo)"
    + _END
    + r")"
    + r"[^\s\"',;]{3,}"  # a key name next to a value is enough; values under three characters are not flagged
)

SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "gitlab_pat": GITLAB_PAT_RE,
    "atlassian_token": ATLASSIAN_TOKEN_RE,
    "aws_access_key": AWS_ACCESS_KEY_RE,
    "aws_secret_key": AWS_SECRET_KEY_RE,
    "pem_private_key": PEM_PRIVATE_KEY_RE,
    "bearer_token": BEARER_TOKEN_RE,
    "github_token": GITHUB_TOKEN_RE,
    "slack_token": SLACK_TOKEN_RE,
    "stripe_live_key": STRIPE_LIVE_KEY_RE,
    "generic_secret_assignment": GENERIC_SECRET_ASSIGNMENT_RE,
}

# ---- personal data (Q-PII) ---------------------------------------------------------
CARD_MIN_DIGITS = 13
CARD_MAX_DIGITS = 19
UATP_DIGITS = 15
# The `.` guards keep a float such as 0.4111111111111111 from being read as a card number.
# Any run of digits (with optional separators) of card length or longer. The detector then checks each 13-19 digit
# window of the run, so a card glued to a longer number is still found.
CARD_CANDIDATE_RE = re.compile(rf"(?<!\d)(?<!\d\.)(?:\d[ -]?){{{CARD_MIN_DIGITS},}}(?!\d)(?!\.\d)")
# 12 digits, written plain or in groups of four separated by one space or hyphen. The lookarounds keep
# a match from starting or ending inside a longer digit group, such as a card number.
# A plain 12-digit number is matched on purpose: about one in ten 12-digit IDs passes the checksum and
# is quarantined. That is visible (quarantine record, audit event, warning log) and reviewable for 30
# days, while a miss would store an Aadhaar number. The detection owner should confirm the trade-off.
AADHAAR_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?<!\d[ -])(?<!\d\.)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![ -]?\d)(?!\.\d)"
)
CARD_GROUP_SEPARATORS = (" ", "-")
# A PAN is five letters, four digits and a letter. Any case counts: a PAN typed in lowercase is still personal
# data, and a leak is worse than a reviewable false positive. `_` or punctuation may touch it; a letter or digit
# next to it means it is part of a longer word.
# Rejected as false positives: identifiers that happen to have this shape (rare, quarantined and reviewable).
PAN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}\d{4}[A-Za-z](?![A-Za-z0-9])")
# An SSN is matched with hyphens or spaces. A plain 9-digit number is not: nearly any 9-digit ID passes
# the plausibility checks, so matching it would quarantine ordinary numeric IDs.
SSN_CANDIDATE_RE = re.compile(r"(?<!\d)\d{3}[ -]\d{2}[ -]\d{4}(?!\d)")


def plausible_card_prefix(digits: str) -> bool:
    """False for a number that starts with 1 but is not 15 digits long.

    Only UATP cards (15 digits) start with 1, while epoch-millisecond, microsecond and nanosecond
    timestamps (13, 16 and 19 digits) start with 1 until 2033 and would otherwise pass Luhn about
    one time in ten.
    """
    return digits[0] != "1" or len(digits) == UATP_DIGITS


LUHN_DIGIT_CEILING = 9
LUHN_MODULUS = 10


def luhn_is_valid(digits: str) -> bool:
    """Standard Luhn check over a cleaned (digits-only) card-number candidate."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > LUHN_DIGIT_CEILING:
                d -= LUHN_DIGIT_CEILING
        total += d
    return total % LUHN_MODULUS == 0


_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]


def verhoeff_is_valid(digits: str) -> bool:
    """Standard Verhoeff check over a 12-digit Aadhaar-shaped candidate."""
    checksum = 0
    for i, ch in enumerate(reversed(digits)):
        checksum = _VERHOEFF_D[checksum][_VERHOEFF_P[i % 8][int(ch)]]
    return checksum == 0


SSN_INVALID_AREAS = ("000", "666")
SSN_RESERVED_AREA_FLOOR = 900


def ssn_is_plausible(value: str) -> bool:
    """Return whether an NNN-NN-NNNN (or NNN NN NNNN) string is in a valid SSN range.

    Excludes the invalid ranges (area 000, 666 and 900-999; group 00; serial 0000), so an obviously
    invalid string does not match.
    """
    area, group, serial = value[0:3], value[4:6], value[7:11]
    if area in SSN_INVALID_AREAS or int(area) >= SSN_RESERVED_AREA_FLOOR:
        return False
    if group == "00":
        return False
    return serial != "0000"
