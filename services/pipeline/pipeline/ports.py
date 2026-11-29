"""What the embedding worker needs from storage. The implementation (tables, vector index) belongs to the storage owner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pipeline.domain.claims import Claim
from pipeline.domain.conformance import Lookup, Verdict
from pipeline.domain.item import Access, SourceItem
from pipeline.domain.links import Link
from pipeline.domain.raw_event import RawObjectEvent
from pipeline.domain.review_events import ReviewEvent
from usep.chunk import Chunk
from usep.embeddings import EmbeddingProfile


@dataclass(frozen=True)
class RawObject:
    payload: dict[str, Any]  # the decrypted raw payload, as the connector wrote it
    version: str  # sortable and comparable as text: the raw index's import time (UTC ISO 8601 with milliseconds)


class RawObjectReader(Protocol):
    """One instance per tenant. Reads one raw object from the object store and decrypts it."""

    def read(self, event: RawObjectEvent) -> RawObject | None:
        """None only when the object was erased (its key was cleared, so it can no longer be read). Any other failure,
        including an index row that is not there yet, raises, so the message is tried again.
        """
        ...


@dataclass(frozen=True)
class ReplaceResult:
    status: str  # "replaced" or "stale" (the store already holds a newer version of this source object)
    removed_refs: list[str] = field(
        default_factory=list
    )  # replaced: refs of chunks that no longer exist; stale: refs of the offered chunks that no live row uses


class ChunkStore(Protocol):
    """One instance per tenant. The chunk metadata rows; the text is in the chunk text store, never here."""

    def lock_origin(self, origin: str) -> None:
        """Waits until no other instance holds this origin, then holds it until `close()`, across commits. The worker
        takes it before it writes, so re-checking the raw object, writing texts, replacing rows, deleting the texts no
        longer used and writing links and claims happen for one version of an origin at a time: evidence refs are shared across
        versions, and without it one version can delete a text another has just made live again.

        In Postgres: a session advisory lock on the origin's hash, released in close. The lock lives on one server
        connection, so this store needs that connection for its whole life: a direct connection, or a pooler in
        session mode. Behind a pooler in transaction mode (PgBouncer `pool_mode = transaction`), the connection goes
        back to the pool at the first commit and the lock no longer protects anything, so do not use one here.
        """
        ...

    def live_version(self, origin: str) -> str | None:
        """The version stored for this origin, or None when nothing is stored (never processed, or its last rows were
        erased). Called under `lock_origin`, before claims are written, so only the live version writes them."""
        ...

    def replace_object_chunks(
        self, origin: str, version: str, chunks: list[Chunk]
    ) -> ReplaceResult:
        """In one transaction: if `version` is not older than the version stored for this origin, make `chunks` the
        origin's chunks (insert new IDs, delete the rest; a row whose ID is unchanged keeps its vector but takes the new
        chunk's metadata, above all `source_object_key`, so the row always names the raw version it now comes from) and
        return "replaced" with the evidence refs that are no longer used; otherwise change nothing and return "stale"
        with the refs of the offered chunks that no live row of this origin uses (the worker wrote those texts before
        the check and deletes them; an empty list deletes nothing).
        The version check and the replace must be one atomic step per origin (lock the origin's row, or compare and set
        in SQL), or two versions processed at the same time can leave the older one in place.
        Each chunk carries who may read it (`visible_principals`, `scopes`), its `sensitivity` and `external_model_allowed`;
        the store keeps them with the row.
        """
        ...

    def close_object_chunks(self, origin: str, version: str) -> str:
        """In one transaction: if `version` is not older than the version stored for this origin, give every row of the
        origin no readers (`visible_principals` empty) and `external_model_allowed` false, keep the rows, texts and
        vectors, store `version` as the origin's version, and return "closed"; otherwise change nothing and return
        "stale". Used when a version can never be processed; the next version's `replace_object_chunks` sets the
        access again."""
        ...

    def delete_object_chunks(self, origin: str, object_key: str) -> list[str]:
        """Removes the chunk rows of this origin that come from this raw object (`source_object_key == object_key`;
        their vectors go with them) and returns their evidence refs. Chunks that come from another version of the same
        origin stay: erasing an old version must not remove what a newer, readable version made. When it removes the
        origin's last rows, the origin's stored version goes too (`live_version` returns None).
        """
        ...

    def commit(self) -> None: ...

    def close(self) -> None: ...


class ReviewEventStore(Protocol):
    """One instance per tenant. Append-only: events are only ever added, never changed or removed."""

    def append(self, events: Sequence[ReviewEvent]) -> int:
        """Insert the events whose `event_id` is not stored yet (the same fact arrives again with every version of the
        raw object) and return how many were new. An existing event is left exactly as it is.
        """
        ...

    def commit(self) -> None: ...

    def close(self) -> None: ...


class ClaimStore(Protocol):
    """One instance per tenant. Claims are derived from one raw object and live and die with it."""

    def claims_digest(self, origin: str) -> str | None:
        """The digest stored with the claims of `origin` by the last `replace_object_claims`, or None."""
        ...

    def replace_object_claims(
        self, origin: str, claims: Sequence[Claim], digest: str
    ) -> None:
        """Make `claims` the complete set of claims for the source object `origin` (empty: remove them all), and
        remember `digest` with them so the same text is not sent to the model again.
        """
        ...

    def commit(self) -> None: ...

    def close(self) -> None: ...


class CodeObservations(Protocol):
    """One instance per tenant. What the stored code shows, read from the chunks (symbols, constants, manifests)."""

    def lookup(self, claim: Claim) -> Lookup:
        """Hits for the names in the claim's terms, within the code the claim is about (the repositories changed by
        the merge requests that reference its story, or the module it names). `code_present` is false when none.
        A hit's `value` is what the code assigns to the name, when the chunk shows it.
        """
        ...


class ConformanceStore(Protocol):
    """One instance per tenant. The latest verdict per claim."""

    def save_verdicts(self, verdicts: Sequence[Verdict]) -> None:
        """Insert or replace the verdict of each `claim_id`."""
        ...

    def commit(self) -> None: ...

    def close(self) -> None: ...


class LinkStore(Protocol):
    """One instance per tenant. Links are derived from one raw object and live and die with it."""

    def replace_object_links(self, origin: str, links: Sequence[Link]) -> None:
        """Make `links` the complete set of links found in the source object `origin` (empty: remove them all)."""
        ...

    def commit(self) -> None: ...

    def close(self) -> None: ...


class AccessResolver(Protocol):
    """One instance per tenant. Works out an object's Access from what the source and its evidence say about it."""

    def resolve(self, item: SourceItem, redactions: Mapping[str, int]) -> Access:
        """`redactions` are the counts, by kind, of what the sensitive-data filter found in the item."""
        ...


@dataclass(frozen=True)
class PendingChunk:
    chunk_id: str
    context: str
    evidence_ref: str
    external_model_allowed: bool  # False: this chunk's text may not be sent to an external embedding service


class EmbeddingStore(Protocol):
    """One instance is bound to one tenant. The table for a profile must already exist."""

    def pending_chunks(
        self, profile: EmbeddingProfile, limit: int = 500, exclude: Sequence[str] = ()
    ) -> list[PendingChunk]:
        """The chunks that have no vector under this profile yet, oldest first,
        leaving out the chunk IDs in `exclude` (chunks the embedding service rejected in this run). The text is
        not in Postgres: the worker reads it from the chunk text store by evidence_ref. When `profile.external` is true, return
        only chunks whose `external_model_allowed` is true (in the same query); the worker checks again.
        """
        ...

    def store_embeddings(
        self, profile: EmbeddingProfile, pairs: list[tuple[str, list[float]]]
    ) -> None: ...

    def commit(self) -> None: ...

    def close(self) -> None: ...
