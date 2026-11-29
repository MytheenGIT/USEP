"""The conformance checker: aligned, drifted, contradicted or unverified, by fixed rules."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from pipeline.domain.claims import Claim
from pipeline.domain.conformance import (
    ALIGNED,
    CONTRADICTED,
    DRIFTED,
    UNVERIFIED,
    Hit,
    Lookup,
    check,
)
from pipeline.service import PipelineDeps, check_conformance

from tests.test_pipeline import Audit

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def claim(*terms, checkable=True, cid="c1"):
    return Claim(
        cid, "jira/issue/PAY-1", "requirement", "worker", "s", "q", terms, checkable
    )


def verdict(c, *hits, present=True):
    return check(c, Lookup(present, list(hits)), NOW)


def test_every_term_found_is_aligned_and_the_evidence_is_listed_once():
    v = verdict(
        claim("backoff", "retry"),
        Hit("backoff", "e1"),
        Hit("retry", "e1"),
        Hit("retry", "e2"),
    )
    assert (v.status, v.found, v.missing, v.evidence_refs) == (
        ALIGNED,
        ("backoff", "retry"),
        (),
        ("e1", "e2"),
    )
    assert v.checked_at == NOW.isoformat()


def test_a_value_that_matches_is_aligned_ignoring_case_and_quotes():
    assert verdict(claim("mode=Fast"), Hit("mode", "e1", "'fast'")).status == ALIGNED


def test_a_different_value_is_contradicted_even_when_other_terms_are_missing():
    v = verdict(claim("max_retries=3", "backoff"), Hit("max_retries", "e1", "5"))
    assert v.status == CONTRADICTED
    assert v.conflicting == ("max_retries: claim 3, code 5",)
    assert v.missing == ("backoff",) and v.evidence_refs == ("e1",)


def test_one_matching_value_among_several_hits_is_enough():
    hits = [Hit("max_retries", "e1", "5"), Hit("max_retries", "e2", "3")]
    assert verdict(claim("max_retries=3"), *hits).status == ALIGNED


def test_a_name_found_without_a_readable_value_does_not_confirm_a_value_claim():
    v = verdict(claim("max_retries=3"), Hit("max_retries", "e1"))
    assert (v.status, v.unconfirmed, v.found) == (UNVERIFIED, ("max_retries=3",), ())
    assert "no value can be read" in v.reason and v.evidence_refs == ("e1",)


def test_an_unconfirmed_value_keeps_the_rest_from_being_aligned_but_a_missing_term_is_still_drift():
    hits = [Hit("backoff", "e1"), Hit("max_retries", "e2")]
    assert verdict(claim("backoff", "max_retries=3"), *hits).status == UNVERIFIED
    assert verdict(claim("backoff", "max_retries=3", "jitter"), *hits).status == DRIFTED


def test_some_terms_found_and_some_missing_is_drifted():
    v = verdict(claim("backoff", "jitter"), Hit("backoff", "e1"))
    assert (v.status, v.found, v.missing) == (DRIFTED, ("backoff",), ("jitter",))


@pytest.mark.parametrize(
    ("c", "lookup", "why"),
    [
        (
            claim("a", checkable=False),
            Lookup(True, [Hit("a", "e")]),
            "nothing code could show",
        ),
        (claim(), Lookup(True), "nothing code could show"),
        (claim("a"), Lookup(False, [Hit("a", "e")]), "no code in scope"),
        (claim("a", "b"), Lookup(True, []), "none of the terms"),
    ],
)
def test_when_nothing_can_be_said_the_claim_is_unverified(c, lookup, why):
    v = check(c, lookup, NOW)
    assert v.status == UNVERIFIED and why in v.reason


class Observations:
    def lookup(self, c):
        return Lookup(True, [Hit(c.terms[0], "e1")])


class VerdictStore:
    def __init__(self):
        self.saved, self.closed = [], 0

    def save_verdicts(self, verdicts):
        self.saved += verdicts

    def commit(self):
        pass

    def close(self):
        self.closed += 1


def deps(store, observations=None):
    observations = observations or Observations()
    audit = Audit()
    return audit, PipelineDeps(
        repo_factory=lambda t: None,
        audit_factory=audit.factory,
        code_observations_factory=lambda t: observations,
        conformance_store_factory=lambda t: store,
    )


def test_the_job_stores_one_verdict_per_claim_and_audits_the_counts():
    store = VerdictStore()
    audit, d = deps(store)
    claims = [claim("a", cid="c1"), claim("b", "z", cid="c2")]
    counts = check_conformance(claims, "t", "tr", d)
    assert counts == {ALIGNED: 1, DRIFTED: 1}
    assert [v.claim_id for v in store.saved] == ["c1", "c2"]
    assert audit.rows[-1]["action"] == "conformance_checked" and store.closed == 1


def test_a_lookup_failure_saves_nothing_and_no_configuration_fails_closed():
    class Broken:
        def lookup(self, c):
            raise RuntimeError("db down")

    store = VerdictStore()
    _, d = deps(store, Broken())
    with pytest.raises(RuntimeError):
        check_conformance([claim("a")], "t", "tr", d)
    assert store.saved == []
    with pytest.raises(RuntimeError):
        check_conformance([], "t", "tr", replace(d, code_observations_factory=None))
