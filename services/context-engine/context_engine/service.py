"""Context engine (C-08): hybrid retrieval, prompt assembly, answer generation, citation validation.

Every step writes an audit event under one trace id.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from context_engine.domain import answer as ans
from context_engine.domain.retrieval import QueryScope, fuse_and_dedupe, normalize_query
from context_engine.domain.validator import RetrievedChunk, keep_supported, validate
from context_engine.ports import SearchStore
from usep.code_terms import query_terms
from usep.embeddings import EmbeddingProfile, embedder_from
from usep.ids import new_id, utc_iso
from usep.pii import redact
from usep.ports.alerts import DataProtectionAlerts
from usep.ports.audit import AuditWriter
from usep.ports.entities import EntityDirectory
from usep.ports.evidence import ChunkTextStore
from usep.ports.models import LLM, Embedder
from usep.search_filter import SearchFilter

log = logging.getLogger(__name__)


@dataclass
class EngineDeps:
    """What the context engine needs. The stores and the audit writer belong to other owners and are injected."""

    repo_factory: Callable[[str], SearchStore]  # tenant_id -> search store, one per thread
    audit_factory: Callable[[str, str], AuditWriter]  # (component, tenant_id) -> audit writer
    active_profile: EmbeddingProfile | None = None
    embedder_for: Callable[[EmbeddingProfile], Embedder] | None = None
    # tenant_id -> chunk text store (S3); none = refuse
    text_store_factory: Callable[[str], ChunkTextStore] | None = None
    # tenant_id -> directory; none = no entity lane
    entity_directory_factory: Callable[[str], EntityDirectory] | None = None
    # tenant_id -> data-protection alerts, called when a question held something the filter redacted; none = the audit
    # count only
    alert_factory: Callable[[str], DataProtectionAlerts] | None = None
    llm: LLM | None = None
    # see answer.Judge; None leaves numeric claims needs_judge
    judge: Callable[[str, str], bool] | None = None
    token_budget: int = 6000
    top_k: int = 8


@dataclass
class Answer:
    trace_id: str
    answer: list[dict[str, Any]]
    refused: bool
    partially_supported: bool
    unsupported: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    # a search, embedding or model service failed (an outage), as opposed to no supported answer
    failed: bool = False
    withheld: int = 0  # matching chunks kept out of the prompt because they may not go to an external model


ENTITY_HOPS = 1  # relationship edges followed from a mentioned entity; shortcut: one hop, widen when the golden set shows misses
MAX_ENTITIES = 50  # bounds the array sent to the store


def search_lanes(
    deps: EngineDeps,
    tenant_id: str,
    profile: EmbeddingProfile,
    principals: list[str],
    text: str,
    scope: QueryScope,
    flt: SearchFilter | None = None,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Runs the semantic, keyword, code and entity lanes at the same time. Returns their chunk IDs, in that order.

    The entity lane runs only when an entity directory is configured: it resolves the question to ontology entities,
    adds their related entities, and finds chunks tagged with them. It adds to the other lanes and never restricts them.

    Each lane uses its own connection (one connection runs one query at a time). The query is embedded
    inside the semantic lane, so the network call to the embedding service overlaps the other two lanes.
    The same filter goes to all three lanes: a lane left unfiltered would leak through the fusion.
    """
    limit = deps.top_k * 4
    flt = flt or SearchFilter()

    def on_repo(fn: Callable[[SearchStore], list[str]]) -> list[str]:
        repo = deps.repo_factory(tenant_id)
        try:
            return fn(repo)
        finally:
            repo.close()

    def semantic() -> list[str]:
        qvec = embedder_from(deps.embedder_for, profile).embed([text])[0]
        return on_repo(lambda r: r.semantic_ids(profile, qvec, principals, limit, flt))

    def keyword() -> list[str]:
        return on_repo(lambda r: r.keyword_ids(text, principals, limit, flt))

    def code() -> list[str]:
        return on_repo(
            lambda r: r.code_ids(principals, query_terms(text), scope.paths, scope.shas, limit, flt)
        )

    def entity() -> list[str]:
        if deps.entity_directory_factory is None:
            return []
        directory = deps.entity_directory_factory(tenant_id)
        direct = list(dict.fromkeys(directory.resolve(text)))[:MAX_ENTITIES]
        if not direct:
            return []
        related = list(dict.fromkeys(direct + directory.neighbours(direct, ENTITY_HOPS)))[:MAX_ENTITIES]
        return on_repo(lambda r: r.entity_lane_ids(principals, direct, related, limit, flt))

    lanes = (semantic, keyword, code) + ((entity,) if deps.entity_directory_factory else ())
    with ThreadPoolExecutor(max_workers=len(lanes)) as pool:
        futures = [pool.submit(lane) for lane in lanes]
        results = [f.result() for f in futures]
    return results[0], results[1], results[2], results[3] if len(results) > 3 else []


@contextmanager
def _store(deps: EngineDeps, tenant_id: str) -> Iterator[SearchStore]:
    """A search store for one short piece of work, closed afterwards. It is never held across a model call."""
    repo = deps.repo_factory(tenant_id)
    try:
        yield repo
    finally:
        repo.close()


def answer_question(
    question: str,
    requester: str,
    principals: list[str],
    tenant_id: str,
    deps: EngineDeps,
    flt: SearchFilter | None = None,
) -> Answer:
    """`flt` is what the caller asked to restrict the search to (validated with build_filter). Nothing is
    inferred from the question: a story key mentioned in it does not become a filter.

    A failing search, embedding or model service gives a refusal with `failed` set and a closing audit event, never a
    half answer. A failing audit writer still raises: nothing may happen without its record.
    """
    flt = flt or SearchFilter()
    trace_id = str(new_id())
    audit = deps.audit_factory("context_engine", tenant_id)
    audit.record(trace_id, requester, "question_asked", "query", trace_id)
    try:
        return _answer(question, requester, principals, tenant_id, deps, flt, trace_id, audit)
    except Exception as exc:
        log.exception("question %s failed", trace_id)
        audit.record(
            trace_id,
            requester,
            "refused",
            "query",
            trace_id,
            reason="service error",
            error=type(exc).__name__,
        )
        return Answer(
            trace_id=trace_id,
            answer=[],
            refused=True,
            partially_supported=False,
            unsupported=[],
            sources=[],
            failed=True,
        )


def _readers(by_id: dict[str, dict[str, Any]], included: list[str]) -> list[str]:
    """The principals who may see every chunk in a prompt: only they may read the stored prompt back."""
    sets = [set(by_id[cid]["visible_principals"]) for cid in included]
    return sorted(set.intersection(*sets)) if sets else []


def _answer(
    question: str,
    requester: str,
    principals: list[str],
    tenant_id: str,
    deps: EngineDeps,
    flt: SearchFilter,
    trace_id: str,
    audit: AuditWriter,
) -> Answer:
    safe_question = redact(question)
    _merge = safe_question.counts
    audit.record(trace_id, requester, "pii_filtered", "query", trace_id, counts=_merge)
    if _merge and deps.alert_factory is not None:
        deps.alert_factory(tenant_id).alert(trace_id, "question", _merge)
    text, scope = normalize_query(safe_question.text)

    profile = deps.active_profile
    if profile is None or deps.llm is None or deps.text_store_factory is None:
        return _refuse(
            deps,
            tenant_id,
            trace_id,
            audit,
            requester,
            text,
            "no active embedding profile, LLM or chunk text store",
        )

    principal_set = set(principals)
    semantic_ids, keyword_ids, code_ids, entity_ids = search_lanes(
        deps, tenant_id, profile, principals, text, scope, flt
    )
    audit.record(
        trace_id,
        requester,
        "model_called",
        "embedding_query",
        profile.profile_id,
        model=profile.model,
    )
    with _store(deps, tenant_id) as repo:
        rows = repo.chunks_by_id(
            list(set(semantic_ids) | set(keyword_ids) | set(code_ids) | set(entity_ids)),
            principals,
        )
    # A chunk the source says may not leave for an external model never reaches the prompt. It is taken out before
    # fusion, so the top results are filled with chunks that can be used. A row that does not say counts as blocked.
    external = getattr(deps.llm, "external", True)
    blocked = (
        {r["chunk_id"] for r in rows if not r.get("external_model_allowed", False)} if external else set()
    )
    parent_of = {r["chunk_id"]: r["parent_entity_id"] for r in rows}

    def usable(ids: list[str]) -> list[str]:
        # A lane may name a chunk that has no row by now (re-chunked or deleted between the two reads): leave it out.
        return [c for c in ids if c in parent_of and c not in blocked]

    ranked = fuse_and_dedupe(
        usable(semantic_ids),
        usable(keyword_ids),
        parent_of,
        deps.top_k,
        code=usable(code_ids),
        entity=usable(entity_ids),
    )
    # The rows passed the tenant and access predicate. Only now is text read, and only for the chunks that made the
    # cut, so a reference the caller may not see is never fetched. A chunk whose text cannot be read is dropped.
    by_id = {r["chunk_id"]: r for r in rows}
    texts = deps.text_store_factory(tenant_id).read([by_id[cid]["evidence_ref"] for cid, _ in ranked])
    unreadable = [cid for cid, _ in ranked if by_id[cid]["evidence_ref"] not in texts]
    ranked = [(cid, s) for cid, s in ranked if by_id[cid]["evidence_ref"] in texts]
    by_id = {cid: {**by_id[cid], "text": texts[by_id[cid]["evidence_ref"]]} for cid, _ in ranked}
    audit.record(
        trace_id,
        requester,
        "retrieved",
        "query",
        trace_id,
        chunk_ids=[cid for cid, _ in ranked],
        text_unreadable=len(unreadable),
        egress_withheld=len(blocked),
        entity_matches=len(entity_ids),
        filters={
            "sources": len(flt.sources),
            "repos": len(flt.repos),
            "stories": len(flt.stories),
        },
    )
    if not ranked:
        refusal = _refuse(
            deps,
            tenant_id,
            trace_id,
            audit,
            requester,
            text,
            "matching content may not be sent to an external model"
            if blocked
            else "no visible content matched",
            intent=_scope_dict(scope, flt),
        )
        return replace(refusal, withheld=len(blocked))

    sources = [
        ans.PromptSource(
            chunk_id=cid,
            title=by_id[cid]["context"],
            source_type=by_id[cid]["source_type"],
            text=by_id[cid]["text"],
        )
        for cid, _ in ranked
    ]
    prompt, included = ans.build_prompt(text, sources, deps.token_budget)
    if not included:  # no source fits the budget: refuse without calling the model
        return _refuse(
            deps,
            tenant_id,
            trace_id,
            audit,
            requester,
            text,
            "the matching sources are too large for the prompt",
        )
    audit.record(
        trace_id,
        requester,
        "prompt_built",
        "query",
        trace_id,
        prompt_version=ans.PROMPT_VERSION,
        included=included,
        prompt_hash=ans.prompt_hash(prompt),
    )
    with _store(
        deps, tenant_id
    ) as repo:  # saved before the model call, so a failed call still leaves its prompt on record
        repo.store_prompt(trace_id, ans.prompt_hash(prompt), prompt, _readers(by_id, included))
        repo.commit()

    claims, raw = ans.generate_claims(deps.llm, prompt)
    audit.record(
        trace_id,
        requester,
        "model_called",
        "query",
        trace_id,
        model=deps.llm.model,
        prompt_hash=ans.prompt_hash(prompt),
    )
    if claims is None:
        return _refuse(
            deps,
            tenant_id,
            trace_id,
            audit,
            requester,
            text,
            "model output was malformed twice",
        )

    retrieved = {
        cid: RetrievedChunk(
            chunk_id=cid,
            text=by_id[cid]["text"],
            visible_principals=set(by_id[cid]["visible_principals"]),
        )
        for cid, _ in ranked
    }
    judge_calls: list[int] = []
    judge = deps.judge

    def counted_judge(claim: str, source: str) -> bool:
        judge_calls.append(1)
        return judge(claim, source) if judge is not None else False

    verdicts = validate(claims, retrieved, principal_set, judge=counted_judge if deps.judge else None)
    if judge_calls:
        audit.record(
            trace_id,
            requester,
            "model_called",
            "query",
            trace_id,
            purpose="judge",
            calls=len(judge_calls),
        )
    kept, dropped = keep_supported(verdicts)
    unsupported = [
        {"text": v.claim.text, "status": v.status, "reason": v.reason}
        for v in verdicts
        if v.status != "supported"
    ]
    audit.record(
        trace_id,
        requester,
        "validated",
        "query",
        trace_id,
        kept=len(kept),
        dropped=len(unsupported),
    )
    with _store(deps, tenant_id) as repo:
        repo.log_query(
            trace_id,
            requester,
            text,
            _scope_dict(scope, flt),
            [cid for cid, _ in ranked],
            [{"text": c.text, "chunk_ids": c.chunk_ids} for c in kept],
            unsupported,
            deps.llm.model,
            profile.profile_id,
            ans.PROMPT_VERSION,
        )
        repo.commit()
    if not kept:
        return _refuse(
            deps,
            tenant_id,
            trace_id,
            audit,
            requester,
            text,
            "no claim could be supported",
            unsupported=unsupported,
            log_query=False,
        )
    return Answer(
        trace_id=trace_id,
        withheld=len(blocked),
        answer=[{"text": c.text, "chunk_ids": c.chunk_ids} for c in kept],
        refused=False,
        partially_supported=dropped,
        unsupported=unsupported,
        sources=[
            {
                "chunk_id": cid,
                "score": s,
                "source_type": by_id[cid]["source_type"],
                "title": by_id[cid]["context"],
                "object_key": by_id[cid]["source_object_key"],
                "text": by_id[cid]["text"],
            }
            for cid, s in ranked
        ],
    )


def _scope_dict(scope: QueryScope, flt: SearchFilter) -> dict[str, Any]:
    """What was read from the question (informational) and what the caller restricted the search to."""
    return {
        "story_keys": scope.story_keys,
        "shas": scope.shas,
        "paths": scope.paths,
        "filters": flt.as_dict(),
    }


def _refuse(
    deps: EngineDeps,
    tenant_id: str,
    trace_id: str,
    audit: AuditWriter,
    requester: str,
    text: str,
    reason: str,
    unsupported: list[dict[str, Any]] | None = None,
    log_query: bool = True,
    intent: dict[str, Any] | None = None,
) -> Answer:
    audit.record(trace_id, requester, "refused", "query", trace_id, reason=reason)
    if log_query:
        with _store(deps, tenant_id) as repo:
            repo.log_query(
                trace_id,
                requester,
                text,
                intent or {},
                [],
                [],
                unsupported or [],
                None,
                None,
                None,
            )
            repo.commit()
    return Answer(
        trace_id=trace_id,
        answer=[],
        refused=True,
        partially_supported=False,
        unsupported=unsupported or [],
        sources=[],
    )


def now_iso() -> str:
    return utc_iso()
