"""Embedding profiles (spec section 4.1).

Profiles coexist. Each profile has its own table, because dimensions differ.
Switching profile never overwrites existing vectors.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable
from dataclasses import dataclass

from usep.ports.models import Embedder


@dataclass(frozen=True)
class EmbeddingProfile:
    profile_id: str  # hex, used in the table name
    provider: str  # "openai", "voyage" or "local-hash"
    model: str
    dimension: int
    normalize: bool = True
    batch_size: int = 64
    active: bool = False
    # text is sent outside our network (a hosted API); false for an in-process or in-network model
    external: bool = True


def new_profile_id(provider: str, model: str, dimension: int) -> str:
    return hashlib.sha256(f"{provider}|{model}|{dimension}".encode()).hexdigest()[:12]


class LocalHashEmbedder:
    """Deterministic offline embedder for tests and local dev. Not semantic; do not use for quality tests."""

    def __init__(self, dimension: int) -> None:
        self.dimension = dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        for token in re.findall(r"\w+", text.lower()):
            h = int(hashlib.md5(token.encode()).hexdigest(), 16)
            vec[h % self.dimension] += 1.0 if (h >> 1) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


def embedder_from(
    factory: Callable[[EmbeddingProfile], Embedder] | None, profile: EmbeddingProfile
) -> Embedder:
    """The embedder for a profile, from a factory the composition root supplies. Fails closed when there is none."""
    if factory is None:
        raise RuntimeError("no embedder configured")
    return factory(profile)
