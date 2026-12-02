"""Sensitivity label from rules only: the source's own restriction, keywords in the text, and any secret or personal
data that was masked. The highest label that applies wins; the default is INTERNAL."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from usep.ingestion.sensitive.detector import payload_text

LEVELS = ("PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED")
KEYWORDS = re.compile(r"\b(?:confidential|internal only|do not distribute|nda|salary)\b", re.IGNORECASE)


def _restricted_by_source(acl: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    return bool(
        acl.get("private") is True
        or acl.get("visibility") == "private"
        or acl.get("security_level")
        or acl.get("read_restriction_groups")
        or payload.get("confidential") is True
    )


def classify(payload: Mapping[str, Any], acl: Mapping[str, Any], mask_counts: Mapping[str, int]) -> str:
    hits = ["PUBLIC" if acl.get("visibility") == "public" else "INTERNAL"]
    if _restricted_by_source(acl, payload) or KEYWORDS.search(payload_text(payload)):
        hits.append("CONFIDENTIAL")
    if mask_counts:
        hits.append("RESTRICTED")
    return max(hits, key=LEVELS.index)
