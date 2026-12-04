"""The entity directory interface (entity and link resolver, ontology registry). The implementation belongs to the owner of
the resolver and the graph, not to retrieval.

It links chunks to ontology entities in both directions: at ingest, which entities a source object is about; at query
time, which entities a question mentions and which entities are related to them. Entity IDs are opaque strings here.
One instance is bound to one tenant. Only approved links belong in its answers (auto-linked or steward-approved),
never unresolved candidates.
"""

from __future__ import annotations

from typing import Protocol


class EntityDirectory(Protocol):
    version: str  # the ontology release the answers come from; stored on chunks so a release change can trigger re-tagging

    def entities_for(self, source_type: str, parent_entity_id: str) -> list[str]:
        """Entities a source object (a Jira issue, a merge request, a file, a page) is about, including approved links."""
        ...

    def resolve(self, text: str) -> list[str]:
        """Entities a question mentions: exact keys, names and aliases. Empty when none match."""
        ...

    def neighbours(self, entity_ids: list[str], hops: int) -> list[str]:
        """Entities reachable from these along ontology relationships within `hops` edges (not including the inputs)."""
        ...
