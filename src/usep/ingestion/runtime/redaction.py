"""Redact credential-bearing headers and bearer tokens before anything is logged.

Ground rule, section 1: no secret value in logs (also sections 5.7 and 8).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from usep.ingestion.ports.secrets import REDACTED
from usep.ingestion.sensitive.patterns import SECRET_PATTERNS

REDACTED_HEADER_NAMES = frozenset(
    {
        "authorization",
        "private-token",
        "cookie",
        "set-cookie",
        "job-token",
        "x-api-key",
        "proxy-authorization",
        "x-gitlab-token",
        "x-amz-security-token",
        "x-auth-token",
        "x-vault-token",
        "x-atlassian-token",
    }
)

_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9\-_.=+/~]{8,}", re.IGNORECASE)
# The whole armored key, header to footer. With no footer (a message cut short), everything after the header.
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)


def redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """A copy of `headers` with every credential-bearing header's value replaced."""
    return {
        name: (REDACTED if name.lower() in REDACTED_HEADER_NAMES else value)
        for name, value in headers.items()
    }


def redact_text(text: str) -> str:
    """Redact a bearer token or any other secret the detector knows, anywhere in free text.

    For example, an exception message that happened to echo a header.
    """
    text = _PRIVATE_KEY_BLOCK_RE.sub(REDACTED, text)
    text = _BEARER_RE.sub(f"Bearer {REDACTED}", text)
    for pattern in SECRET_PATTERNS.values():
        text = pattern.sub(REDACTED, text)
    return text
