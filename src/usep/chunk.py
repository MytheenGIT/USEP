"""A chunk of source text with the metadata the stores and the search lanes need."""

from __future__ import annotations

from dataclasses import dataclass, field

CHUNKER_VERSION = "2.9.0"  # 2.9.0: IDs leave out the page version, commit ref and line range; context redacted; 2.8.0: access list, sensitivity and external-model flag on chunks; 2.7.0: origin on chunks, IDs stable across raw versions; 2.6.0: code and merge request chunks capped in size, oversize files skipped; 2.5.2: merged table cells repeated; 2.5.1: criteria keep their sub-headings and numbered lists; 2.5.0: Confluence heading paths, packed small sections and table rows, Jira criteria end at the next heading and table rows; 2.4.0: Jira facts line and ADF links and code, Confluence nesting and code macros, size cap; 2.3.0: entity_ids and ontology_version on chunks; 2.2.0: chunk text lives in S3, evidence_ref on chunks; 2.1.0: repo and story_keys; 2.0.0: code files chunked by definition


@dataclass
class Chunk:
    chunk_id: str
    source_type: str
    source_item_id: str
    source_object_key: str
    parent_entity_id: str
    position: int
    text: str
    context: str  # title / version / frame name carried with the chunk
    content_hash: str
    token_count: int
    chunker_version: str = CHUNKER_VERSION
    symbols: list[str] = field(
        default_factory=list
    )  # code lane: definitions from tree-sitter
    paths: list[str] = field(default_factory=list)  # code lane: file paths touched
    refs: list[str] = field(default_factory=list)  # code lane: commit SHAs mentioned
    repo: str = ""  # search filter: the GitLab repository as group/repo (usep.search_filter.repo_path); empty elsewhere
    story_keys: list[str] = field(
        default_factory=list
    )  # search filter: a Jira chunk's own issue key; empty elsewhere
    # Where the text is stored (S3 evidence store), set by write_chunk_text. The text is not stored in Postgres;
    # the metadata row carries this reference instead. The format is the text store's, not this code's.
    evidence_ref: str = ""
    # Ontology entities the chunk is about (from the entity directory, set by tag_entities) and the ontology release
    # that said so. Empty when no directory is configured or nothing resolved.
    # The raw object these chunks came from, as "source/object_type/object_id": the same for every version of it, so a new
    # version replaces the old chunks by origin. Empty when the chunks were made outside the raw-object flow.
    origin: str = ""
    # Who may read this chunk and whether its text may go to an external model, from the object's access information.
    # The defaults are closed: no reader, most sensitive, not for external models.
    visible_principals: list[str] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)
    sensitivity: int = 3
    external_model_allowed: bool = False
    entity_ids: list[str] = field(default_factory=list)
    ontology_version: str = ""
