"""Settings for the gateway and the model adapters it wires. Names start with USEP_ (development standards, section 4).

Database, object store, connector and credential-vault settings belong to their owners and are not read here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    session_secret: str
    embedding_provider: str  # "voyage" or "local-hash"
    voyage_api_key: str
    default_embedding_model: str
    llm_provider: str  # "anthropic", "bedrock" or "none"
    anthropic_api_key: str
    llm_model: str  # answers: the main model
    llm_judge_model: str  # claim checks: defaults to the main model; set a cheaper one only after measuring misses
    aws_region: (
        str | None
    )  # Bedrock; the credentials come from the standard AWS provider chain
    cookie_secure: bool = True  # the session cookie is sent over HTTPS only; USEP_COOKIE_SECURE=false for local HTTP


# The Anthropic API has a usable default model name. Bedrock model IDs depend on the approved endpoint (O-02), so for
# Bedrock there is no default: an unset USEP_LLM_MODEL stops the app at start instead of failing on the first question.
_DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"


def load_settings() -> Settings:
    provider = os.environ.get("USEP_LLM_PROVIDER", "anthropic")
    model = os.environ.get(
        "USEP_LLM_MODEL", _DEFAULT_ANTHROPIC_MODEL if provider == "anthropic" else ""
    )
    return Settings(
        session_secret=os.environ.get("USEP_SESSION_SECRET", ""),
        embedding_provider=os.environ.get("USEP_EMBEDDING_PROVIDER", "voyage"),
        voyage_api_key=os.environ.get("USEP_VOYAGE_API_KEY", ""),
        default_embedding_model=os.environ.get("USEP_EMBEDDING_MODEL", "voyage-3"),
        llm_provider=provider,
        anthropic_api_key=os.environ.get("USEP_ANTHROPIC_API_KEY", ""),
        llm_model=model,
        llm_judge_model=os.environ.get("USEP_LLM_JUDGE_MODEL") or model,
        aws_region=os.environ.get("USEP_AWS_REGION") or None,
        cookie_secure=os.environ.get("USEP_COOKIE_SECURE", "true").strip().lower()
        != "false",
    )
