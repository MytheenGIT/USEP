"""Code lane terms that need no parser: commit SHAs, code-looking query words, and diff hunks as source.

Symbols (definitions) come from a SymbolExtractor adapter (tree-sitter); the rest is plain text handling.
"""

from __future__ import annotations

import re

_SHA = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def diff_to_source(hunk: str) -> str:
    """Keep the new-file side of a diff hunk: added and context lines, without the +/space marker."""
    return "\n".join(line[1:] for line in hunk.splitlines() if line[:1] in ("+", " "))


def extract_refs(text: str) -> list[str]:
    return sorted(set(_SHA.findall(text)))


def query_terms(text: str) -> list[str]:
    """Identifiers that look like code: snake_case or camelCase. Plain words are left to the other lanes."""
    return sorted(
        {t for t in _IDENT.findall(text) if "_" in t or re.search(r"[a-z][A-Z]", t)}
    )


class NoSymbols:
    """Default extractor when no parser is configured: chunks still reach the keyword and vector lanes."""

    def symbols_in_source(self, path: str, source: str) -> list[str]:
        return []

    def extract_symbols(self, path: str, hunk: str) -> list[str]:
        return []

    def parse_source(self, path: str, source: str) -> None:
        return None
