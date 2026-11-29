"""Source, repo and story filters through the engine (Retrieval row, Q-001), against an in-memory store.

The store applies the access predicate and the filter the way the reference SQL in docs/poc-handoff-interfaces.md does,
so these tests pin the contract; they do not test the storage owner's SQL.
"""

import re

from context_engine.service import EngineDeps, answer_question, search_lanes

from tests.test_pipeline import PROFILE, Audit, MemoryTextStore, local_embedder
from usep.search_filter import SearchFilter, build_filter

TEAM = ["team-a"]
CHUNKS = [
    {
        "chunk_id": "c-jira",
        "parent_entity_id": "PAY-123",
        "context": "PAY-123: rounding",
        "source_type": "jira",
        "text": "Rounding rule: totals round half up on every invoice",
        "source_object_key": "raw/j",
        "repo": "",
        "story_keys": ["PAY-123"],
        "entity_ids": ["PAY-123"],
        "visible_principals": TEAM,
    },
    {
        "chunk_id": "c-mr",
        "parent_entity_id": "group/repo!3",
        "context": "Add rounding",
        "source_type": "gitlab",
        "text": "Implemented the invoice rounding rule (see PAY-123)",
        "source_object_key": "raw/g",
        "repo": "group/repo",
        "story_keys": [],
        "entity_ids": ["PAY-123", "svc-pay"],
        "visible_principals": TEAM,
    },  # linked to the story by the resolver
    {
        "chunk_id": "c-wiki",
        "parent_entity_id": "9",
        "context": "Runbook",
        "source_type": "confluence",
        "text": "Runbook for deploying the invoice service",
        "source_object_key": "raw/c",
        "repo": "",
        "story_keys": [],
        "visible_principals": TEAM,
    },
    {
        "chunk_id": "c-other",
        "parent_entity_id": "other/repo!1",
        "context": "Other",
        "source_type": "gitlab",
        "text": "Implemented invoice export in another repository",
        "source_object_key": "raw/o",
        "repo": "other/repo",
        "story_keys": [],
        "visible_principals": TEAM,
    },
]


def ref_of(chunk_id):
    return f"evidence/tenant-1/{chunk_id}"


def text_store(drop=()):
    """The chunk text store holding every chunk's text; `drop` leaves some out (an unreadable object)."""
    return MemoryTextStore(
        "tenant-1",
        {ref_of(c["chunk_id"]): c["text"] for c in CHUNKS if c["chunk_id"] not in drop},
    )


class MemoryStore:
    def __init__(self):
        self.calls, self.logged, self.prompts = [], [], []
        self.blocked, self.omit_egress = (
            set(),
            False,
        )  # chunk IDs not for external models; rows that leave the flag out
        self.opened = self.closed = (
            0  # stores handed out and closed, counted through the factory
        )

    def _visible(self, principals, flt):
        out = []
        for c in CHUNKS:
            if not set(c["visible_principals"]) & set(principals):
                continue
            if flt is not None:
                if flt.sources and c["source_type"] not in flt.sources:
                    continue
                if flt.repos and c["repo"] not in flt.repos:
                    continue
                if flt.stories and not set(c["story_keys"]) & set(flt.stories):
                    continue
            out.append(c)
        return out

    def semantic_ids(self, profile, qvec, principals, limit, flt=None):
        self.calls.append(("semantic", flt))
        return [c["chunk_id"] for c in self._visible(principals, flt)][:limit]

    def keyword_ids(self, query, principals, limit, flt=None):
        self.calls.append(("keyword", flt))
        words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", query)]
        return [
            c["chunk_id"]
            for c in self._visible(principals, flt)
            if any(w in c["text"].lower() for w in words)
        ][:limit]

    def code_ids(self, principals, terms, paths, refs, limit, flt=None):
        self.calls.append(("code", flt))
        return []

    def entity_lane_ids(self, principals, direct, related, limit, flt=None):
        self.calls.append(("entity", flt))
        hits = [
            c
            for c in self._visible(principals, flt)
            if set(c.get("entity_ids", [])) & set(related)
        ]
        hits.sort(
            key=lambda c: not set(c["entity_ids"]) & set(direct)
        )  # stable: direct matches first
        return [c["chunk_id"] for c in hits][:limit]

    def chunks_by_id(self, ids, principals):
        # metadata only: the text is in the text store, reached through evidence_ref
        return [
            {
                **{k: v for k, v in c.items() if k != "text"},
                "evidence_ref": ref_of(c["chunk_id"]),
                **(
                    {}
                    if self.omit_egress
                    else {"external_model_allowed": c["chunk_id"] not in self.blocked}
                ),
            }
            for c in self._visible(principals, None)
            if c["chunk_id"] in ids
        ]

    def store_prompt(self, trace_id, prompt_hash, prompt_text, readers):
        self.prompts.append((prompt_text, readers))

    def factory(self, tenant):
        self.opened += 1
        return self

    def log_query(
        self,
        trace_id,
        requester,
        question,
        intent,
        retrieved,
        answer,
        unsupported,
        model,
        profile_id,
        prompt_version,
    ):
        self.logged.append(intent)

    def commit(self):
        pass

    def close(self):
        self.closed += 1


class CitingLLM:
    """Answers with the first words of the first source it was given, citing it."""

    model = "fake"

    def __init__(self, store=None):
        self.store, self.open_during_call = store, []

    def complete(self, prompt, purpose):
        if self.store is not None:
            self.open_during_call.append(
                self.store.opened - self.store.closed
            )  # stores still open while the model runs
        first = re.search(r"\[id=([^ |\]]+)[^\]]*\]\n([^\n]+)", prompt)
        words = " ".join(first.group(2).split()[:4])
        return (
            f'{{"claims": [{{"text": "{words}", "chunk_ids": ["{first.group(1)}"]}}]}}'
        )


def ask(
    question,
    flt=None,
    principals=TEAM,
    texts=None,
    with_text_store=True,
    llm=None,
    embedder=local_embedder,
    blocked=(),
    external_llm=True,
    omit_egress=False,
):
    store, audit = MemoryStore(), Audit()
    store.blocked, store.omit_egress = set(blocked), omit_egress
    texts = texts or text_store()
    store.llm = llm or CitingLLM(store)
    store.llm.external = external_llm
    deps = EngineDeps(
        repo_factory=store.factory,
        audit_factory=audit.factory,
        active_profile=PROFILE,
        embedder_for=embedder,
        llm=store.llm,
        top_k=4,
        text_store_factory=(lambda tenant: texts) if with_text_store else None,
    )
    answer = answer_question(question, "alice", principals, "tenant-1", deps, flt)
    return answer, store, audit


def source_ids(answer):
    return {s["chunk_id"] for s in answer.sources}


def test_a_story_key_in_the_question_is_not_a_filter_so_the_merge_request_chunk_is_still_found():
    answer, store, audit = ask("which merge request implemented PAY-123?")
    assert "c-mr" in source_ids(
        answer
    )  # the chunk that only mentions the key in its text is not lost
    assert all(flt.is_empty() for _, flt in store.calls)
    retrieved = next(r for r in audit.rows if r["action"] == "retrieved")
    assert retrieved["filters"] == {"sources": 0, "repos": 0, "stories": 0}


def test_the_same_filter_reaches_all_three_lanes():
    flt = build_filter(stories=["PAY-123"])
    _, store, _ = ask("which merge request implemented PAY-123?", flt)
    assert sorted(lane for lane, _ in store.calls) == ["code", "keyword", "semantic"]
    assert all(
        f == flt for _, f in store.calls
    )  # a lane left unfiltered would leak through the fusion


def test_a_story_filter_restricts_to_that_issues_own_chunks():
    answer, _, _ = ask(
        "which merge request implemented PAY-123?", build_filter(stories=["PAY-123"])
    )
    assert source_ids(answer) == {
        "c-jira"
    }  # the merge request is not linked to the story yet (link resolver)


def test_source_and_repo_filters_narrow_and_a_repo_excludes_jira_and_confluence():
    only_git, _, _ = ask(
        "invoice", build_filter(sources=["git"])
    )  # git is an alias for gitlab
    assert source_ids(only_git) == {"c-mr", "c-other"}
    one_repo, _, _ = ask(
        "invoice", build_filter(repos=["https://gitlab.example/group/repo.git"])
    )
    assert source_ids(one_repo) == {"c-mr"}
    unfiltered, _, _ = ask("invoice")
    assert source_ids(unfiltered) == {
        "c-jira",
        "c-mr",
        "c-wiki",
        "c-other",
    }  # empty filter: no restriction, not no match


def test_filters_that_match_nothing_refuse_and_the_filter_is_logged_with_the_query():
    answer, store, audit = ask(
        "invoice", build_filter(sources=["jira"], repos=["group/repo"])
    )
    assert answer.refused and not answer.sources
    assert store.logged[-1]["filters"] == {
        "sources": ["jira"],
        "repos": ["group/repo"],
        "stories": [],
    }
    retrieved = next(r for r in audit.rows if r["action"] == "retrieved")
    assert retrieved["filters"] == {
        "sources": 1,
        "repos": 1,
        "stories": 0,
    }  # the audit event carries counts only


def test_a_filter_never_widens_access():
    answer, _, _ = ask(
        "invoice",
        build_filter(sources=["jira", "gitlab", "confluence"]),
        principals=["team-b"],
    )
    assert answer.refused  # the access predicate still applies; the filter only narrows


def test_text_is_read_from_the_text_store_only_for_visible_chunks_that_made_the_cut():
    texts = text_store()
    answer, _, _ = ask("invoice", build_filter(sources=["jira"]), texts=texts)
    assert source_ids(answer) == {"c-jira"} and answer.sources[0]["text"].startswith(
        "Rounding rule"
    )
    assert texts.reads == [
        [ref_of("c-jira")]
    ]  # the filtered-out chunks' references were never fetched
    hidden = text_store()
    refused, _, _ = ask("invoice", principals=["team-b"], texts=hidden)
    assert refused.refused and hidden.reads == [
        []
    ]  # no visible chunk: no reference, so nothing is read


def test_a_chunk_whose_text_cannot_be_read_is_dropped_and_counted_never_cited_blind():
    answer, _, audit = ask("invoice", texts=text_store(drop={"c-mr"}))
    assert "c-mr" not in source_ids(answer) and source_ids(answer)
    retrieved = next(r for r in audit.rows if r["action"] == "retrieved")
    assert retrieved["text_unreadable"] == 1 and "c-mr" not in retrieved["chunk_ids"]
    everything_gone, _, _ = ask("invoice", texts=MemoryTextStore("tenant-1"))
    assert everything_gone.refused


def test_without_a_text_store_the_engine_refuses_instead_of_answering_without_text():
    answer, store, audit = ask("invoice", with_text_store=False)
    assert answer.refused and store.calls == []  # no search ran
    assert next(r for r in audit.rows if r["action"] == "refused")["reason"].endswith(
        "chunk text store"
    )


def test_search_lanes_treats_a_missing_filter_as_empty():
    store = MemoryStore()
    deps = EngineDeps(
        repo_factory=lambda tenant: store,
        audit_factory=None,
        embedder_for=local_embedder,
        top_k=2,
    )
    from context_engine.domain.retrieval import normalize_query

    _, scope = normalize_query("invoice")
    search_lanes(deps, "tenant-1", PROFILE, TEAM, "invoice", scope)
    assert all(f == SearchFilter() for _, f in store.calls)


def test_every_store_is_closed_and_none_is_open_while_the_model_runs():
    answer, store, _ = ask("invoice")
    assert not answer.refused and store.opened >= 3 and store.opened == store.closed
    assert store.llm.open_during_call and set(store.llm.open_during_call) == {
        0
    }  # the model call never holds a connection
    refused, store, _ = ask(
        "invoice", principals=["team-b"]
    )  # nothing visible: a refusal path
    assert refused.refused and store.opened == store.closed
    refused, store, _ = ask("invoice", with_text_store=False)
    assert refused.refused and store.opened == store.closed


class Failing:
    model = "fake"

    def complete(self, prompt, purpose):
        raise ConnectionError("model service down")


def test_a_failing_model_embedding_or_text_service_is_a_recorded_refusal_with_every_store_closed():
    answer, store, audit = ask("invoice", llm=Failing())
    assert answer.refused and answer.failed and store.opened == store.closed
    event = [r for r in audit.rows if r["action"] == "refused"][-1]
    assert (
        event["reason"] == "service error" and event["error"] == "ConnectionError"
    )  # the type only, never the message
    assert (
        store.prompts
    )  # the prompt was stored before the model call, so the failure leaves it on record

    def broken_embedder(profile):
        raise TimeoutError("embedding service down")

    answer, store, audit = ask("invoice", embedder=broken_embedder)
    assert answer.failed and store.opened == store.closed
    assert (
        next(r for r in audit.rows if r["action"] == "refused")["error"]
        == "TimeoutError"
    )

    class BrokenTexts(MemoryTextStore):
        def read(self, refs):
            raise OSError("object store down")

    answer, store, _ = ask("invoice", texts=BrokenTexts("tenant-1"))
    assert answer.failed and store.opened == store.closed
    ok, _, _ = ask("invoice")
    assert not ok.failed  # a normal refusal or answer is not marked failed


def test_the_stored_prompt_is_readable_only_by_principals_who_may_see_every_chunk_in_it():
    from context_engine.service import _readers

    by_id = {
        "a": {"visible_principals": ["x", "y"]},
        "b": {"visible_principals": ["y", "z"]},
    }
    assert _readers(by_id, ["a", "b"]) == ["y"] and _readers(by_id, ["a"]) == ["x", "y"]
    assert (
        _readers(
            {"a": {"visible_principals": ["x"]}, "b": {"visible_principals": ["z"]}},
            ["a", "b"],
        )
        == []
    )
    assert _readers(by_id, []) == []
    _, store, _ = ask("invoice")
    prompt, readers = store.prompts[0]
    assert readers == ["team-a"] and "Sources:" in prompt


def test_a_chunk_not_allowed_for_external_models_never_reaches_the_prompt_or_the_text_store():
    texts = text_store()
    answer, store, audit = ask("invoice", texts=texts, blocked={"c-mr"})
    assert (
        not answer.refused and source_ids(answer) and "c-mr" not in source_ids(answer)
    )
    assert answer.withheld == 1
    fetched = [ref for reads in texts.reads for ref in reads]
    assert ref_of("c-mr") not in fetched  # its text was never even fetched
    assert all(
        "Implemented the invoice rounding rule" not in p for p, _ in store.prompts
    )
    retrieved = next(r for r in audit.rows if r["action"] == "retrieved")
    assert retrieved["egress_withheld"] == 1 and "c-mr" not in retrieved["chunk_ids"]


def test_when_every_match_is_blocked_the_engine_refuses_and_builds_no_prompt():
    everything = {"c-jira", "c-mr", "c-wiki", "c-other"}
    answer, store, audit = ask("invoice", blocked=everything)
    assert (
        answer.refused
        and answer.withheld == 4
        and not answer.sources
        and store.prompts == []
    )
    assert (
        "external model"
        in next(r for r in audit.rows if r["action"] == "refused")["reason"]
    )


def test_an_in_network_model_may_use_chunks_that_are_blocked_for_external_models():
    answer, _, _ = ask("invoice", blocked={"c-mr"}, external_llm=False)
    assert "c-mr" in source_ids(answer) and answer.withheld == 0


def test_a_row_that_does_not_say_whether_it_may_leave_is_treated_as_blocked():
    answer, _, _ = ask(
        "invoice", omit_egress=True
    )  # an external model, and no flag on any row
    assert answer.refused and answer.withheld == 4
    in_network, _, _ = ask("invoice", omit_egress=True, external_llm=False)
    assert not in_network.refused  # an in-network model is not restricted


def test_a_chunk_deleted_between_search_and_fetch_is_left_out_instead_of_failing_the_answer(
    monkeypatch,
):
    original = MemoryStore.semantic_ids

    def with_gone_chunk(self, *args, **kwargs):
        return [
            "c-gone",
            *original(self, *args, **kwargs),
        ]  # re-chunked away: no row any more

    monkeypatch.setattr(MemoryStore, "semantic_ids", with_gone_chunk)
    answer, _, _ = ask("which merge request implemented PAY-123?")
    assert not answer.failed and not answer.refused
    assert "c-gone" not in source_ids(answer)
