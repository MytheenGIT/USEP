"""Amazon Bedrock adapter (ADR-022): the Converse API. Implements ports.models.LLM.

The model ID is taken from configuration only; there is no default, because the approved Bedrock endpoints
per data class are still an open item (O-02). A missing ID fails closed.
"""

from __future__ import annotations

from typing import Any

from usep.ports.models import IncompleteReply, max_tokens_for


class BedrockLLM:
    def __init__(
        self, model_id: str, region: str | None = None, client: Any = None
    ) -> None:
        if not model_id:
            raise ValueError("a Bedrock model ID is required (USEP_LLM_MODEL)")
        if client is None:
            import boto3  # type: ignore[import-untyped]  # no stubs; imported here so tests and offline use need no AWS client
            from botocore.config import Config  # type: ignore[import-untyped]

            # the reply is not streamed: wait long enough for the largest max_tokens_for cap (as the Anthropic adapter
            # does), and do not resend a generation that timed out, since each attempt is generated and billed again
            client = boto3.client(
                "bedrock-runtime",
                region_name=region,
                config=Config(
                    read_timeout=300,
                    connect_timeout=10,
                    retries={"mode": "standard", "total_max_attempts": 1},
                ),
            )
        self.model = model_id
        self.external = True  # treated as external until an in-network endpoint is approved (ADR-022, O-02)
        self.client = client

    def complete(self, prompt: str, purpose: str) -> str:
        response = self.client.converse(
            modelId=self.model,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": max_tokens_for(purpose)},
        )
        if response.get("stopReason") in ("max_tokens", "content_filtered"):
            raise IncompleteReply(f"{purpose}: stopReason {response['stopReason']}")
        return "".join(
            block.get("text", "") for block in response["output"]["message"]["content"]
        )
