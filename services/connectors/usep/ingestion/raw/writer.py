"""The raw payload writer: `write(source, source_object_id, raw_payload) -> WriteResult`.

The three-argument signature has no room for `object_type`, `scope_id`, or
`checkpoint`, which the write algorithm needs (object-key format, the published
event). The caller passes them in `raw_payload["_usep"]`:
`{"object_type": str, "scope_id": str, "checkpoint": str}`, plus optional `source_version`,
`extracted_at` and `acl` (the source's permission attributes), which go on the published event
and not into the stored object. This key is stripped
before canonicalizing/hashing, so a metadata-only change never bumps the content
hash. `tenant_id` and `connector_activity_id` are bound at construction, not passed per call.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

from usep.core.clock import Clock
from usep.ingestion.domain.events import QuarantineRecord, RawObjectPublished
from usep.ingestion.domain.raw_object import canonicalize, content_hash, index_key, raw_data_key
from usep.ingestion.normalize.redact import mask_payload
from usep.ingestion.ports.audit import AuditEvent, AuditPort
from usep.ingestion.ports.event_bus import EventPublisherPort
from usep.ingestion.ports.key_store import KeyEncryptionPort
from usep.ingestion.ports.object_store import ObjectStorePort
from usep.ingestion.ports.quarantine import QuarantinePort
from usep.ingestion.raw.sealed import seal
from usep.sensitive.detector import detect as _default_detect
from usep.sensitive.detector import payload_text
from usep.sensitive.result import DetectionResult

SCHEMA_VERSION = "1.0"
STORED_SECRET = "Q-SECRET"  # stored encrypted with a secret inside; the sync keeps it out of reported results
_ENVELOPE_KEY = "_usep"
_ENVELOPE_REQUIRED_FIELDS = ("object_type", "scope_id", "checkpoint")

_EVENT_ID_NAMESPACE = uuid.UUID("3f4b8e2a-7d1c-4e9a-9c2b-5a6d8f1e0b3c")

logger = structlog.get_logger(__name__)


def _derive_event_id(
    tenant_id: uuid.UUID, source: str, object_type: str, object_id: str, digest: str
) -> uuid.UUID:
    """Deterministic from the object's natural key, so a retried publish after an
    ack was lost reuses the same `event_id` rather than minting a new one."""
    return uuid.uuid5(_EVENT_ID_NAMESPACE, f"{tenant_id}:{source}:{object_type}:{object_id}:{digest}")


class EnvelopeError(ValueError):
    """Raised when `raw_payload["_usep"]` is missing or incomplete."""


def _extract_envelope(raw_payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    envelope = raw_payload.get(_ENVELOPE_KEY)
    if not isinstance(envelope, dict):
        raise EnvelopeError(f"raw_payload is missing the {_ENVELOPE_KEY!r} envelope")
    missing = [f for f in _ENVELOPE_REQUIRED_FIELDS if not envelope.get(f)]
    if missing:
        raise EnvelopeError(f"{_ENVELOPE_KEY!r} envelope is missing required field(s): {missing}")
    stripped = {k: v for k, v in raw_payload.items() if k != _ENVELOPE_KEY}
    return stripped, envelope


class Outcome:
    WRITTEN = "written"
    SKIPPED_UNCHANGED = "skipped_unchanged"
    QUARANTINED = "quarantined"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class WriteResult:
    outcome: str
    object_key: str | None = None
    reason: str = ""


class RawPayloadWriter:
    def __init__(
        self,
        object_store: ObjectStorePort,
        key_store: KeyEncryptionPort,
        event_bus: EventPublisherPort,
        quarantine: QuarantinePort,
        audit: AuditPort,
        clock: Clock,
        tenant_id: uuid.UUID,
        connector_activity_id: uuid.UUID,
        detector: Callable[[str], DetectionResult] = _default_detect,
        connector_row_id: int | None = None,
        activity_row_id: int | None = None,
    ) -> None:
        self._object_store = object_store
        self._key_store = key_store
        self._event_bus = event_bus
        self._quarantine = quarantine
        self._audit = audit
        self._clock = clock
        self._tenant_id = tenant_id
        self._connector_activity_id = connector_activity_id
        self._detect = detector
        # Data goes to raw_data/<tenant>/<connector>/<activity>/<run stamp>/<object id>.json. The connector is "none"
        # outside the console (no connector row), and the activity falls back to this run's own id.
        self._connector_row_id = connector_row_id
        self._activity_row_id = activity_row_id
        self._stamp = f"{int(clock.now().timestamp() * 1000):012x}"  # run start, hex milliseconds: sorts by time
        self._keys_this_run: set[str] = set()
        # shortcut: a per-run total for connector_activity_size/hash_key (db/connector_registry.py), not a
        # per-object breakdown; upgrade when that table needs the real figures.
        self.bytes_written = 0
        # (object key, source permissions) for every object this run stored or found already stored, for the normalize step.
        self.landed: list[tuple[str, dict[str, Any]]] = []

    async def write(self, source: str, source_object_id: str, raw_payload: dict[str, Any]) -> WriteResult:
        """Returns a `WriteResult` (written, skipped_unchanged, quarantined or failed);
        never raises for a content- or storage-level failure (one object's failure
        never fails the run) — only `EnvelopeError` is raised, for a caller
        contract violation (`_usep` missing/incomplete), not a data-quality one.
        The caller must treat `failed` as unresolved and not move its cursor past it
        (LLD Table 1: checkpoint only after publish is acknowledged).
        """
        now = self._clock.now()
        try:
            stripped, envelope = _extract_envelope(raw_payload)
        except EnvelopeError:
            await self._audit.record(
                AuditEvent(
                    source=source,
                    action="object.rejected",
                    status="failed",
                    at=now,
                    details={"object_id": source_object_id, "reason": "envelope"},
                )
            )
            raise

        try:
            result = await self._write(
                now=now,
                source=source,
                object_id=source_object_id,
                object_type=envelope["object_type"],
                scope_id=envelope["scope_id"],
                checkpoint=envelope["checkpoint"],
                raw_payload=stripped,
                envelope=envelope,
            )
        except Exception as exc:  # noqa: BLE001 - one object's failure never fails the run
            with contextlib.suppress(Exception):  # a broken audit sink must not hide the failure itself
                await self._audit.record(
                    AuditEvent(
                        source=source,
                        action="object.failed",
                        status="failed",
                        at=now,
                        details={"object_id": source_object_id, "exception_type": type(exc).__name__},
                    )
                )
            return WriteResult(Outcome.FAILED, reason=type(exc).__name__)

        return result

    async def _write(
        self,
        *,
        now: Any,
        source: str,
        object_id: str,
        object_type: str,
        scope_id: str,
        checkpoint: str,
        raw_payload: dict[str, Any],
        envelope: dict[str, Any],
    ) -> WriteResult:
        tenant_id = self._tenant_id
        connector_activity_id = self._connector_activity_id

        # Steps 1-2: canonicalize, hash.
        try:
            canonical = canonicalize(raw_payload)
        except (TypeError, ValueError):
            await self._quarantine.quarantine(
                tenant_id,
                source,
                scope_id,
                object_type,
                object_id,
                QuarantineRecord(reason_code="Q-SCHEMA", detector_counts={}),
            )
            await self._audit.record(
                AuditEvent(
                    source=source,
                    action="object.quarantined",
                    status="Q-SCHEMA",
                    at=now,
                    details={"object_id": object_id},
                )
            )
            return WriteResult(Outcome.QUARANTINED, reason="Q-SCHEMA")
        digest = content_hash(canonical)
        self.bytes_written += len(canonical)

        # Step 3: sensitive scan before any write or publish. Personal data (card, Aadhaar, PAN, SSN) is masked before
        # the object is stored, so it is never written, not even encrypted; the rest of the object, code included, is
        # kept. A secret alone is stored encrypted, as before, and the normalize step masks it in the readable copy.
        detection = self._detect(payload_text(raw_payload))
        secret_reason = ""
        if "Q-PII" in detection.counts:
            masked_counts: Counter[str] = Counter()
            raw_payload = mask_payload(raw_payload, masked_counts)
            canonical = canonicalize(raw_payload)
            digest = content_hash(canonical)
            await self._audit.record(
                AuditEvent(
                    source=source,
                    action="object.redacted",
                    status="ok",
                    at=now,
                    details={"object_id": object_id, "counts": dict(masked_counts)},
                )
            )
        elif detection.matched:
            secret_reason = STORED_SECRET
            await self._audit.record(
                AuditEvent(
                    source=source,
                    action="object.secret_detected",
                    status="ok",
                    at=now,
                    details={"object_id": object_id, "counts": detection.counts},
                )
            )

        # Step 4: the key is derived from the content hash, so an existing key already holds these exact bytes.
        # Such an object is not written again, but its event is still published: the store keeps no publish
        # record, and a crash between the write and the publish must not lose the event.
        index = index_key(tenant_id, source, scope_id, object_type, object_id, digest)
        already_stored = await self._object_store.exists(index)
        if already_stored:
            key = json.loads(await self._object_store.get(index))["object_key"]  # where the earlier copy is
        else:
            key = self._new_data_key(object_id)
            # Step 5: write the object. Encrypted under a fresh data key only when a secret was found.
            # Clean objects are stored as plain canonical JSON. An object with a secret inside stays encrypted, so the
            # secret is not readable in the store (the normalize step masks it in the readable copy).
            stored = await seal(canonical, key, tenant_id, self._key_store) if secret_reason else canonical
            await self._object_store.put(key, stored)
            await self._object_store.put(index, json.dumps({"object_key": key}).encode())

        # Step 6: publish the reference-only event once per object. A marker object (published/<event_id>) is written
        # after the publish, so an unchanged object is not announced again on every run. A crash between the publish
        # and the marker only repeats the event, with the same event_id (consumers dedupe on it).
        event_id = _derive_event_id(tenant_id, source, object_type, object_id, digest)
        marker = f"published/{event_id}"
        if not (already_stored and await self._object_store.exists(marker)):
            event = RawObjectPublished(
                event_id=event_id,
                schema_version=SCHEMA_VERSION,
                tenant_id=tenant_id,
                source=source,
                scope_id=scope_id,
                object_type=object_type,
                object_id=object_id,
                object_key=key,
                content_hash=digest,
                connector_activity_id=connector_activity_id,
                checkpoint=checkpoint,
                source_version=envelope.get("source_version"),
                extracted_at=envelope.get("extracted_at"),
                source_acl=envelope.get("acl") or {},
            )
            await self._event_bus.publish_raw(event)
            await self._object_store.put(marker, b"")
        self.landed.append((key, envelope.get("acl") or {}))

        # Step 7: audit the import.
        if already_stored:
            await self._audit.record(
                AuditEvent(
                    source=source,
                    action="object.skipped_unchanged",
                    status="ok",
                    at=now,
                    details={"object_id": object_id},
                )
            )
            return WriteResult(Outcome.SKIPPED_UNCHANGED, object_key=key, reason=secret_reason)
        await self._audit.record(
            AuditEvent(
                source=source,
                action="object.imported",
                status="ok",
                at=now,
                details={"object_id": object_id, "content_hash": digest},
            )
        )
        return WriteResult(Outcome.WRITTEN, object_key=key, reason=secret_reason)

    def _new_data_key(self, object_id: str) -> str:
        """This run's key for an object. Two objects of one run that map to the same name get -2, -3 ... so neither
        overwrites the other."""
        base = raw_data_key(
            self._tenant_id, self._connector_row_id or "none", self._activity_row_id or self._connector_activity_id,
            self._stamp, object_id,
        )
        key, n = base, 1
        while key in self._keys_this_run:
            n += 1
            key = base.removesuffix(".json") + f"-{n}.json"
        self._keys_this_run.add(key)
        return key
