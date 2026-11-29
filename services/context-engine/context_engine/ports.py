"""What the context engine needs from storage. The implementation (tables, indexes) belongs to the storage owner.

One instance is bound to one tenant. Every search must apply the tenant and the access predicate inside the same
query as the search, never after the top-k cut (development standards, section 3; ADR-030).
"""

from __future__ import annotations

from typing import Any, Protocol

from usep.embeddings import EmbeddingProfile
from usep.search_filter import SearchFilter


class SearchStore(Protocol):
    """The three lanes take the same optional filter. An empty field of it means no restriction (not "match nothing");
    a non-empty field narrows the result inside the same statement, in addition to the tenant and access predicate,
    never instead of them. `sources` match chunk.source_type, `repos` match chunk.repo, `stories` overlap
    chunk.story_keys. Every value is a bound parameter.
    """

    def semantic_ids(
        self,
        profile: EmbeddingProfile,
        qvec: list[float],
        principals: list[str],
        limit: int,
        flt: SearchFilter | None = None,
    ) -> list[str]: ...

    def keyword_ids(
        self,
        query: str,
        principals: list[str],
        limit: int,
        flt: SearchFilter | None = None,
    ) -> list[str]: ...

    def code_ids(
        self,
        principals: list[str],
        terms: list[str],
        paths: list[str],
        refs: list[str],
        limit: int,
        flt: SearchFilter | None = None,
    ) -> list[str]:
        """Exact symbol, path and commit SHA matches rank first; partial identifier matches come after."""
        ...

    def entity_lane_ids(
        self,
        principals: list[str],
        direct: list[str],
        related: list[str],
        limit: int,
        flt: SearchFilter | None = None,
    ) -> list[str]:
        """Chunks whose entity_ids overlap `direct` or `related` (`related` includes `direct`). Chunks about a directly
        mentioned entity rank before chunks about a related one. Same tenant, access and filter rules as the other lanes.
        """
        ...

    def chunks_by_id(
        self, ids: list[str], principals: list[str]
    ) -> list[dict[str, Any]]:
        """chunk_id, parent_entity_id, context, source_type, evidence_ref, source_object_key, visible_principals,
        external_model_allowed (a row that leaves it out is treated as not allowed).
        No text: it is in the chunk text store, which the engine reads by evidence_ref after this access-checked call.
        """
        ...

    def store_prompt(
        self, trace_id: str, prompt_hash: str, prompt_text: str, readers: list[str]
    ) -> None:
        """`readers` are the principals who may see every chunk in the prompt; only they (and audit administrators)
        may read the stored text back. Empty means nobody but audit administrators.
        """
        ...

    def log_query(
        self,
        trace_id: str,
        requester: str,
        question: str,
        intent: dict[str, Any],
        retrieved: list[str],
        answer: list[dict[str, Any]],
        unsupported: list[dict[str, Any]],
        model: str | None,
        profile_id: str | None,
        prompt_version: str | None,
    ) -> None: ...

    def commit(self) -> None: ...

    def close(self) -> None: ...
