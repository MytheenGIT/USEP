"""Settings for the gateway and the model adapters it wires. Names start with USEP_ (development standards, section 4).

Database, object store, connector and credential-vault settings belong to their owners and are not read here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    session_secret: str
    embedding_provider: str  # "openai", "voyage" or "local-hash"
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
    openai_api_key: str = ""
    embedding_dimension: int = 512  # one value for chunks and questions; a change needs every chunk embedded again


# Model and dimension used when USEP_EMBEDDING_MODEL / USEP_EMBEDDING_DIMENSION are not set, by provider.
_EMBEDDING_DEFAULTS = {
    "openai": ("text-embedding-3-small", 512),
    "voyage": ("voyage-3", 1024),
    "local-hash": ("local-hash", 512),
}
# The largest size a known model returns; other models are checked only for a positive size.
_MAX_EMBEDDING_DIMENSION = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "voyage-3": 1024,
}


# The Anthropic API has a usable default model name. Bedrock model IDs depend on the approved endpoint (O-02), so for
# Bedrock there is no default: an unset USEP_LLM_MODEL stops the app at start instead of failing on the first question.
_DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"


def load_settings() -> Settings:
    provider = os.environ.get("USEP_LLM_PROVIDER", "anthropic")
    model = os.environ.get(
        "USEP_LLM_MODEL", _DEFAULT_ANTHROPIC_MODEL if provider == "anthropic" else ""
    )
    embedding_provider = os.environ.get("USEP_EMBEDDING_PROVIDER", "openai")
    if embedding_provider not in _EMBEDDING_DEFAULTS:
        raise ValueError(f"unknown USEP_EMBEDDING_PROVIDER: {embedding_provider}")
    embedding_model, embedding_dimension = _EMBEDDING_DEFAULTS[embedding_provider]
    embedding_model = os.environ.get("USEP_EMBEDDING_MODEL") or embedding_model
    embedding_dimension = int(
        os.environ.get("USEP_EMBEDDING_DIMENSION") or embedding_dimension
    )
    largest = _MAX_EMBEDDING_DIMENSION.get(embedding_model, embedding_dimension)
    if not 1 <= embedding_dimension <= largest:
        # every embedding would be rejected later, looking like bad input; stop at start instead
        raise ValueError(
            f"USEP_EMBEDDING_DIMENSION {embedding_dimension} is outside 1-{largest} for {embedding_model}"
        )
    return Settings(
        session_secret=os.environ.get("USEP_SESSION_SECRET", ""),
        embedding_provider=embedding_provider,
        voyage_api_key=os.environ.get("USEP_VOYAGE_API_KEY", ""),
        openai_api_key=os.environ.get("USEP_OPENAI_API_KEY", ""),
        default_embedding_model=embedding_model,
        embedding_dimension=embedding_dimension,
        llm_provider=provider,
        anthropic_api_key=os.environ.get("USEP_ANTHROPIC_API_KEY", ""),
        llm_model=model,
        llm_judge_model=os.environ.get("USEP_LLM_JUDGE_MODEL") or model,
        aws_region=os.environ.get("USEP_AWS_REGION") or None,
        cookie_secure=os.environ.get("USEP_COOKIE_SECURE", "true").strip().lower()
        != "false",
    )
