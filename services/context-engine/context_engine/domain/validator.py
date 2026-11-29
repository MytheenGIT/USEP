"""Module 5: citation validator (spec section 5, plan Step 4).

Each claim is checked against the chunks it cites:
  1. invalid_id      - a cited ID was not in the retrieved set
  2. not_visible     - the cited chunk is not visible to the requester
  3. unsupported     - key terms or numbers from the claim are missing from the chunk
  4. needs_judge     - the claim has a negation or a number; the term check alone is not enough
  5. supported       - all checks pass

The term check alone cannot see negation, so a negated or numeric claim is only
supported when an injected judge says yes. Without a judge it stays needs_judge.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

_NEGATION = re.compile(
    r"\b(?:not|no|never|none|nothing|nobody|nowhere|neither|nor|cannot|without|\w+n['’]t)\b",
    re.I,
)  # any n't contraction, with a straight or curly apostrophe
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "are",
    "was",
    "were",
    "from",
    "into",
    "have",
    "has",
    "had",
    "its",
    "their",
    "they",
    "them",
    "which",
    "when",
    "where",
    "about",
}


@dataclass
class Claim:
    text: str
    chunk_ids: list[str]


@dataclass
class RetrievedChunk:
    chunk_id: str
    text: str
    visible_principals: set[str]


@dataclass
class Verdict:
    claim: Claim
    status: str  # invalid_id | not_visible | unsupported | needs_judge | supported
    reason: str


def _terms(text: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", text.lower()) if w not in _STOP
    }


def _numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text))


def term_support(claim_text: str, chunk_text: str, threshold: float = 0.6) -> bool:
    terms = _terms(claim_text)
    if not terms:
        return False
    chunk_terms, lowered = _terms(chunk_text), chunk_text.lower()
    found = sum(1 for t in terms if t in chunk_terms or t in lowered)
    return found / len(terms) >= threshold


def _negated_in_source(claim_text: str, source: str) -> bool:
    """True when the claim does not negate anything but a sentence of the source that shares at least half of the
    claim's key terms does ('payments retry' against 'payments never retry'). The term check cannot see that.
    """
    terms = _terms(claim_text)
    if not terms or _NEGATION.search(claim_text):
        return False
    need = max(1, len(terms) // 2)
    return any(
        _NEGATION.search(sentence) and len(terms & _terms(sentence)) >= need
        for sentence in re.split(r"(?<=[.!?])\s+|\n", source)
    )


def validate(
    claims: list[Claim],
    retrieved: dict[str, RetrievedChunk],
    requester_principals: set[str],
    judge: Callable[[str, str], bool] | None = None,
) -> list[Verdict]:
    verdicts: list[Verdict] = []
    for claim in claims:
        verdicts.append(_check(claim, retrieved, requester_principals, judge))
    return verdicts


def _check(
    claim: Claim,
    retrieved: dict[str, RetrievedChunk],
    principals: set[str],
    judge: Callable[[str, str], bool] | None,
) -> Verdict:
    if not claim.chunk_ids:
        return Verdict(claim, "unsupported", "no citation")
    for cid in claim.chunk_ids:
        chunk = retrieved.get(cid)
        if chunk is None:
            return Verdict(claim, "invalid_id", f"{cid} was not in the retrieved set")
        if not (chunk.visible_principals & principals):
            return Verdict(
                claim, "not_visible", f"{cid} is not visible to the requester"
            )
    texts = [retrieved[cid].text for cid in claim.chunk_ids]
    combined = "\n".join(texts)
    if not term_support(claim.text, combined):
        return Verdict(
            claim,
            "unsupported",
            "key terms of the claim are missing from the cited chunks",
        )
    numbers_missing = _numbers(claim.text) - _numbers(combined)
    if numbers_missing:
        return Verdict(
            claim,
            "unsupported",
            f"numbers not in cited chunks: {sorted(numbers_missing)}",
        )
    if (
        _NEGATION.search(claim.text)
        or _NUMBER.search(claim.text)
        or _negated_in_source(claim.text, combined)
    ):
        if judge is None:
            return Verdict(
                claim, "needs_judge", "negation or number present; no judge configured"
            )
        if judge(claim.text, combined):
            return Verdict(claim, "supported", "judge confirmed")
        return Verdict(claim, "unsupported", "judge did not confirm")
    return Verdict(claim, "supported", "terms and sources match")


def keep_supported(verdicts: list[Verdict]) -> tuple[list[Claim], bool]:
    """Returns the supported claims, and whether any claim was dropped (answer is then 'partially supported')."""
    kept = [v.claim for v in verdicts if v.status == "supported"]
    return kept, len(kept) != len(verdicts)
