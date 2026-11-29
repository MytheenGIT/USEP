"""Conformance checker (P-009): does the code still say what a story or decision record claims?

Input is a claim (P-008) and what the code shows for its `terms` (a `CodeLookup`). Each term is either a plain name
("backoff", "RetryPolicy") or `name=value` ("max_retries=3"). The verdict, by fixed rules (no model):

- aligned: every term is found, and every `name=value` term has that value in the code.
- contradicted: a `name=value` term is found in the code with a different value. This wins over everything else,
  because the code says the opposite of the claim.
- drifted: some terms are found and others are not: the code matches part of the claim.
- unverified: nothing can be said. The claim is not checkable or has no terms, there is no code in scope, or none of
  the terms occurs in the code (it may be implemented under other names; absence alone is not drift).

The verdict carries the terms behind it and the evidence refs of the code that was compared, so a reader can check it.
Which code is "in scope" for a claim (the repositories its story's merge requests changed, a module) is the
lookup's business: the claim and its scope go in, hits come out.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pipeline.domain.claims import Claim

ALIGNED, DRIFTED, CONTRADICTED, UNVERIFIED = (
    "aligned",
    "drifted",
    "contradicted",
    "unverified",
)


@dataclass(frozen=True)
class Hit:
    """One place the code shows a term."""

    term: str  # the name that was looked for
    evidence_ref: str  # the chunk text that shows it
    value: str | None = (
        None  # what the code assigns to it (a constant, a pinned version), when it says
    )


@dataclass(frozen=True)
class Lookup:
    code_present: bool  # there is any code in scope at all
    hits: list[Hit] = field(default_factory=list)


@dataclass(frozen=True)
class Verdict:
    claim_id: str
    status: str  # aligned, drifted, contradicted or unverified
    reason: str
    found: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    conflicting: tuple[str, ...] = ()  # "max_retries: claim 3, code 5"
    unconfirmed: tuple[str, ...] = ()  # the code names it but no value can be read
    evidence_refs: tuple[str, ...] = ()
    checked_at: str = ""


def _split(term: str) -> tuple[str, str | None]:
    name, sep, value = term.partition("=")
    return name.strip(), (_norm(value) if sep else None)


def _norm(value: str) -> str:
    return value.strip().strip("\"'").lower()


def check(claim: Claim, lookup: Lookup, now: datetime | None = None) -> Verdict:
    stamp = (now or datetime.now(UTC)).isoformat()

    def verdict(status: str, reason: str, **fields: tuple[str, ...]) -> Verdict:
        return Verdict(claim.claim_id, status, reason, checked_at=stamp, **fields)

    if not claim.checkable or not claim.terms:
        return verdict(UNVERIFIED, "the claim has nothing code could show")
    if not lookup.code_present:
        return verdict(UNVERIFIED, "there is no code in scope")
    found: list[str] = []
    missing: list[str] = []
    conflicting: list[str] = []
    unconfirmed: list[str] = []
    refs: dict[str, None] = {}
    for term in claim.terms:
        name, wanted = _split(term)
        hits = [h for h in lookup.hits if h.term == name]
        if not hits:
            missing.append(term)
            continue
        if wanted is not None:
            seen = [h for h in hits if h.value is not None]
            if seen and not any(_norm(h.value or "") == wanted for h in seen):
                conflicting.append(f"{name}: claim {wanted}, code {seen[0].value}")
                refs.update({h.evidence_ref: None for h in seen})
                continue
            if (
                not seen
            ):  # the name is there but its value is not known: that confirms nothing
                unconfirmed.append(term)
                refs.update({h.evidence_ref: None for h in hits})
                continue
        found.append(term)
        refs.update({h.evidence_ref: None for h in hits})
    parts = {
        "found": tuple(found),
        "missing": tuple(missing),
        "conflicting": tuple(conflicting),
        "unconfirmed": tuple(unconfirmed),
        "evidence_refs": tuple(refs),
    }
    if conflicting:
        return verdict(CONTRADICTED, "the code gives a different value", **parts)
    if found and missing:
        return verdict(DRIFTED, "the code matches only part of the claim", **parts)
    if unconfirmed:
        return verdict(
            UNVERIFIED, "the code names it but no value can be read", **parts
        )
    if found:
        return verdict(ALIGNED, "every term is found in the code", **parts)
    return verdict(UNVERIFIED, "none of the terms occurs in the code in scope", **parts)


CodeLookupFn = Callable[[Claim], Lookup]


def check_all(
    claims: Sequence[Claim],
    lookup_for: CodeLookupFn,
    now: datetime | None = None,
) -> list[Verdict]:
    """A verdict per claim. `lookup_for(claim)` returns what the code in the claim's scope shows."""
    return [check(c, lookup_for(c), now) for c in claims]
