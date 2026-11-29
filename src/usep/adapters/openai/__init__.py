"""OpenAI adapter: text embeddings over HTTP (text-embedding-3-*). Implements ports.models.Embedder.

The same model and dimension embed both the chunks and the questions (one active profile), so their vectors compare.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from usep.embeddings import EmbeddingProfile
from usep.http_retry import post_with_retry
from usep.ports.models import EmbeddingInputError

REJECTED_INPUT = {
    400,
    413,
    422,
}  # not 429 (busy) or 5xx (down): those are retried later, never a reason to skip a chunk

# text-embedding-3 takes at most 8,191 tokens per input and 300,000 per request. Tokens are estimated at 2 characters
# each, which is safe for code, JSON and English. shortcut: text in scripts with fewer characters per token (CJK) can
# still pass 8,191 in a long chunk; count with the model's tokenizer if such content is indexed.
MAX_INPUT_CHARS = (
    14_000  # longer inputs are cut: the vector stands for their first 14,000 characters
)
MAX_REQUEST_CHARS = 500_000  # about 250,000 tokens per request


def _batches(texts: list[str], max_count: int) -> list[list[str]]:
    batches: list[list[str]] = []
    size = 0
    for text in texts:
        if (
            not batches
            or len(batches[-1]) >= max_count
            or size + len(text) > MAX_REQUEST_CHARS
        ):
            batches.append([])
            size = 0
        batches[-1].append(text)
        size += len(text)
    return batches


class OpenAIEmbedder:
    url = "https://api.openai.com/v1/embeddings"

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
        cut = [text[:MAX_INPUT_CHARS] for text in texts]
        for batch in _batches(cut, self.profile.batch_size):
            response = post_with_retry(
                self.client,
                self.url,
                sleep=self.sleep,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "input": batch,
                    "model": self.profile.model,
                    "dimensions": self.profile.dimension,  # text-embedding-3 models shorten to this size
                    "encoding_format": "float",
                },
            )
            if response.status_code in REJECTED_INPUT:
                raise EmbeddingInputError(
                    f"embedding service rejected the input (HTTP {response.status_code})"
                )
            response.raise_for_status()
            rows = sorted(response.json()["data"], key=lambda r: r["index"])
            out.extend(r["embedding"] for r in rows)
        return out
