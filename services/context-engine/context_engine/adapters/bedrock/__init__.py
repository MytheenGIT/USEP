"""Amazon Bedrock adapter (ADR-022): the Converse API. Implements ports.models.LLM.

The model ID is taken from configuration only; there is no default, because the approved Bedrock endpoints
per data class are still an open item (O-02). A missing ID fails closed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from usep.ports.models import IncompleteReply, max_tokens_for

RETRY_CODES = {"ThrottlingException", "ServiceUnavailableException"}
RETRY_ERRORS = {
    "EndpointConnectionError",
    "ConnectTimeoutError",
}  # botocore errors raised before the request reached the model
THROTTLE_WAITS = (1.0, 2.0, 4.0)  # seconds before each retry of a refused request


class BedrockLLM:
    def __init__(
        self,
        model_id: str,
        region: str | None = None,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sleep = sleep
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
        for attempt in range(len(THROTTLE_WAITS) + 1):
            try:
                response = self.client.converse(
                    modelId=self.model,
                    messages=[{"role": "user", "content": [{"text": prompt}]}],
                    inferenceConfig={"maxTokens": max_tokens_for(purpose)},
                )
                break
            except Exception as error:
                # a refused request (busy) or one that never connected is retried here, since the client itself makes
                # one attempt only; nothing was generated, so nothing is billed twice. A read timeout is not retried.
                code = (
                    (getattr(error, "response", None) or {})
                    .get("Error", {})
                    .get("Code")
                )
                retry = code in RETRY_CODES or type(error).__name__ in RETRY_ERRORS
                if not retry or attempt == len(THROTTLE_WAITS):
                    raise
                self.sleep(THROTTLE_WAITS[attempt])
        if response.get("stopReason") in ("max_tokens", "content_filtered"):
            raise IncompleteReply(f"{purpose}: stopReason {response['stopReason']}")
        return "".join(
            block.get("text", "") for block in response["output"]["message"]["content"]
        )
