"""Errors of the event contract and the event bus port."""
from __future__ import annotations


class EventError(Exception):
    """Base class for event contract and bus errors."""


class UnknownTopic(EventError):
    """The topic name does not match any topic in the contract catalogue."""


class UnknownSchemaVersion(EventError):
    """The event declares a schema version this process does not have. Upgrade the consumer first."""


class SchemaViolation(EventError):
    """The event does not match its schema. `errors` lists every problem with its JSON path."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors[:5]) + (f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""))
        self.errors = errors


class MessageTooLarge(EventError):
    """The encoded event is larger than the limit. Events carry references, not bodies (ADR-29)."""


class UnknownConsumer(EventError):
    """The consumer queue was never declared on this bus."""
