"""Voyage AI adapter: text embeddings over HTTP. Implements ports.models.Embedder."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from usep.embeddings import EmbeddingProfile, LocalHashEmbedder
from usep.http_retry import post_with_retry
from usep.ports.models import Embedder, EmbeddingInputError

REJECTED_INPUT = {
    400,
    413,
    422,
}  # not 429 (busy) or 5xx (down): those are retried later, never a reason to skip a chunk


class VoyageEmbedder:
    url = "https://api.voyageai.com/v1/embeddings"

    def __init__(
        self,
        api_key: str,
        profile: EmbeddingProfile,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sleep = sleep
        self.profile = profile
        self.client = client or httpx.Client(timeout=60)
        self.api_key = api_key

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), self.profile.batch_size):
            batch = texts[start : start + self.profile.batch_size]
            response = post_with_retry(
                self.client,
                self.url,
                sleep=self.sleep,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "input": batch,
                    "model": self.profile.model,
                    "output_dimension": self.profile.dimension,
                },
            )
            if (
                response.status_code in REJECTED_INPUT
            ):  # the input is the problem, not the service
                raise EmbeddingInputError(
                    f"embedding service rejected the input (HTTP {response.status_code})"
                )
            response.raise_for_status()
            rows = sorted(response.json()["data"], key=lambda r: r["index"])
            out.extend(r["embedding"] for r in rows)
        return out


def embedder_for(
    profile: EmbeddingProfile, voyage_api_key: str = "", openai_api_key: str = ""
) -> Embedder:
    """Picks the adapter for a profile's provider. The only place that knows the provider names."""
    if profile.provider == "local-hash":
        return LocalHashEmbedder(profile.dimension)
    if profile.provider == "voyage":
        return VoyageEmbedder(voyage_api_key, profile)
    if profile.provider == "openai":
        from usep.adapters.openai import OpenAIEmbedder

        return OpenAIEmbedder(openai_api_key, profile)
    raise ValueError(f"unknown embedding provider: {profile.provider}")
