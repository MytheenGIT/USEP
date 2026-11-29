"""Processing stages (Normalizer, Chunker, Embedding worker rows): filter before chunking, embed with fakes."""

import pytest
from pipeline.adapters.beautifulsoup import Bs4Sections
from pipeline.adapters.treesitter import TreeSitterSymbols
from pipeline.domain.item import SourceItem
from pipeline.ports import PendingChunk
from pipeline.service import PipelineDeps, embed_pending, process_item

from usep.embeddings import EmbeddingProfile, LocalHashEmbedder, new_profile_id
from usep.ports.models import EmbeddingInputError

CARD = "4111 1111 1111 1111"  # a Luhn-valid test card number
PROFILE = EmbeddingProfile(
    new_profile_id("local-hash", "t", 8), "local-hash", "t", 8, active=True
)


def local_embedder(profile):
    return LocalHashEmbedder(profile.dimension)


class Audit:
    """Stands in for the audit writer, which another team owns."""

    def __init__(self):
        self.rows = []

    def factory(self, component, tenant_id):
        rows = self.rows

        class Writer:
            def record(self, trace_id, actor, action, object_type, object_id, **fields):
                row = {
                    "trace_id": trace_id,
                    "actor": actor,
                    "action": action,
                    "component": component,
                    "tenant_id": tenant_id,
                    **fields,
                }
                rows.append(row)
                return row

        return Writer()


class FakeStore:
    def __init__(self, pending):
        # a 3-tuple is a chunk that may go to an external model; pass a PendingChunk for any other case
        self.chunks = [
            c if isinstance(c, PendingChunk) else PendingChunk(*c, True)
            for c in pending
        ]
        self.stored, self.closed = [], False

    def pending_chunks(self, profile, limit=500, exclude=()):
        done = {
            cid for cid, _ in self.stored
        }  # like the real query: no vector yet, minus the excluded
        return [
            c
            for c in self.chunks
            if c.chunk_id not in done and c.chunk_id not in exclude
        ][:limit]

    def store_embeddings(self, profile, pairs):
        self.stored.extend(pairs)

    def commit(self):
        pass

    def close(self):
        self.closed = True


class MemoryTextStore:
    """Stands in for the S3 chunk text store, which the storage owner builds. One instance per tenant."""

    def __init__(self, tenant="tenant-1", objects=None):
        self.tenant, self.objects, self.reads = tenant, dict(objects or {}), []

    def write(self, chunks):
        refs = {c.chunk_id: f"evidence/{self.tenant}/{c.chunk_id}" for c in chunks}
        self.objects.update({refs[c.chunk_id]: c.text for c in chunks})
        return refs

    def read(self, refs):
        self.reads.append(list(refs))
        return {r: self.objects[r] for r in refs if r in self.objects}

    def delete(self, refs):
        self.deleted = [*getattr(self, "deleted", []), *refs]
        for ref in refs:
            self.objects.pop(ref, None)  # a ref that is already gone is not an error


def deps_with(store, audit, **extra):
    return PipelineDeps(
        repo_factory=lambda tenant: store, audit_factory=audit.factory, **extra
    )


def with_text(store=None, **objects):
    """Deps keyword for a text store holding the given ref -> text objects, and the store itself."""
    text_store = store or MemoryTextStore(objects=objects)
    return {"text_store_factory": lambda tenant: text_store}, text_store


# ---------- process_item ----------


def test_the_filter_runs_before_chunking_so_no_chunk_holds_the_card_number():
    issue = {
        "key": "P-1",
        "fields": {"summary": f"Card {CARD} in logs", "description": None},
    }
    result = process_item(
        SourceItem("jira", "issue", "P-1", issue),
        "jira",
        "raw/jira/p1.json",
        deps_with(None, Audit()),
    )
    assert result.redactions == {"card_number": 1}
    assert result.chunks and all(
        CARD not in c.text and CARD not in c.context for c in result.chunks
    )
    assert issue["fields"]["summary"].startswith(
        "Card 4111"
    )  # the input item is not modified


def test_confluence_needs_a_configured_html_parser_and_fails_closed_without_one():
    page = {
        "id": "9",
        "title": "T",
        "version": {"number": 1},
        "body": {"storage": {"value": "<p>text</p>"}},
    }
    item = SourceItem("confluence", "page", "9", page)
    with pytest.raises(RuntimeError):
        process_item(item, "confluence", "raw/c/9.json", deps_with(None, Audit()))
    result = process_item(
        item, "confluence", "raw/c/9.json", deps_with(None, Audit(), html=Bs4Sections())
    )
    assert result.chunks


def test_gitlab_chunks_get_symbols_from_the_configured_extractor():
    mr = {
        "iid": 3,
        "title": "t",
        "description": "d",
        "web_url": "https://gitlab.example/g/r/-/merge_requests/3",
        "changes": [
            {
                "new_path": "svc/items.py",
                "diff": "@@ -0,0 +1,2 @@\n+def fetch_items(x):\n+    return x",
            }
        ],
    }
    item = SourceItem("gitlab", "merge_request", "3", mr)
    plain = process_item(item, "gitlab", "raw/g/3.json", deps_with(None, Audit()))
    with_symbols = process_item(
        item,
        "gitlab",
        "raw/g/3.json",
        deps_with(None, Audit(), symbols=TreeSitterSymbols()),
    )
    assert all(
        not c.symbols for c in plain.chunks
    )  # no parser configured: no symbols, chunks still produced
    assert any(c.symbols == ["fetch_items"] for c in with_symbols.chunks)


# ---------- write_chunk_text ----------


def test_write_chunk_text_sets_the_reference_audits_and_keeps_the_tenant():
    from pipeline.service import write_chunk_text

    issue = {"key": "P-1", "fields": {"summary": "Rounding", "description": None}}
    audit, tenants = Audit(), []
    text_store = MemoryTextStore("tenant-1")
    deps = deps_with(
        None, audit, text_store_factory=lambda t: tenants.append(t) or text_store
    )
    chunks = process_item(
        SourceItem("jira", "issue", "P-1", issue), "jira", "raw/p1.json", deps
    ).chunks
    write_chunk_text(chunks, "tenant-1", "trace-1", deps)
    assert tenants == ["tenant-1"]
    assert all(c.evidence_ref == f"evidence/tenant-1/{c.chunk_id}" for c in chunks)
    assert text_store.objects[chunks[0].evidence_ref] == chunks[0].text
    assert [(r["action"], r["tenant_id"], r["chunks"]) for r in audit.rows] == [
        ("evidence_written", "tenant-1", len(chunks))
    ]


def test_write_chunk_text_fails_closed_without_a_store_or_when_a_reference_is_missing():
    from pipeline.service import write_chunk_text

    from usep.chunk import Chunk

    chunk = Chunk("c1", "jira", "P-1", "raw/p1", "P-1", 0, "text", "ctx", "h", 1)
    with pytest.raises(RuntimeError):
        write_chunk_text([chunk], "tenant-1", "t", deps_with(None, Audit()))

    class Forgetful(MemoryTextStore):
        def write(self, chunks):
            return {}

    with pytest.raises(RuntimeError):
        write_chunk_text(
            [chunk],
            "tenant-1",
            "t",
            deps_with(None, Audit(), text_store_factory=lambda t: Forgetful()),
        )
    assert chunk.evidence_ref == ""


# ---------- embed_pending ----------


def test_embed_pending_reads_the_text_from_the_text_store_and_embeds_context_with_it():
    seen = []

    class Recording(LocalHashEmbedder):
        def embed(self, texts):
            seen.extend(texts)
            return super().embed(texts)

    store, audit = FakeStore([("c1", "Title", "ref1")]), Audit()
    extra, _ = with_text(ref1="body text")
    deps = deps_with(
        store,
        audit,
        active_profile=PROFILE,
        embedder_for=lambda p: Recording(p.dimension),
        **extra,
    )
    assert embed_pending(deps, "tenant-1", "trace-1") == 1
    assert seen == ["Title\nbody text"]


def test_embed_pending_sets_aside_a_chunk_whose_text_is_missing_and_embeds_the_rest():
    store, audit = FakeStore([("c1", "ctx", "gone"), ("c2", "ctx", "ref2")]), Audit()
    extra, _ = with_text(ref2="body")
    deps = deps_with(
        store, audit, active_profile=PROFILE, embedder_for=local_embedder, **extra
    )
    assert embed_pending(deps, "tenant-1", "trace-1") == 1  # the queue is not stopped
    assert [cid for cid, _ in store.stored] == ["c2"] and store.closed
    assert any(
        r["action"] == "embedding_skipped" and r.get("reason") == "chunk text missing"
        for r in audit.rows
    )  # never skipped silently
    with pytest.raises(
        RuntimeError, match="text store"
    ):  # no text store configured at all
        embed_pending(
            deps_with(
                FakeStore([("c1", "ctx", "r")]),
                Audit(),
                active_profile=PROFILE,
                embedder_for=local_embedder,
            ),
            "tenant-1",
            "trace-1",
        )


def test_embed_pending_stores_vectors_audits_each_batch_and_closes_the_store():
    store, audit = FakeStore([("c1", "ctx", "r1"), ("c2", "ctx", "r2")]), Audit()
    extra, _ = with_text(r1="text one", r2="text two")
    deps = deps_with(
        store, audit, active_profile=PROFILE, embedder_for=local_embedder, **extra
    )
    assert embed_pending(deps, "tenant-1", "trace-1") == 2
    assert [cid for cid, _ in store.stored] == ["c1", "c2"] and store.closed
    assert len(audit.rows) == 1  # every model call is audited
    assert audit.rows[0]["action"] == "model_called" and audit.rows[0]["texts"] == 2
    assert (
        audit.rows[0]["component"] == "pipeline"
        and audit.rows[0]["tenant_id"] == "tenant-1"
    )


def test_embed_pending_does_nothing_without_a_profile():
    store = FakeStore([("c1", "ctx", "r1")])
    assert embed_pending(deps_with(store, Audit()), "tenant-1", "trace-1") == 0
    assert store.stored == []


def test_embed_pending_fails_closed_without_an_embedder_and_when_the_embedder_fails():
    extra, _ = with_text(r1="text")
    store = FakeStore([("c1", "ctx", "r1")])
    with pytest.raises(RuntimeError):
        embed_pending(
            deps_with(store, Audit(), active_profile=PROFILE, **extra),
            "tenant-1",
            "trace-1",
        )
    assert store.closed

    def broken(profile):
        raise ConnectionError("embedding service down")

    store = FakeStore([("c1", "ctx", "r1")])
    with pytest.raises(ConnectionError):
        embed_pending(
            deps_with(
                store, Audit(), active_profile=PROFILE, embedder_for=broken, **extra
            ),
            "tenant-1",
            "trace-1",
        )
    assert store.stored == [] and store.closed


class Picky(LocalHashEmbedder):
    """Rejects any text that contains BAD, the way an embedding service rejects an input that is too long."""

    def embed(self, texts):
        if any("BAD" in t for t in texts):
            raise EmbeddingInputError("rejected")
        return super().embed(texts)


def test_one_rejected_chunk_is_set_aside_and_audited_and_the_rest_are_embedded():
    store, audit = (
        FakeStore([("c1", "ctx", "r1"), ("c2", "ctx", "r2"), ("c3", "ctx", "r3")]),
        Audit(),
    )
    extra, _ = with_text(r1="fine", r2="BAD " + "x" * 50, r3="also fine")
    deps = deps_with(
        store,
        audit,
        active_profile=PROFILE,
        embedder_for=lambda p: Picky(p.dimension),
        **extra,
    )
    assert embed_pending(deps, "tenant-1", "trace-1") == 2
    assert [cid for cid, _ in store.stored] == ["c1", "c3"] and store.closed
    skipped = [r for r in audit.rows if r["action"] == "embedding_skipped"]
    assert len(skipped) == 1 and skipped[0]["characters"] == len("ctx\nBAD " + "x" * 50)
    assert "BAD" not in str(skipped)  # the audit event never carries the text
    assert [r["texts"] for r in audit.rows if r["action"] == "model_called"] == [2]


def test_a_rejected_chunk_does_not_block_later_chunks_beyond_the_first_batch_or_a_second_run_of_the_queue():
    chunks = [("bad", "ctx", "rb")] + [(f"ok{i}", "ctx", f"r{i}") for i in range(3)]
    store = FakeStore(chunks)
    extra, _ = with_text(rb="BAD", r0="a", r1="b", r2="c")
    deps = deps_with(
        store,
        Audit(),
        active_profile=PROFILE,
        embedder_for=lambda p: Picky(p.dimension),
        **extra,
    )
    assert (
        embed_pending(deps, "tenant-1", "t") == 3
    )  # the bad chunk was first in line, and the queue still moved on
    assert {cid for cid, _ in store.stored} == {"ok0", "ok1", "ok2"}


def test_a_service_outage_is_not_a_reason_to_skip_chunks():
    class Down(LocalHashEmbedder):
        def embed(self, texts):
            raise ConnectionError("embedding service down")

    store, audit = FakeStore([("c1", "ctx", "r1"), ("c2", "ctx", "r2")]), Audit()
    extra, _ = with_text(r1="a", r2="b")
    deps = deps_with(
        store,
        audit,
        active_profile=PROFILE,
        embedder_for=lambda p: Down(p.dimension),
        **extra,
    )
    with pytest.raises(ConnectionError):
        embed_pending(deps, "tenant-1", "t")
    assert (
        store.stored == []
        and not [r for r in audit.rows if r["action"] == "embedding_skipped"]
        and store.closed
    )


class Spy(LocalHashEmbedder):
    """Records every text it is asked to embed."""

    def __init__(self, dimension):
        super().__init__(dimension)
        self.seen = []

    def embed(self, texts):
        self.seen.extend(texts)
        return super().embed(texts)


def test_a_chunk_not_allowed_for_external_models_is_not_sent_to_an_external_embedding_service():
    spy, audit = Spy(8), Audit()
    store = FakeStore(
        [
            PendingChunk("ok", "ctx", "r1", True),
            PendingChunk("secret", "ctx", "r2", False),
        ]
    )
    extra, texts = with_text(r1="public text", r2="restricted text")
    deps = deps_with(
        store, audit, active_profile=PROFILE, embedder_for=lambda p: spy, **extra
    )
    assert PROFILE.external  # a hosted service
    assert (
        embed_pending(deps, "tenant-1", "t") == 1
    )  # the store returned the blocked chunk anyway: the worker still holds it back
    assert [cid for cid, _ in store.stored] == ["ok"] and all(
        "restricted" not in t for t in spy.seen
    )
    assert "r2" not in [
        ref for reads in texts.reads for ref in reads
    ]  # its text was never read
    skipped = [r for r in audit.rows if r["action"] == "embedding_skipped"]
    assert [(r["reason"]) for r in skipped] == ["not allowed for an external model"]
    assert "restricted" not in str(audit.rows)


def test_an_in_network_embedding_profile_may_embed_chunks_blocked_for_external_services():
    from dataclasses import replace

    spy = Spy(8)
    store = FakeStore(
        [PendingChunk("a", "ctx", "r1", True), PendingChunk("b", "ctx", "r2", False)]
    )
    extra, _ = with_text(r1="one", r2="two")
    profile = replace(PROFILE, external=False)
    deps = deps_with(
        store, Audit(), active_profile=profile, embedder_for=lambda p: spy, **extra
    )
    assert embed_pending(deps, "tenant-1", "t") == 2 and {
        cid for cid, _ in store.stored
    } == {"a", "b"}
