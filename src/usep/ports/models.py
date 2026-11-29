"""Model ports: a language model, an embedder, and the helpers the chunker needs. No vendor code here."""

from __future__ import annotations

from typing import Protocol

from usep.code_model import ParsedSource

DEFAULT_MAX_TOKENS = (
    4096  # an answer or a judge reply, with room for the model's thinking first
)
MAX_TOKENS_BY_PURPOSE = {
    "claim_extraction": 8192
}  # up to 30 claims, each with a statement, a quote and terms


def max_tokens_for(purpose: str) -> int:
    """The longest reply an adapter allows for a call, by what the call is for."""
    return MAX_TOKENS_BY_PURPOSE.get(purpose, DEFAULT_MAX_TOKENS)


class IncompleteReply(Exception):
    """The model stopped before finishing (hit max_tokens) or refused. Adapters raise it instead of returning part."""


class LLM(Protocol):
    model: str
    external: bool  # the prompt leaves our network (a hosted API); chunks marked not for external models are never put in it

    def complete(self, prompt: str, purpose: str) -> str: ...


class EmbeddingInputError(Exception):
    """The embedding service rejected the input itself (too long, not valid), as opposed to being unreachable or busy.
    Adapters raise it for that case only; the worker may then set the chunk aside. Anything else must propagate.
    """


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Raises EmbeddingInputError when the service rejects the input; other failures raise their own errors."""
        ...


class SymbolExtractor(Protocol):
    """Definitions (functions, classes, methods) found in source code."""

    def symbols_in_source(self, path: str, source: str) -> list[str]: ...

    def extract_symbols(self, path: str, hunk: str) -> list[str]: ...

    def parse_source(self, path: str, source: str) -> ParsedSource | None:
        """Definitions with line ranges, or None when the language has no grammar."""
        ...


class HtmlSections(Protocol):
    """Splits a Confluence storage-format body into (heading, text lines) sections.

    The first section has an empty heading and holds the text before the first heading. A section's heading is the
    path of headings above it, joined with ' > ' ('Setup > Install'), so a nested section stands on its own. A table
    row is one line, its cells joined with ' | '. Raises ValueError for a body too large to read safely.
    """

    def sections(self, html: str) -> list[tuple[str, list[str]]]: ...
