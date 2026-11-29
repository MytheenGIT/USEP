"""Module 4: hybrid retrieval (spec section 5).

Steps: normalize the query (story keys, SHAs, paths), vector search on the
active profile, keyword search on tsvector, reciprocal rank fusion, and
de-duplication by parent entity. Scores are shown as "retrieval relevance",
not as the probability the chunk is correct.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from usep.search_filter import extract_story_keys

RRF_K = 60
MAX_PER_PARENT = (
    3  # chunks of one source item (an issue, a page, a file) that may reach the prompt
)

_SHA = re.compile(
    r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"
)  # needs a digit and a letter a-f, so plain words and numbers are not taken for SHAs
_PATH = re.compile(r"[\w.-]+(?:/[\w.-]+)+")


@dataclass
class QueryScope:
    story_keys: list[str] = field(default_factory=list)
    shas: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)


def normalize_query(text: str) -> tuple[str, QueryScope]:
    scope = QueryScope(
        story_keys=extract_story_keys(text),
        shas=sorted(set(_SHA.findall(text))),
        paths=sorted(set(_PATH.findall(text))),
    )
    return " ".join(text.split()), scope


@dataclass
class Hit:
    chunk_id: str
    parent_entity_id: str
    match_type: str  # "semantic" or "keyword"
    rank: int


def rrf(*ranked_lists: list[str], k: int = RRF_K) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, chunk_id in enumerate(ranked, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return scores


def fuse_and_dedupe(
    semantic: list[str],
    keyword: list[str],
    parent_of: dict[str, str],
    top_n: int,
    code: list[str] | None = None,
    entity: list[str] | None = None,
    max_per_parent: int = MAX_PER_PARENT,
) -> list[tuple[str, float]]:
    """Returns (chunk_id, relevance in 0..1), highest first, at most `max_per_parent` chunks of one source item.

    One chunk per parent would drop the acceptance-criteria chunk of an issue whose description also matched, or a
    second function of the same file; a few per parent keep them while one item still cannot fill the prompt.
    """
    scores = rrf(semantic, keyword, code or [], entity or [])
    if not scores:
        return []
    taken: dict[str, int] = {}
    ordered: list[tuple[str, float]] = []
    for chunk_id, score in sorted(scores.items(), key=lambda kv: -kv[1]):
        parent = parent_of.get(chunk_id, chunk_id)
        if taken.get(parent, 0) < max_per_parent:
            taken[parent] = taken.get(parent, 0) + 1
            ordered.append((chunk_id, score))
    ordered = ordered[:top_n]
    top = ordered[0][1] if ordered else 1.0
    return [(cid, round(score / top, 4)) for cid, score in ordered]
