"""Anthropic adapter: the Messages API over HTTP. Implements ports.models.LLM. The model name comes from config."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from usep.http_retry import post_with_retry
from usep.ports.models import IncompleteReply, max_tokens_for


class AnthropicLLM:
    url = "https://api.anthropic.com/v1/messages"

    def __init__(
        self,
        api_key: str,
        model: str,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sleep = sleep
        self.model = model
        self.external = True  # the prompt goes to a hosted API
        self.api_key = api_key
        # long enough for a full reply at the largest max_tokens_for cap, since the call is not streamed
        self.client = client or httpx.Client(timeout=httpx.Timeout(300, connect=10))

    def complete(self, prompt: str, purpose: str) -> str:
        response = post_with_retry(
            self.client,
            self.url,
            sleep=self.sleep,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": max_tokens_for(purpose),
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        response.raise_for_status()
        body = response.json()
        if body.get("stop_reason") in ("max_tokens", "refusal"):
            raise IncompleteReply(f"{purpose}: stop_reason {body['stop_reason']}")
        return "".join(block.get("text", "") for block in body.get("content", []))
