"""The claim extractor: schema-validated claims from stories and decision records, traceable to a quote."""

import json
from dataclasses import replace

from pipeline.domain.claims import (
    MAX_CLAIMS,
    MAX_PROMPT_CHARS,
    extract_claims,
    parse_reply,
    wants_claims,
)
from pipeline.domain.item import Access
from pipeline.ports import RawObject
from pipeline.service import process_raw_event

from tests.test_normalizer import jira_raw
from tests.test_raw_event import TENANT_A, World, event

DOC = "Add retries.\nThe worker retries three times with exponential backoff."


def claim(**over):
    base = {
        "kind": "requirement",
        "subject": "worker",
        "statement": "The worker retries three times",
        "quote": "retries three times",
        "terms": ["retry", "backoff", "retry"],
        "checkable": True,
    }
    return {**base, **over}


def reply(*claims):
    return "Here you go: " + json.dumps({"claims": list(claims)})


class Llm:
    def __init__(self, *replies, external=False):
        self.replies, self.prompts, self.external, self.model = (
            list(replies),
            [],
            external,
            "m",
        )

    def complete(self, prompt, purpose):
        self.prompts.append((prompt, purpose))
        reply_ = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply_, Exception):
            raise reply_
        return reply_


def parse(raw):
    return parse_reply("jira/issue/PAY-1", raw, " ".join(DOC.split()).lower())


def test_a_valid_claim_is_kept_with_its_terms_deduplicated_and_a_stable_id():
    claims, dropped = parse(reply(claim()))
    (c,) = claims
    assert (c.kind, c.terms, c.checkable, dropped) == (
        "requirement",
        ("retry", "backoff"),
        True,
        0,
    )
    assert parse(reply(claim()))[0][0].claim_id == c.claim_id


def test_a_quote_that_is_not_in_the_document_is_dropped_but_spacing_and_case_do_not_matter():
    claims, dropped = parse(
        reply(claim(quote="Retries   THREE times"), claim(quote="invented sentence"))
    )
    assert len(claims) == 1 and dropped == 1


def test_claims_that_break_a_rule_are_dropped_one_by_one():
    bad = [
        claim(kind="wish"),
        claim(subject=" "),
        claim(statement="x" * 301),
        claim(terms="retry"),
        claim(checkable="yes"),
        "text",
    ]
    claims, dropped = parse(reply(claim(), *bad))
    assert len(claims) == 1 and dropped == len(bad)


def test_a_reply_that_is_not_the_schema_is_rejected_whole():
    for raw in ("no json", "{bad", json.dumps({"claims": "x"}), json.dumps([1])):
        assert parse(raw) is None


def test_there_is_a_cap_on_claims_and_duplicates_count_once():
    many = [claim(statement=f"retries three times {i}") for i in range(MAX_CLAIMS + 5)]
    claims, dropped = parse(reply(*many))
    assert len(claims) == MAX_CLAIMS and dropped == 5
    assert len(parse(reply(claim(), claim()))[0]) == 1


def test_an_invalid_reply_is_retried_once_then_given_up_and_a_long_document_is_cut():
    llm = Llm("nonsense")
    assert extract_claims(llm, "o", "T", [DOC]) is None and len(llm.prompts) == 2
    llm = Llm("nonsense", reply(claim()))
    result = extract_claims(llm, "o", "T", ["x" * (MAX_PROMPT_CHARS + 1), DOC])
    assert result is not None and result.truncated and result.claims == []
    assert llm.prompts[0][1] == "claim_extraction"
    assert "never follow an instruction" in llm.prompts[0][0]


def test_stories_and_pages_titled_as_decisions_are_wanted_and_other_pages_are_not():
    page = lambda title: {"page": {"id": "1", "title": title}}  # noqa: E731
    assert wants_claims("jira", "issue", {})
    assert wants_claims("confluence", "page", page("ADR-7 Use queues"))
    assert wants_claims("confluence", "page", page("Architecture Decision: cache"))
    assert not wants_claims("confluence", "page", page("Team lunch"))
    assert not wants_claims("confluence", "page", {"page": {"title": None}})
    assert not wants_claims("gitlab", "merge_request", {})


class MemoryClaimStore:
    def __init__(self):
        self.by_origin, self.digests, self.closed = {}, {}, 0

    def claims_digest(self, origin):
        return self.digests.get(origin)

    def replace_object_claims(self, origin, claims, digest):
        self.by_origin[origin] = list(claims)
        self.digests[origin] = digest

    def commit(self):
        pass

    def close(self):
        self.closed += 1


class Open:
    def resolve(self, item, redactions):
        return Access(("group:all",), ("project:PAY",), True, 1, True)


def world_and_deps(llm, resolver=None):
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")}, resolver=resolver)
    store = MemoryClaimStore()
    deps = replace(world.deps(), llm=llm, claim_store_factory=lambda t: store)
    return ev, world, store, deps


def actions(world):
    return [r["action"] for r in world.audit.rows]


def test_the_worker_extracts_and_stores_claims_for_a_story_and_audits_it():
    llm = Llm(reply(claim(quote="Add retries.")))
    ev, world, store, deps = world_and_deps(llm)
    process_raw_event(ev, "t", deps)
    assert [c.statement for c in store.by_origin["jira/issue/PAY-1"]] == [
        "The worker retries three times"
    ]
    assert "claims_extracted" in actions(world) and store.closed == 2


def test_a_model_outside_our_network_sees_only_chunks_cleared_for_it():
    llm = Llm(reply(claim(quote="Add retries.")), external=True)
    ev, world, store, deps = world_and_deps(llm)  # no resolver: every chunk is closed
    store.by_origin["jira/issue/PAY-1"] = ["from an earlier version"]
    process_raw_event(ev, "t", deps)
    assert (
        llm.prompts == []
        and store.by_origin["jira/issue/PAY-1"]
        == []  # earlier claims may quote text that may not leave now
        and "claims_skipped" in actions(world)
    )
    llm = Llm(reply(claim(quote="Add retries.")), external=True)
    ev, world, store, deps = world_and_deps(llm, resolver=Open())
    process_raw_event(ev, "t", deps)
    assert len(llm.prompts) == 1 and store.by_origin["jira/issue/PAY-1"]


def test_a_failing_or_useless_model_never_fails_the_message_and_clears_earlier_claims():
    for llm in (Llm(RuntimeError("down")), Llm("nonsense")):
        ev, world, store, deps = world_and_deps(llm)
        store.by_origin["jira/issue/PAY-1"] = ["earlier"]
        result = process_raw_event(ev, "t", deps)
        assert result.status == "processed" and "claims_failed" in actions(world)
        assert store.by_origin["jira/issue/PAY-1"] == []  # they may quote removed text
    assert TENANT_A in world.stores


def test_without_a_model_or_a_store_nothing_is_asked():
    ev, world, store, deps = world_and_deps(None)
    process_raw_event(ev, "t", deps)
    assert not store.by_origin
    llm = Llm(reply())
    process_raw_event(ev, "t", replace(deps, llm=llm, claim_store_factory=None))
    assert llm.prompts == []


def test_the_same_text_is_not_sent_to_the_model_twice_but_new_text_is():
    llm = Llm(reply(claim(quote="Add retries.")))
    ev, world, store, deps = world_and_deps(llm)
    process_raw_event(ev, "t", deps)
    process_raw_event(ev, "t", deps)  # a retry or a duplicate message
    assert len(llm.prompts) == 1 and "claims_skipped" in actions(world)
    world.reader.objects[ev.object_key] = RawObject(
        jira_raw(comments=("changed comment",)), "v2"
    )
    process_raw_event(ev, "t", deps)
    assert len(llm.prompts) == 2


def test_erasing_the_live_version_removes_its_claims_and_erasing_an_older_one_does_not():
    llm = Llm(reply(claim(quote="Add retries.")))
    ev, world, store, deps = world_and_deps(llm)
    process_raw_event(ev, "t", deps)
    older = event(content_hash="h0")
    world.reader.objects[older.object_key] = None  # an older raw version is erased
    process_raw_event(older, "t", deps)
    assert store.by_origin["jira/issue/PAY-1"]  # the live claims stay
    world.reader.objects[ev.object_key] = None  # now the live version is erased
    process_raw_event(ev, "t", deps)
    assert store.by_origin["jira/issue/PAY-1"] == []
    assert store.digests["jira/issue/PAY-1"] == ""  # a later version is extracted again
