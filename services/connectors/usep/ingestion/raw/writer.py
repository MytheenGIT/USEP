"""The raw payload writer: `write(source, source_object_id, raw_payload) -> WriteResult`.

Every object of a run is written as one JSON file, its payload encrypted (usep/ingestion/raw/envelope.py), under
``raw_data/<connector_id>/<connector_activity_id>/<run datetime>/<type>-<object>-<content hash>.json``. The caller
passes ``object_type``, ``scope_id`` and ``checkpoint`` in ``raw_payload["_usep"]``; they are stripped before the
payload is canonicalized and hashed, so a metadata-only change never changes the content hash.

Outcomes: WRITTEN, SKIPPED_UNCHANGED (the same object and content already in this run), QUARANTINED (restricted
personal data: nothing is stored, only the audit log records it) and FAILED (the caller must not move its cursor
past it). A document with a secret inside is stored; the normalize step masks it.
"""

from __future__ import annotations

import contextlib
import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog
from common.storage_paths import raw_data_key
from usep.core.clock import Clock
from usep.ingestion.domain.events import RawObjectPublished
from usep.ingestion.domain.raw_object import canonicalize, content_hash
from usep.ingestion.ports.audit import AuditEvent, AuditPort
from usep.ingestion.ports.event_bus import EventPublisherPort
from usep.ingestion.ports.key_store import KeyEncryptionPort
from usep.ingestion.ports.object_store import ObjectStorePort
from usep.ingestion.raw.envelope import seal
from usep.ingestion.raw.crypto import generate_data_key
from usep.sensitive.detector import detect as _default_detect
from usep.sensitive.detector import payload_text

SCHEMA_VERSION = "2.0"
STORED_SECRET = "Q-SECRET"  # stored encrypted with a secret inside; the sync keeps it out of reported results
_ENVELOPE_KEY = "_usep"
_ENVELOPE_REQUIRED_FIELDS = ("object_type", "scope_id", "checkpoint")

_EVENT_ID_NAMESPACE = uuid.UUID("3f4b8e2a-7d1c-4e9a-9c2b-5a6d8f1e0b3c")

logger = structlog.get_logger(__name__)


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


def _file_name(object_type: str, object_id: str, digest: str) -> str:
    id_hash = hashlib.sha256(object_id.encode("utf-8")).hexdigest()[:16]
    return f"{object_type}-{id_hash}-{digest}.json"


class RawPayloadWriter:
    def __init__(
        self,
        object_store: ObjectStorePort,
        key_store: KeyEncryptionPort,
        event_bus: EventPublisherPort,
        audit: AuditPort,
        clock: Clock,
        tenant_id: uuid.UUID,
        connector_activity_id: uuid.UUID,
        run_started_at: datetime,
        *,
        connector_id: uuid.UUID | None = None,
        detector: Any = _default_detect,
    ) -> None:
        self._object_store = object_store
        self._key_store = key_store
        self._event_bus = event_bus
        self._audit = audit
        self._clock = clock
        self._tenant_id = tenant_id
        self._activity_id = connector_activity_id
        self._run_started_at = run_started_at
        self._connector_id = connector_id
        self._detect: Any = detector
        self._seen: dict[tuple[str, str], str] = {}  # (object type, object id) -> content hash, within this run
        self.bytes_written = 0
        self.digests: list[str] = []  # the content hash of every object this run stored or found
        # (object key, source permissions) for every object this run stored or found already stored, for the normalize step.
        self.landed: list[tuple[str, dict[str, Any]]] = []

    def _connector_segment(self, source: str) -> str:
        return str(self._connector_id) if self._connector_id is not None else source

    def _key(self, source: str, object_type: str, object_id: str, digest: str) -> str:
        return raw_data_key(
            self._connector_segment(source), self._activity_id, self._run_started_at,
            _file_name(object_type, object_id, digest),
        )

    async def _audit_event(self, now: datetime, source: str, action: str, status: str, details: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):  # a broken audit sink must not hide the outcome of the write
            await self._audit.record(AuditEvent(source=source, action=action, status=status, at=now, details=details))

    async def write(self, source: str, source_object_id: str, raw_payload: dict[str, Any]) -> WriteResult:
        """Never raises for a content or storage failure (one object never fails the run); only EnvelopeError is raised,
        for a caller contract violation (`_usep` missing or incomplete)."""
        now = self._clock.now()
        try:
            stripped, envelope = _extract_envelope(raw_payload)
        except EnvelopeError:
            await self._audit_event(now, source, "object.rejected", "failed", {"object_id": source_object_id, "reason": "envelope"})
            raise
        try:
            return await self._write(now, source, source_object_id, envelope, stripped)
        except Exception as exc:  # noqa: BLE001 -- one object's failure never fails the run
            await self._audit_event(now, source, "object.failed", "failed",
                                    {"object_id": source_object_id, "exception_type": type(exc).__name__})
            return WriteResult(Outcome.FAILED, reason=type(exc).__name__)

    async def _write(
        self, now: datetime, source: str, object_id: str, envelope: dict[str, Any], raw_payload: dict[str, Any]
    ) -> WriteResult:
        object_type = envelope["object_type"]
        try:
            canonical = canonicalize(raw_payload)
        except (TypeError, ValueError):
            await self._quarantine(now, source, object_id, "Q-SCHEMA", {})
            return WriteResult(Outcome.QUARANTINED, reason="Q-SCHEMA")
        digest = content_hash(canonical)

        # Sensitive scan before any write. Restricted personal data is withheld and only logged; a secret is stored
        # encrypted and masked by the normalize step, so the object is kept and the hit is audited.
        detection = self._detect(payload_text(raw_payload))
        secret_reason = ""
        if detection.matched and "Q-PII" not in detection.counts:
            secret_reason = STORED_SECRET
            await self._audit_event(now, source, "object.secret_detected", "ok", {"object_id": object_id, "counts": detection.counts})
        elif detection.matched:
            await self._quarantine(now, source, object_id, "Q-PII", detection.counts)
            return WriteResult(Outcome.QUARANTINED, reason="Q-PII")

        if self._seen.get((object_type, object_id)) == digest:
            self.landed.append((self._key(source, object_type, object_id, digest), envelope.get("acl") or {}))
            return WriteResult(Outcome.SKIPPED_UNCHANGED, reason=secret_reason)

        key = self._key(source, object_type, object_id, digest)
        data_key = generate_data_key()
        wrapped_key, kek_id = await self._key_store.wrap(self._tenant_id, data_key)
        blob = seal(canonical, data_key, wrapped_key, kek_id, aad=key.encode("utf-8"))
        await self._object_store.put(key, blob)
        self.bytes_written += len(blob)
        self._seen[(object_type, object_id)] = digest
        self.digests.append(digest)
        self.landed.append((key, envelope.get("acl") or {}))

        event = RawObjectPublished(
            event_id=uuid.uuid5(_EVENT_ID_NAMESPACE, f"{self._tenant_id}:{source}:{object_type}:{object_id}:{digest}"),
            schema_version=SCHEMA_VERSION,
            tenant_id=self._tenant_id,
            source=source,
            scope_id=envelope["scope_id"],
            object_type=object_type,
            object_id=object_id,
            object_key=key,
            content_hash=digest,
            connector_activity_id=self._activity_id,
            checkpoint=envelope["checkpoint"],
            source_version=envelope.get("source_version"),
            extracted_at=envelope.get("extracted_at"),
            source_acl=envelope.get("acl") or {},
        )
        await self._event_bus.publish_raw(event)
        await self._audit_event(now, source, "object.imported", "ok", {"object_id": object_id, "content_hash": digest})
        return WriteResult(Outcome.WRITTEN, object_key=key, reason=secret_reason)

    async def _quarantine(self, now: datetime, source: str, object_id: str, reason_code: str, counts: dict[str, int]) -> None:
        """Quarantined objects are logged, never stored (the audit log holds the record)."""
        logger.warning("object.quarantined", source=source, object_id=object_id, reason=reason_code)
        await self._audit_event(now, source, "object.quarantined", reason_code, {"object_id": object_id, "counts": counts})
