"""Event bus port (config/connections.yaml: event_bus; ADR-29 point 1, Proposed).

Domain code talks to the bus through this contract only. The AWS pilot adapter is SNS FIFO topics
fanned out to one SQS FIFO queue per consumer; a Kafka adapter must stay buildable for on-premises
and other clouds. The contract is delivery, not storage: the bus is not a log of record, and replay
comes from the metadata store, the outbox and the evidence store (ADR-29 point 5).

Semantics every adapter must give (tests/contract/event_bus_contract.py):
  - Order per group: messages with the same group id reach a consumer in publish order, and while
    one is in flight (received, not yet acked) no later message of that group is delivered.
  - At least once: a message not acked comes back; consumers must be idempotent (the fabric writer
    is, by source_version).
  - Duplicate publish drop: the same deduplication id inside the dedup window is delivered once.
  - Dead letter: a message received five times without an ack goes to the consumer's dead-letter queue.
  - Fan-out: every consumer declared on a topic gets its own copy.
  - Size: a body above the adapter limit is refused, never truncated.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Protocol

MAX_RECEIVE_COUNT = 6   # LLD 2.1: dead letter after 5 retries = 6 deliveries (first delivery plus 5 retries)


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    topic: str                       # logical name, for example raw.git
    body: str                        # canonical JSON text
    group_id: str                    # per-key order (LLD 3.5 key)
    dedup_id: str                    # FIFO deduplication id from the envelope (ADR-34)
    attributes: Mapping[str, str] = field(default_factory=dict)   # schema_version, topic, traceparent


@dataclass(frozen=True, slots=True)
class Delivery:
    consumer: str
    message_id: str
    topic: str
    body: str
    group_id: str
    receive_count: int
    receipt: str
    attributes: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class QueueDepth:
    """Feeds the queue age and dead-letter alerts (ADR-29; C-17)."""

    visible: int
    in_flight: int
    dead_letter: int


class EventBus(Protocol):
    def declare(self, consumer: str, topic: str) -> None:
        """Make `consumer` receive every message published to `topic`. Idempotent. Memory adapter:
        creates the queue. SQS adapter: finds the queue the platform code built and refuses if it is missing."""
        ...

    def publish(self, message: OutboundMessage) -> str:
        """Return the message id once the bus has accepted the message (durable). Raises MessageTooLarge."""
        ...

    def receive(self, consumer: str, max_messages: int = 10, wait_seconds: float = 0.0) -> list[Delivery]: ...

    def ack(self, delivery: Delivery) -> None:
        """Done: remove the message."""
        ...

    def nack(self, delivery: Delivery, delay_seconds: float = 0.0) -> None:
        """Failed: make the message visible again after the delay. It counts toward the five receives."""
        ...

    def dead_letters(self, consumer: str, max_messages: int = 10) -> list[Delivery]:
        """Messages that ran out of receives. For operators and tests; they stay in the dead-letter queue."""
        ...

    def depth(self, consumer: str) -> QueueDepth: ...
