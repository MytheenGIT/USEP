"""Caller-supplied restrictions on a search: source system, repository and story (Retrieval row, Q-001).

Hard filters come only from the caller. An empty field means no restriction. `repo_path` is the one repository
normaliser: the chunker stores it on a chunk and the query side compares with it, so both use the same form.
A story key on a chunk is the chunk's own issue key (a Jira chunk); keys found in merge request titles or commit
messages are not copied onto chunks, because linking them to stories is the link resolver's job.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlparse

SOURCES = ("jira", "confluence", "gitlab", "figma")
STORY_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_ALIASES = {
    "git": "gitlab"
}  # the ontology and the golden set say git; chunks store the connector name gitlab
MAX_VALUES = 20  # per field
MAX_VALUE_CHARS = 300
_REPO = re.compile(r"^[\w.\-/]{1,200}$")


@dataclass(frozen=True)
class SearchFilter:
    sources: tuple[str, ...] = ()  # chunk.source_type values
    repos: tuple[str, ...] = ()  # chunk.repo values, as repo_path writes them
    stories: tuple[str, ...] = ()  # chunk.story_keys values

    def is_empty(self) -> bool:
        return not (self.sources or self.repos or self.stories)

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "sources": list(self.sources),
            "repos": list(self.repos),
            "stories": list(self.stories),
        }


def repo_path(value: str) -> str:
    """group/repo from a repository URL or a bare path: 'https://host/group/repo.git' and 'group/repo' agree."""
    text = value.strip()
    path = (urlparse(text).path if "://" in text else text).strip("/")
    return path[:-4] if path.endswith(".git") else path


def extract_story_keys(text: str) -> list[str]:
    return sorted(set(STORY_KEY.findall(text)))


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def build_filter(
    sources: Iterable[str] = (),
    repos: Iterable[str] = (),
    stories: Iterable[str] = (),
) -> SearchFilter:
    """Validates what a caller sent. An unknown value is rejected, never ignored: a typo must not widen a search."""
    sources, repos, stories = (
        list(sources),
        list(repos),
        list(stories),
    )  # read once: a generator is used up
    if any(len(str(v)) > MAX_VALUE_CHARS for v in (*sources, *repos, *stories)):
        raise ValueError(f"a filter value is longer than {MAX_VALUE_CHARS} characters")
    cleaned_sources = _unique(
        _ALIASES.get(s, s) for s in (str(v).strip().lower() for v in sources)
    )
    cleaned_repos = _unique(repo_path(str(r)) for r in repos)
    cleaned_stories = _unique(str(s).strip() for s in stories)
    for name, values in (
        ("sources", cleaned_sources),
        ("repos", cleaned_repos),
        ("stories", cleaned_stories),
    ):
        if len(values) > MAX_VALUES:
            raise ValueError(f"at most {MAX_VALUES} {name}")
    for source in cleaned_sources:
        if source not in SOURCES:
            raise ValueError(
                f"unknown source {source[:40]!r}; expected one of {', '.join(SOURCES)}"
            )
    for repo in cleaned_repos:
        if not _REPO.match(repo):
            raise ValueError(f"not a repository path: {repo[:40]!r}")
    for story in cleaned_stories:
        if not STORY_KEY.fullmatch(story):
            raise ValueError(f"not a story key like PROJ-123: {story[:40]!r}")
    return SearchFilter(
        tuple(cleaned_sources), tuple(cleaned_repos), tuple(cleaned_stories)
    )
