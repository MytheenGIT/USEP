"""Ontology releases on the event bus (LLD v0.3 L-26; HLD 4.4: events include ontology releases).

A release event carries the versions in force and a digest, never definitions. A consumer reloads the pinned version from its
own checkout or the registry and switches only when its load gives the same digest; a release it cannot load or verify is
refused and the current ontology stays (fail closed, ADR-14). A run that started under the old bundle keeps it (CC-18).
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

from usep.core.clock import Clock
from usep.core.errors import ConfigError
from usep.core.ids import uuid7
from usep.events.catalog import Catalog
from usep.events.codec import EventPublisher, poll_once
from usep.events.ports import EventBus
from usep.ontology.bundle import OntologyBundle

log = logging.getLogger("usep.ontology")
TOPIC = "ontology.release"


def release_body(bundle: OntologyBundle, tenant_id: str, clock: Clock) -> dict[str, Any]:
    """The event body for the bundle in force: versions and the digest, nothing else."""
    pins = bundle.pins
    return {"event_id": uuid7(), "schema_version": "1.0", "topic": TOPIC, "tenant_id": tenant_id, "emitted_at": clock.iso(),
            "core_version": pins.core_version,
            "packs": [{"id": p.id, "level": p.level, "version": p.version} for p in pins.packs], "digest": pins.digest}


def publish_release(publisher: EventPublisher, bundle: OntologyBundle, tenant_id: str, clock: Clock) -> str:
    """One event per release, ordered per tenant (the key is `tenant_id`; the digest deduplicates a retry)."""
    return publisher.publish(TOPIC, release_body(bundle, tenant_id, clock))


class OntologyConfigCache:
    """A consumer's current ontology. It changes only to a bundle whose digest matches the release event.

    `load` takes the pins of the event (`<pack id>@<version>` strings) and returns an `OntologyBundle`; it may raise
    `ConfigError` (a pack missing, wrong version, unsigned, reference-only): the release is then refused."""

    def __init__(self, tenant_id: str, consumer: str, load: Callable[[list[str]], OntologyBundle],
                 initial: OntologyBundle | None = None) -> None:
        self.tenant_id, self.consumer, self._load = tenant_id, consumer, load
        self.current = initial
        self.last_error: str | None = None

    def refresh(self, bus: EventBus, catalog: Catalog, max_messages: int = 10) -> bool:
        """Apply what is waiting. True if the ontology changed."""
        changed = False

        def handle(topic: str, body: Mapping[str, Any]) -> None:
            nonlocal changed
            if body["tenant_id"] != self.tenant_id:
                return                                                       # another tenant's pins (ADR-10)
            if self.current is not None and body["digest"] == self.current.pins.digest:
                return                                                       # already in force
            pins = [f"{p['id']}@{p['version']}" for p in body["packs"]]
            try:
                bundle = self._load(pins)
            except ConfigError as exc:
                self.last_error = f"release {body['digest'][:12]} refused: {exc}"
                log.warning("ontology release refused: %s", exc)
                return                                                       # fail closed: keep what is in force
            if bundle.pins.digest != body["digest"]:
                self.last_error = f"release {body['digest'][:12]}: the local digest differs, keeping the current ontology"
                log.warning("ontology release digest mismatch")
                return
            self.current, self.last_error, changed = bundle, None, True

        poll_once(bus, catalog, self.consumer, handle, max_messages=max_messages)
        return changed
