"""Publish and consume events through the contract: validate, encode, derive group and dedup ids.

Publisher side: `EventPublisher.publish(topic, body)` checks the body against the schema for the
version it declares, writes canonical JSON (sorted keys, UTF-8, no extra whitespace, as in LLD 3.6),
refuses a body over the size policy, and hands the bus an OutboundMessage whose group id keeps order
per key and whose deduplication id comes from the envelope (ADR-29, ADR-34).

Consumer side: `decode` re-checks the body against the schema of its declared version (a consumer
refuses a version it does not know), and `poll_once` runs a handler over one batch with ack on
success and nack on failure, so a poison message goes to the dead-letter queue after five receives.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from usep.events.catalog import Catalog
from usep.events.errors import EventError, MessageTooLarge, SchemaViolation
from usep.events.ports import Delivery, EventBus, OutboundMessage
from usep.events.schema import validate


def canonical_json(body: Mapping[str, Any]) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _check(catalog: Catalog, topic: str, body: Mapping[str, Any]):
    spec, _ = catalog.resolve(topic)
    version = body.get("schema_version")
    if not isinstance(version, str):
        raise SchemaViolation(["$: missing required field 'schema_version'"])
    errors = validate(body, catalog.schema(spec.id, version))
    if not errors and body.get("topic") != topic:
        errors.append(f"$.topic: {body.get('topic')!r} does not match the topic {topic!r}")
    if errors:
        raise SchemaViolation(errors)
    return spec, version


class EventPublisher:
    def __init__(self, bus: EventBus, catalog: Catalog, *, max_message_bytes: int | None = None) -> None:
        self._bus = bus
        self._catalog = catalog
        self._limit = max_message_bytes or catalog.limits.max_message_bytes

    def prepare(self, topic: str, body: Mapping[str, Any], traceparent: str | None = None) -> OutboundMessage:
        spec, version = _check(self._catalog, topic, body)
        text = canonical_json(body)
        size = len(text.encode("utf-8"))
        if size > self._limit:
            raise MessageTooLarge(f"{topic} event is {size} bytes; the limit is {self._limit}. Send a reference, not the body.")
        attributes = {"schema_version": version, "topic": topic}
        if traceparent:
            attributes["traceparent"] = traceparent     # W3C trace context travels as a message attribute
        return OutboundMessage(
            topic=topic, body=text,
            group_id=self._catalog.group_id(spec, body),
            dedup_id=self._catalog.dedup_id(spec, topic, body),
            attributes=attributes,
        )

    def publish(self, topic: str, body: Mapping[str, Any], *, traceparent: str | None = None) -> str:
        return self._bus.publish(self.prepare(topic, body, traceparent))


def decode(catalog: Catalog, delivery: Delivery) -> dict[str, Any]:
    """The validated body of a delivery. Raises SchemaViolation, UnknownSchemaVersion or UnknownTopic."""
    try:
        body = json.loads(delivery.body)
    except ValueError as exc:
        raise SchemaViolation([f"$: body is not JSON ({exc})"]) from exc
    if not isinstance(body, dict):
        raise SchemaViolation(["$: body must be a JSON object"])
    _check(catalog, delivery.topic or str(body.get("topic", "")), body)
    return body


@dataclass(slots=True)
class PollResult:
    handled: int = 0
    retried: int = 0    # the handler failed; the message will come back
    invalid: int = 0    # the message broke the contract; it will come back and then dead-letter


def poll_once(
    bus: EventBus,
    catalog: Catalog,
    consumer: str,
    handler: Callable[[str, dict[str, Any]], None],
    *,
    max_messages: int = 10,
    wait_seconds: float = 0.0,
    retry_delay_seconds: float = 0.0,
) -> PollResult:
    result = PollResult()
    for delivery in bus.receive(consumer, max_messages, wait_seconds):
        try:
            body = decode(catalog, delivery)
        except EventError:
            bus.nack(delivery, retry_delay_seconds)
            result.invalid += 1
            continue
        try:
            handler(delivery.topic, body)
        except Exception:   # a failing handler must not lose the message; the caller logs the cause
            bus.nack(delivery, retry_delay_seconds)
            result.retried += 1
            continue
        bus.ack(delivery)
        result.handled += 1
    return result
