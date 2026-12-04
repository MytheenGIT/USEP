"""Errors shared across services."""
from __future__ import annotations


class ConfigError(Exception):
    """A required config key is missing or an adapter reference cannot be loaded."""


class AuditUnavailable(Exception):
    """The audit record could not be written to every location. "No audit, no action" (LLD 8.3, ADR-13): the
    caller must not carry out the step the record was for."""


class PermanentSourceError(Exception):
    """Source refused access (401, 403 without a rate limit) or returned something unusable.
    Retrying will not help; the connector stops and the owner is alerted."""


class TransientSourceError(Exception):
    """Source returned HTTP 429 or 5xx (LLD 4.3). The runner backs off and retries."""

    def __init__(self, message: str = "transient source error", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
