"""Pipeline processing stages (C-02): filter, chunk, embed.

Fetching (connectors), scheduling, cursors, raw landing and storage belong to other owners. This module takes an
already fetched item and returns chunks, and embeds chunks that have no vector yet.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from pipeline.domain import chunking
from pipeline.domain.attachments import AttachmentTools, attachment_items
from pipeline.domain.claims import (
    DEFAULT_ADR_TITLE,
    PROMPT_VERSION,
    Claim,
    document_digest,
    extract_claims,
    wants_claims,
)
from pipeline.domain.conformance import check_all
from pipeline.domain.item import Access, SourceItem
from pipeline.domain.links import has_link_rules, resolve_links
from pipeline.domain.normalizer import normalize
from pipeline.domain.raw_event import OWNERS_ONLY, RawObjectEvent
from pipeline.domain.review_events import review_events
from pipeline.ports import (
    AccessResolver,
    ChunkStore,
    ClaimStore,
    CodeObservations,
    ConformanceStore,
    EmbeddingStore,
    LinkStore,
    RawObjectReader,
    ReviewEventStore,
)
from usep.chunk import Chunk
from usep.code_terms import NoSymbols
from usep.embeddings import EmbeddingProfile, embedder_from
from usep.pii import redact, redact_payload
from usep.ports.audit import AuditWriter
from usep.ports.entities import EntityDirectory
from usep.ports.evidence import ChunkTextStore
from usep.ports.models import (
    LLM,
    Embedder,
    EmbeddingInputError,
    HtmlSections,
    SymbolExtractor,
)


@dataclass
class PipelineDeps:
    """What the stages need. The store and the audit writer belong to other owners and are injected."""

    repo_factory: Callable[
        [str], EmbeddingStore
    ]  # tenant_id -> embedding store, one per thread
    audit_factory: Callable[
        [str, str], AuditWriter
    ]  # (component, tenant_id) -> audit writer
    active_profile: EmbeddingProfile | None = None
    embedder_for: Callable[[EmbeddingProfile], Embedder] | None = None
    symbols: SymbolExtractor = field(
        default_factory=NoSymbols
    )  # code-lane definitions; none by default
    html: HtmlSections | None = None  # needed for Confluence pages
    text_store_factory: Callable[[str], ChunkTextStore] | None = (
        None  # tenant_id -> chunk text store (S3); none = fail closed
    )
    entity_directory_factory: Callable[[str], EntityDirectory] | None = (
        None  # tenant_id -> directory; none = chunks untagged
    )
    raw_reader_factory: Callable[[str], RawObjectReader] | None = (
        None  # tenant_id -> raw object reader; needed by process_raw_event
    )
    chunk_store_factory: Callable[[str], ChunkStore] | None = (
        None  # tenant_id -> chunk metadata store; needed by process_raw_event
    )
    access_resolver_factory: Callable[[str], AccessResolver] | None = (
        None  # tenant_id -> who may read what; none = every chunk stays closed (no reader, no external model)
    )
    link_store_factory: Callable[[str], LinkStore] | None = (
        None  # tenant_id -> links found in raw objects; none = links are not resolved
    )
    module_roots: Mapping[str, str] = field(
        default_factory=dict
    )  # path prefix -> module name; none = no file-to-module links
    llm: LLM | None = None  # the model that extracts claims; none = no claims
    claim_store_factory: Callable[[str], ClaimStore] | None = (
        None  # tenant_id -> claims found in raw objects; none = no claims
    )
    code_observations_factory: Callable[[str], CodeObservations] | None = (
        None  # tenant_id -> what the code shows; needed by check_conformance
    )
    conformance_store_factory: Callable[[str], ConformanceStore] | None = (
        None  # tenant_id -> latest verdict per claim; needed by check_conformance
    )
    project_keys: Sequence[
        str
    ] = ()  # Jira project keys that count as story keys; none = any but known look-alikes
    attachment_tools: AttachmentTools | None = (
        None  # PDF, OCR and speech tools; none = attachments are skipped
    )
    adr_title: str = DEFAULT_ADR_TITLE  # a Confluence page whose title matches this is a decision record
    review_event_store_factory: Callable[[str], ReviewEventStore] | None = (
        None  # tenant_id -> append-only review events; none = review events are not captured
    )


@dataclass
class ProcessedItem:
    chunks: list[Chunk]
    redactions: dict[str, int]  # counts by type; never the matched values


def process_item(
    item: SourceItem,
    source: str,
    object_key: str,
    deps: PipelineDeps,
    tenant_id: str | None = None,
) -> ProcessedItem:
    """The sensitive-data filter, then chunking. The caller stores the chunks and audits the storage.

    The filter runs on the free-text fields of the payload first, and again on each chunk's text.

    With a `tenant_id`, chunk IDs come from the tenant and the source object (`tenant/source/type/id`), not from the raw
    object's key. The key changes with every new version of the object, so IDs built on it would change for chunks whose
    text did not: they would be stored and embedded again. With a stable identity an unchanged chunk keeps its ID, its row
    and its vector. The tenant is part of it so two tenants with the same issue key can never share a chunk ID.
    `source_object_key` always stays the raw key, as the evidence a citation points at.
    """
    clean, counts = redact_payload(item.payload)
    identity = (
        f"{tenant_id}/{source}/{item.object_type}/{item.object_id}"
        if tenant_id
        else object_key
    )
    chunks = _chunk(replace(item, payload=clean), source, identity, deps)
    for chunk in chunks:
        chunk.source_object_key = object_key
        # the context (a title, a file name) is stored, embedded and sent as the source title too
        text, context = redact(chunk.text), redact(chunk.context)
        chunk.text, chunk.context = text.text, context.text
        for result in (text, context):
            for kind, n in result.counts.items():
                counts[kind] = counts.get(kind, 0) + n
    return ProcessedItem(chunks=chunks, redactions=counts)


def _apply_access(chunks: list[Chunk], access: Access) -> None:
    """Puts who may read the object, and whether its text may leave for an external model, on its chunks."""
    for chunk in chunks:
        chunk.visible_principals = list(access.principals) if access.acl_known else []
        chunk.scopes = list(access.scopes)
        chunk.sensitivity = access.sensitivity
        chunk.external_model_allowed = access.external_model_allowed


def tag_entities(chunks: list[Chunk], tenant_id: str, deps: PipelineDeps) -> None:
    """Sets each chunk's entity_ids and ontology_version from the entity directory (approved links only).

    Optional by design: with no directory the chunks stay untagged and the entity lane finds nothing; the other lanes
    are unaffected. Re-run it for an item when the ontology version changes. Call it before the metadata row is stored.
    """
    if deps.entity_directory_factory is None:
        return
    directory = deps.entity_directory_factory(tenant_id)
    by_parent: dict[
        tuple[str, str], list[str]
    ] = {}  # one lookup per source object, not per chunk
    for chunk in chunks:
        key = (chunk.source_type, chunk.parent_entity_id)
        if key not in by_parent:
            by_parent[key] = list(dict.fromkeys(directory.entities_for(*key)))
        chunk.entity_ids = list(by_parent[key])
        chunk.ontology_version = directory.version


def write_chunk_text(
    chunks: list[Chunk], tenant_id: str, trace_id: str, deps: PipelineDeps
) -> None:
    """Writes the (already redacted) chunk text to the chunk text store and sets each chunk's evidence_ref.

    Call it after process_item and before the metadata rows are stored, so a row never points at missing text.
    The metadata store must not keep `text`. Fails closed: no store, or a store that leaves a chunk out, raises.
    """
    if deps.text_store_factory is None:
        raise RuntimeError("no chunk text store configured")
    refs = deps.text_store_factory(tenant_id).write(chunks)
    missing = [c.chunk_id for c in chunks if not refs.get(c.chunk_id)]
    if missing:
        raise RuntimeError(
            f"chunk text store returned no reference for {len(missing)} chunk(s)"
        )
    for chunk in chunks:
        chunk.evidence_ref = refs[chunk.chunk_id]
    deps.audit_factory("pipeline", tenant_id).record(
        trace_id,
        "system:pipeline",
        "evidence_written",
        "chunk_batch",
        trace_id,
        chunks=len(chunks),
    )


def _chunk(
    item: SourceItem, source: str, object_key: str, deps: PipelineDeps
) -> list[Chunk]:
    if item.object_type == "attachment":
        return chunking.chunk_attachment(
            item.payload,
            object_key,
            item.object_id,
            item.payload.get("parent") or item.object_id,
            source,
        )
    if source == "jira":
        return chunking.chunk_jira(item.payload, object_key)
    if source == "confluence":
        if deps.html is None:
            raise RuntimeError("no HTML parser configured for Confluence pages")
        return chunking.chunk_confluence(item.payload, object_key, deps.html)
    if source == "gitlab":
        project = item.payload.get("web_url", "").rsplit("/-/", 1)[0] or "project"
        if item.object_type == "file":
            return chunking.chunk_gitlab_file(
                item.payload, object_key, project, deps.symbols
            )
        return chunking.chunk_gitlab(
            item.payload, item.object_type, object_key, project, deps.symbols
        )
    if source == "figma":
        return chunking.chunk_figma(item.payload, object_key, item.object_id)
    return []


@dataclass
class RawResult:
    status: str  # processed | skipped | stale | erased
    chunks: int = 0  # chunks now stored for the object
    removed: int = (
        0  # chunk texts deleted because they were replaced or the object was erased
    )


def _owners_only(access: Access) -> Access:
    """The writer says only owners may see this object until its permission is mapped: no readers, no external model."""
    reasons = tuple(dict.fromkeys((*access.reasons, "owners_only")))
    return replace(
        access,
        principals=(),
        acl_known=False,
        external_model_allowed=False,
        reasons=reasons,
    )


def _present(acl: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in acl.items() if v not in ("", [], None)}


def _capture_review_events(
    event: RawObjectEvent, payload: dict[str, Any], deps: PipelineDeps
) -> None:
    """Append the review events in the raw object. Independent of chunk versions: the store ignores events it has."""
    if deps.review_event_store_factory is None:
        return
    events = review_events(
        event.tenant_id, event.source, event.object_type, event.object_id, payload
    )
    if not events:
        return
    store = deps.review_event_store_factory(event.tenant_id)
    try:
        store.append(events)
        store.commit()
    finally:
        store.close()


def _store_links(
    event: RawObjectEvent, payload: dict[str, Any], deps: PipelineDeps
) -> None:
    """Replace the links found in this source object. Runs only for a version the chunk store accepted."""
    if deps.link_store_factory is None or not has_link_rules(
        event.source, event.object_type
    ):
        return
    links = resolve_links(
        event.source,
        event.object_type,
        event.object_id,
        payload,
        deps.module_roots,
        deps.project_keys,
    )
    store = deps.link_store_factory(event.tenant_id)
    try:
        store.replace_object_links(event.origin, links)
        store.commit()
    finally:
        store.close()


def _store_claims(
    event: RawObjectEvent,
    payload: dict[str, Any],
    version: str,
    chunks: list[Chunk],
    trace_id: str,
    deps: PipelineDeps,
) -> None:
    """Extract and replace the claims of a story or decision record, from its redacted chunk text.

    A model that leaves our network sees only chunks marked as allowed to leave. A failure of the model never fails the
    message (the chunks are already stored): it is audited. On every path that does not derive claims from this
    version's text (nothing may leave, the model failed, the page is no longer a decision record), the earlier claims
    are cleared, since they may quote text this version no longer has or no longer lets leave. Every write is made only
    while `version` is still the origin's live version (see _replace_claims).
    """
    llm = deps.llm
    if llm is None or deps.claim_store_factory is None:
        return
    if not wants_claims(event.source, event.object_type, payload, deps.adr_title):
        if event.source == "confluence" and event.object_type == "page":
            # it may have been a decision record before; most pages never were, so look before locking and writing
            check = deps.claim_store_factory(event.tenant_id)
            try:
                had_claims = bool(check.claims_digest(event.origin))
            finally:
                check.close()
            if had_claims:
                _replace_claims(event, [], "", deps, version)
        return
    audit = deps.audit_factory("pipeline", event.tenant_id)
    allowed = [c for c in chunks if c.external_model_allowed or not llm.external]
    if not allowed:
        _replace_claims(event, [], "", deps, version)
        audit.record(
            trace_id,
            "system:pipeline",
            "claims_skipped",
            "raw_object",
            event.object_key,
            reason="no text allowed for an external model" if chunks else "no text",
        )
        return
    digest = document_digest([c.text for c in allowed])
    check = deps.claim_store_factory(
        event.tenant_id
    )  # opened and closed before the model is called
    try:
        unchanged = check.claims_digest(event.origin) == digest
    finally:
        check.close()
    if unchanged:  # a retry, a duplicate message or an edit that changed no text: no second model call
        audit.record(
            trace_id,
            "system:pipeline",
            "claims_skipped",
            "raw_object",
            event.object_key,
            reason="same text and prompt as the stored claims",
        )
        return
    page = payload["page"] if isinstance(payload.get("page"), dict) else payload
    title = page.get("title") if isinstance(page.get("title"), str) else event.object_id
    try:
        extraction = extract_claims(
            llm, event.origin, str(title), [c.text for c in allowed]
        )
    except Exception as error:  # noqa: BLE001 - any model failure: audit it, keep the stored chunks
        _replace_claims(event, [], "", deps, version, unless_digest=digest)
        audit.record(
            trace_id,
            "system:pipeline",
            "claims_failed",
            "raw_object",
            event.object_key,
            error=type(error).__name__,
        )
        return
    if extraction is None:
        _replace_claims(event, [], "", deps, version, unless_digest=digest)
        audit.record(
            trace_id,
            "system:pipeline",
            "claims_failed",
            "raw_object",
            event.object_key,
            error="invalid reply",
        )
        return
    _replace_claims(event, extraction.claims, digest, deps, version)
    audit.record(
        trace_id,
        "system:pipeline",
        "claims_extracted",
        "raw_object",
        event.object_key,
        claims=len(extraction.claims),
        prompt_version=PROMPT_VERSION,
        dropped=extraction.dropped,
        truncated=extraction.truncated,
    )


def _replace_claims(
    event: RawObjectEvent,
    claims: list[Any],
    digest: str,
    deps: PipelineDeps,
    version: str | None = None,
    unless_digest: str = "",
) -> None:
    """The empty digest never equals a real one, so after a clear a later version is extracted again.

    With `version`, the write is made under the origin's lock and only while that version is the live one, so an
    older version whose model call finished last, or an extraction that outlived the object's erasure, writes nothing.
    With `unless_digest`, claims already stored under that digest (by another delivery of the same version) are kept.
    Without `version` the caller already holds the lock.
    """
    if deps.claim_store_factory is None:
        return
    lock = (
        deps.chunk_store_factory(event.tenant_id)
        if version is not None and deps.chunk_store_factory is not None
        else None
    )
    try:
        if lock is not None:
            lock.lock_origin(event.origin)
            if lock.live_version(event.origin) != version:
                return
        store = deps.claim_store_factory(event.tenant_id)
        try:
            if unless_digest and store.claims_digest(event.origin) == unless_digest:
                return
            store.replace_object_claims(event.origin, claims, digest)
            store.commit()
        finally:
            store.close()
    finally:
        if lock is not None:
            lock.close()


def _clear_derived(event: RawObjectEvent, deps: PipelineDeps) -> None:
    """The live version was erased: the claims (which quote its text) and links made from it go too."""
    _replace_claims(event, [], "", deps)
    if deps.link_store_factory is not None:
        links = deps.link_store_factory(event.tenant_id)
        try:
            links.replace_object_links(event.origin, [])
            links.commit()
        finally:
            links.close()


def _process_items(
    items: list[SourceItem], event: RawObjectEvent, deps: PipelineDeps
) -> tuple[list[Chunk], dict[str, int]]:
    """Redact, chunk and resolve access for each item of one raw object. Returns the chunks and the redaction counts."""
    chunks: list[Chunk] = []
    redactions: dict[str, int] = {}
    tenant = event.tenant_id
    resolver = (
        deps.access_resolver_factory(tenant) if deps.access_resolver_factory else None
    )
    for source_item in items:
        item = replace(
            source_item,
            acl_hints={**source_item.acl_hints, **_present(event.source_acl)},
        )  # the connector's harvested ACL is the better source
        processed = process_item(
            item, event.source, event.object_key, deps, tenant_id=tenant
        )
        access = (
            resolver.resolve(item, processed.redactions) if resolver else item.access
        )
        _apply_access(
            processed.chunks,
            _owners_only(access) if event.acl_ref == OWNERS_ONLY else access,
        )
        chunks += processed.chunks
        for kind, n in processed.redactions.items():
            redactions[kind] = redactions.get(kind, 0) + n
    for chunk in chunks:
        chunk.origin = event.origin
    return chunks, redactions


def _fail_closed(
    event: RawObjectEvent,
    version: str,
    store: ChunkStore,
    trace_id: str,
    deps: PipelineDeps,
) -> None:
    """Close the origin's chunks (no readers, not for external models) and clear its claims and links, for a version
    that can never be processed. The rows, texts and vectors stay, so the next version that can be processed opens
    them again without embedding anything twice. Runs under the caller's lock. An older version changes nothing."""
    if store.close_object_chunks(event.origin, version) == "stale":
        return
    _clear_derived(event, deps)
    store.commit()
    deps.audit_factory("pipeline", event.tenant_id).record(
        trace_id,
        "system:pipeline",
        "raw_object_closed",
        "raw_object",
        event.object_key,
        reason="the object cannot be processed",
    )


def process_raw_event(
    event: RawObjectEvent, trace_id: str, deps: PipelineDeps
) -> RawResult:
    """One message from the queue: read the raw object, normalize, redact, chunk, store.

    Safe to run twice for the same message (SQS delivers at least once): chunk IDs are stable, the text store write is a
    no-op for the same ID, and the store replaces by origin. An older version arriving after a newer one changes nothing.
    Any failure raises, so the message goes back to the queue and, after enough tries, to the dead-letter queue.

    Order: text first, rows second, stale texts last. A crash in between leaves at most an unused text, never a row that
    points at missing text.

    The writes, from texts to links, run under the chunk store's lock on the origin (`ChunkStore.lock_origin`), held
    until the store is closed: evidence refs are shared across versions (same content, same chunk ID), so two versions
    of one origin processed at once could otherwise delete a text that the other has just made live again. The slow
    part (reading, OCR, parsing, chunking) runs before the lock; the object is read again under the lock, so an erasure
    that ran in between is applied instead of being undone. Claims are extracted after the lock is released, so a slow
    model call never holds it; they are written under the lock again, and only while this version is still live.

    A ValueError while normalizing or chunking (a malformed object, a page over a size limit) fails the same way on
    every retry: the object's chunks are closed (no readers, not for external models) before it is raised, so the last
    version does not stay readable under access its source may have tightened since. They are kept, not deleted, so a
    connector bug that sends malformed objects hides them until a good version arrives instead of erasing them.
    """
    if (
        deps.raw_reader_factory is None
        or deps.chunk_store_factory is None
        or deps.text_store_factory is None
    ):
        raise RuntimeError("no raw reader, chunk store or chunk text store configured")
    tenant = event.tenant_id
    audit = deps.audit_factory("pipeline", tenant)
    text_store = deps.text_store_factory(tenant)
    reader = deps.raw_reader_factory(tenant)
    raw = reader.read(event)
    items: list[SourceItem] = []
    chunks: list[Chunk] = []
    redactions: dict[str, int] = {}
    unprocessable: ValueError | None = None
    if raw is not None:
        # the slow part (OCR, transcription, parsing) runs before the lock, so it never holds up another version
        _capture_review_events(event, raw.payload, deps)
        try:
            items = (
                attachment_items(
                    event.source, event.object_id, raw.payload, deps.attachment_tools
                )
                if event.object_type == "attachment"
                else normalize(
                    event.source, event.object_type, event.object_id, raw.payload
                )
            )
            chunks, redactions = _process_items(items, event, deps)
        except ValueError as error:
            unprocessable = error  # handled under the lock below
        tag_entities(chunks, tenant, deps)

    store = deps.chunk_store_factory(tenant)
    try:
        store.lock_origin(event.origin)
        # read again under the lock: an erasure that ran after the first read found nothing to delete, so storing
        # what was read would bring the erased object back (shortcut: one more read per message)
        if raw is not None and reader.read(event) is None:
            raw = None

        if (
            raw is None
        ):  # this raw object was erased: the chunks made from it, their texts and vectors go too, and no others
            removed = store.delete_object_chunks(event.origin, event.object_key)
            # claims and links, then texts, then the commit: a failure before the commit leaves the rows and their
            # texts for the retry; a failed commit leaves rows without text, which embed_pending sets aside
            if removed:  # the live version was erased; an older version's erasure leaves the live claims alone
                _clear_derived(event, deps)
            text_store.delete(removed)
            store.commit()
            audit.record(
                trace_id,
                "system:pipeline",
                "raw_object_erased",
                "raw_object",
                event.object_key,
                removed=len(removed),
            )
            return RawResult("erased", removed=len(removed))

        if unprocessable is not None:
            # the same input fails the same way on every retry: close the object instead of leaving the last
            # version readable under access its source may have tightened since
            _fail_closed(event, raw.version, store, trace_id, deps)
            raise unprocessable
        if not items:  # a type nobody maps: leave what is stored alone, and say so
            audit.record(
                trace_id,
                "system:pipeline",
                "raw_object_skipped",
                "raw_object",
                event.object_key,
                reason="no mapping for this source and object type",
                source=event.source,
                raw_object_type=event.object_type,
            )  # not `object_type`: that is the writer's own argument
            return RawResult("skipped")
        if redactions:
            audit.record(
                trace_id,
                "system:pipeline",
                "pii_filtered",
                "raw_object",
                event.object_key,
                counts=redactions,
            )
        if chunks:
            write_chunk_text(chunks, tenant, trace_id, deps)
        result = store.replace_object_chunks(event.origin, raw.version, chunks)
        store.commit()
        if result.status == "stale":
            # this attempt wrote texts before the store said it was stale; the store names those no live row uses
            unused = result.removed_refs
        else:
            kept = {c.evidence_ref for c in chunks}
            unused = [
                ref for ref in result.removed_refs if ref not in kept
            ]  # never delete a text the new chunks still use
        text_store.delete(
            unused
        )  # still under the lock: no other version can make these live meanwhile
        if result.status != "stale":
            _store_links(
                event, raw.payload, deps
            )  # under the lock: only the live version writes links
    finally:
        store.close()
    if result.status == "stale":
        audit.record(
            trace_id,
            "system:pipeline",
            "raw_object_stale",
            "raw_object",
            event.object_key,
            version=raw.version,
        )
        return RawResult("stale")
    _store_claims(event, raw.payload, raw.version, chunks, trace_id, deps)
    audit.record(
        trace_id,
        "system:pipeline",
        "raw_object_processed",
        "raw_object",
        event.object_key,
        chunks=len(chunks),
        removed=len(unused),
        items=len(items),
        no_reader=sum(1 for c in chunks if not c.visible_principals),
        external_blocked=sum(1 for c in chunks if not c.external_model_allowed),
    )
    return RawResult("processed", chunks=len(chunks), removed=len(unused))


def check_conformance(
    claims: list[Claim], tenant_id: str, trace_id: str, deps: PipelineDeps
) -> dict[str, int]:
    """Compare claims with what the code shows and store one verdict per claim. Returns the count per status.

    Run it when claims or code have changed (a job, not part of one raw-object message: code changes arrive as
    other objects). Fails closed: a lookup or store error propagates and no verdict is saved.
    """
    if deps.code_observations_factory is None or deps.conformance_store_factory is None:
        raise RuntimeError("no code observations or conformance store configured")
    verdicts = check_all(claims, deps.code_observations_factory(tenant_id).lookup)
    store = deps.conformance_store_factory(tenant_id)
    try:
        store.save_verdicts(verdicts)
        store.commit()
    finally:
        store.close()
    counts: dict[str, int] = {}
    for verdict in verdicts:
        counts[verdict.status] = counts.get(verdict.status, 0) + 1
    deps.audit_factory("pipeline", tenant_id).record(
        trace_id,
        "system:pipeline",
        "conformance_checked",
        "claim_batch",
        trace_id,
        **counts,
    )
    return counts


MISSING_TEXT_ALARM = (
    10  # a batch of at least this many chunks with no text at all stops the run
)


def embed_pending(deps: PipelineDeps, tenant_id: str, trace_id: str) -> int:
    """Embeds one tenant's chunks that are missing a vector under the active profile. Returns the count.

    The profile's table and vector index must already exist (storage owner). Fails closed: an embedder error
    propagates, and batches already stored stay stored. The one exception is an input the embedding service rejects
    (`EmbeddingInputError`, for example a chunk that is too long): that chunk is set aside with an
    `embedding_skipped` audit event and the rest are embedded, so one bad chunk cannot stop the tenant's queue.
    A chunk whose text is missing is set aside the same way, unless a whole batch (MISSING_TEXT_ALARM or more) has
    no text, which raises. A network or server error is not that: it propagates and nothing is skipped.
    """
    profile = deps.active_profile
    if profile is None:
        return 0
    if deps.text_store_factory is None:
        raise RuntimeError("no chunk text store configured")
    repo = deps.repo_factory(tenant_id)
    try:
        embedder = embedder_from(deps.embedder_for, profile)
        text_store = deps.text_store_factory(tenant_id)
        audit = deps.audit_factory("pipeline", tenant_id)
        total = 0
        skipped: list[
            str
        ] = []  # chunks the embedding service rejected, left out of the queue for this run
        while True:
            pending = repo.pending_chunks(profile, exclude=skipped)
            if not pending:
                break
            if profile.external:  # the store should not return these; one that slips through is still not sent
                for chunk in pending:
                    if not chunk.external_model_allowed:
                        skipped.append(chunk.chunk_id)
                        audit.record(
                            trace_id,
                            "system:embedding",
                            "embedding_skipped",
                            "chunk",
                            chunk.chunk_id,
                            reason="not allowed for an external model",
                        )
                pending = [c for c in pending if c.external_model_allowed]
                if not pending:
                    continue
            texts = text_store.read([c.evidence_ref for c in pending])
            # never embed a chunk without its text, and never skip it silently; one such row (an erasure whose commit
            # failed after its texts were deleted) must not stop the tenant's queue, but a batch with no text at all
            # means the text store is wrong (another bucket or prefix), so that stops the run
            if len(pending) >= MISSING_TEXT_ALARM and not any(
                c.evidence_ref in texts for c in pending
            ):
                raise RuntimeError(
                    f"chunk text missing for all {len(pending)} chunks of a batch; check the text store"
                )
            for chunk in pending:
                if chunk.evidence_ref not in texts:
                    skipped.append(chunk.chunk_id)
                    audit.record(
                        trace_id,
                        "system:embedding",
                        "embedding_skipped",
                        "chunk",
                        chunk.chunk_id,
                        reason="chunk text missing",
                    )
            pending = [c for c in pending if c.evidence_ref in texts]
            if not pending:
                continue
            inputs = [f"{c.context}\n{texts[c.evidence_ref]}" for c in pending]
            try:
                vectors = embedder.embed(inputs)
            except (
                EmbeddingInputError
            ):  # something in this batch was rejected: find it, embed the rest
                kept, vectors = [], []
                for item, text in zip(pending, inputs, strict=True):
                    try:
                        vectors += embedder.embed([text])
                        kept.append(item)
                    except EmbeddingInputError:
                        skipped.append(item.chunk_id)
                        audit.record(
                            trace_id,
                            "system:embedding",
                            "embedding_skipped",
                            "chunk",
                            item.chunk_id,
                            reason="input rejected by the embedding service",
                            characters=len(text),
                        )
                pending = kept
                if not pending:
                    continue
            repo.store_embeddings(
                profile,
                [(c.chunk_id, v) for c, v in zip(pending, vectors, strict=True)],
            )
            audit.record(
                trace_id,
                "system:embedding",
                "model_called",
                "embedding_batch",
                profile.profile_id,
                model=profile.model,
                texts=len(pending),
            )
            repo.commit()
            total += len(pending)
        return total
    finally:
        repo.close()
