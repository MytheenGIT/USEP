"""The chunk text store interface (S3 evidence store). The implementation belongs to the storage owner.

Chunk text lives in the evidence store, not in Postgres (architecture flow, section D). Postgres keeps the chunk's
metadata, access list, search columns and vectors, plus the reference to the text. One instance is bound to one
tenant, so a reference from another tenant cannot be read through it.
"""

from __future__ import annotations

from typing import Protocol

from usep.chunk import Chunk


class ChunkTextStore(Protocol):
    def write(self, chunks: list[Chunk]) -> dict[str, str]:
        """Stores each chunk's text and returns chunk_id -> evidence_ref, one entry per chunk. Same chunk, same
        reference: chunk IDs are deterministic, so writing again must be a no-op.
        """
        ...

    def read(self, refs: list[str]) -> dict[str, str]:
        """evidence_ref -> text. A reference that cannot be read is left out of the result, never faked."""
        ...

    def delete(self, refs: list[str]) -> None:
        """Removes these texts (a chunk was replaced, or its source object was erased). A reference that is already
        gone is not an error, so a repeated delete is safe.
        """
        ...
