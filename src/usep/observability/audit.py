"""The audit chain: hashed records, a writer, a guard that blocks unaudited actions, and replay (USEP_Observability 6.2, 12; LLD 8.3; OB-10).

Each record carries the hash of the one before it, so a removed or edited record breaks the chain.
Writes for one tenant are serialised, so the chain has one head (OI-91). The application role has no
UPDATE or DELETE on the store; this module does not enforce that, the store adapter must.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from usep.core.clock import Clock
from usep.core.ids import new_id
from usep.ingestion.ports.audit import AuditEvent
from usep.ingestion.sensitive.detector import detect
from usep.observability.metrics import Metrics, default

GENESIS_HASH = "0" * 64
SCHEMA_VERSION = "1"
logger = logging.getLogger(__name__)
_catalogue: Metrics | None = None
_KEY = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")


def _count(name: str, **labels: str) -> None:
    """Count one audit event. Telemetry must never change the record, so a failed metric is only logged."""
    global _catalogue  # noqa: PLW0603 - one catalogue per process
    try:
        if _catalogue is None:
            _catalogue = default()
        _catalogue.add(name, 1, **labels)
    except Exception:  # noqa: BLE001 - see above
        logger.warning("withheld metric skipped")


_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:@/+=-]{1,128}$")  # status values and reason codes
_MAX_TEXT = 256
_MAX_WORDS = 8  # heuristic: prose has more words; the detector is the real guard
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class AuditPhase(StrEnum):
    """Whether a record is written before a commit-class action, after it, or on its own."""

    INTENT = "intent"
    RESULT = "result"
    EVENT = "event"


class RecordStatus(StrEnum):
    """The outcome a record reports."""

    PENDING = "pending"
    OK = "ok"
    FAILED = "failed"


class AuditChainBrokenError(Exception):
    """The chain does not verify: a record is missing, reordered, or its hash does not match."""


class AuditWriteError(Exception):
    """An audit record could not be written. The action it guards must not run (OB-10)."""


class ResultNotRecordedError(AuditWriteError):
    """The action ran and succeeded, but its result record could not be written.

    Carries the action's result so the caller does not run the action again.
    """

    def __init__(self, result: object) -> None:
        """Keep the action's result on the error."""
        super().__init__("action ran but its result record could not be written")
        self.result = result


@dataclass(frozen=True, slots=True)
class ChainRecord:
    """One audit record in the chain."""

    audit_id: UUID
    tenant_id: UUID
    at: datetime
    actor: str
    component: str
    action: str
    phase: str
    status: str
    version: str
    chain_seq: int
    prev_hash: str
    record_hash: str
    run_id: UUID | None = None
    trace_id: str | None = None
    evidence_ref: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)


class AuditStorePort(Protocol):
    """Where audit records live. One store per location (primary and secondary)."""

    async def last(self, tenant_id: UUID) -> ChainRecord | None:
        """Return the newest record of the tenant's chain, or None for an empty chain."""
        ...

    async def append(self, record: ChainRecord) -> None:
        """Write `record`. Must fail if a record with the same `chain_seq` already exists."""
        ...

    async def list_for_tenant(self, tenant_id: UUID) -> list[ChainRecord]:
        """Return every record of the tenant's chain, in any order."""
        ...


def _integral_as_int(value: Any) -> Any:
    """Read a whole-number float as the integer Postgres returns for it, so the hash survives the round trip.

    jsonb stores `1e16` as numeric 10000000000000000 and reads it back as an int, which hashes differently.
    """
    # Only exponent-form floats (1e+16) change: a plain 2.0 stays "2.0" through jsonb, so it is left alone.
    if isinstance(value, float) and value.is_integer() and "e" in repr(value):
        return int(Decimal(repr(value)))
    if isinstance(value, dict):
        return {k: _integral_as_int(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_integral_as_int(v) for v in value]
    return value


def canonical_bytes(record: ChainRecord) -> bytes:
    """The fields that the hash covers, as canonical JSON. `record_hash` itself is excluded."""
    payload = {
        "audit_id": str(record.audit_id),
        "tenant_id": str(record.tenant_id),
        "at": record.at.astimezone(UTC).isoformat(timespec="microseconds"),
        "actor": record.actor,
        "component": record.component,
        "action": record.action,
        "phase": record.phase,
        "status": record.status,
        "version": record.version,
        "chain_seq": record.chain_seq,
        "prev_hash": record.prev_hash,
        "run_id": str(record.run_id) if record.run_id else None,
        "trace_id": record.trace_id,
        "evidence_ref": record.evidence_ref,
        "details": _integral_as_int(dict(record.details)),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def hash_record(record: ChainRecord) -> str:
    """SHA-256 over the previous hash and the record's canonical fields."""
    digest = hashlib.sha256()
    digest.update(record.prev_hash.encode("ascii"))
    digest.update(canonical_bytes(record))
    return digest.hexdigest()


def check_details(details: Mapping[str, Any]) -> None:
    """Reject values that are not identifiers, counts or flags, and any string the detector flags.

    Identifiers may hold spaces and non-ASCII characters (source object names do). Control characters
    and secret or personal-data shapes are always refused.
    """
    for key, value in details.items():
        if not _KEY.fullmatch(key):
            raise ValueError(f"audit detail key {key!r} is not a plain identifier")
        if isinstance(value, dict):
            for inner_key, count in value.items():
                if not _IDENTIFIER.fullmatch(str(inner_key)):
                    raise ValueError(f"audit detail {key!r}: count key {inner_key!r} is not plain")
                if not isinstance(count, int) or isinstance(count, bool):
                    raise ValueError(f"audit detail {key!r}: a mapping must hold counts only")  # noqa: TRY004
        elif isinstance(value, str):
            if (
                len(value) > _MAX_TEXT
                or len(value.split()) > _MAX_WORDS
                or _CONTROL.search(value)
                or detect(value).matched
            ):
                raise ValueError(f"audit detail {key!r} must be an identifier, count or flag")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError(
                f"audit detail {key!r} must be a finite number"
            )  # Postgres jsonb refuses NaN and Infinity
        elif value is not None and not isinstance(value, bool | int | float):
            raise ValueError(f"audit detail {key!r} must be an identifier, count or flag")


def verify_chain(records: Sequence[ChainRecord], *, expected_head: str | None = None) -> None:
    """Raise `AuditChainBrokenError` unless `records` form one unbroken chain from the genesis hash.

    A chain with its newest records removed still verifies on its own. Pass `expected_head`, the hash
    from the daily signed checkpoint, to catch that.
    """
    prev = GENESIS_HASH
    for expected, record in enumerate(sorted(records, key=lambda r: r.chain_seq), start=1):
        if (
            record.chain_seq != expected
            or record.prev_hash != prev
            or hash_record(record) != record.record_hash
        ):
            raise AuditChainBrokenError(f"record at chain_seq {expected} does not verify")
        prev = record.record_hash
    if expected_head is not None and prev != expected_head:
        raise AuditChainBrokenError("chain head does not match the checkpoint: records were removed")


def replay(
    records: Sequence[ChainRecord], run_id: UUID, *, expected_head: str | None = None
) -> list[ChainRecord]:
    """The records of one run, in chain order, after the whole chain verifies."""
    verify_chain(records, expected_head=expected_head)
    return [r for r in sorted(records, key=lambda r: r.chain_seq) if r.run_id == run_id]


def screen_details(event: AuditEvent, tenant: str) -> dict[str, Any]:
    """The event's details as they may be stored. A value the rules refuse becomes "withheld" (counted, and logged by
    key only). The digest is not included: it travels in its own field or, for the file, S3 and Postgres backends, in
    `stored_details`."""
    storable: dict[str, Any] = {}
    for index, (key, value) in enumerate({**event.details, "source": event.source}.items()):
        if not _KEY.fullmatch(key):
            # The key may be the secret itself, so a refused key is replaced by a numbered placeholder, not kept.
            key, value = f"withheld_{index}", "withheld"  # noqa: PLW2901 - replace the refused pair
            logger.warning("audit detail withheld", extra={"outcome": key})
            _count("usep_audit_withheld_total", tenant=tenant)
        else:
            try:
                check_details({key: value})
            except ValueError:
                value = "withheld"  # noqa: PLW2901 - replace the refused value
                logger.warning(
                    "audit detail withheld", extra={"outcome": key}
                )  # the key only, never the value
                _count("usep_audit_withheld_total", tenant=tenant)
        storable[key] = value
    return storable


def stored_details(event: AuditEvent, tenant: str) -> dict[str, Any]:
    """`screen_details` plus the digest, for backends that store the details as the record."""
    details = screen_details(event, tenant)
    if event.content_hash is not None:
        details["content_hash"] = event.content_hash
    return details


class AuditWriter:
    """Appends records to one tenant's chain in one store."""

    def __init__(
        self,
        store: AuditStorePort,
        *,
        tenant_id: UUID,
        clock: Clock,
        actor: str,
        component: str,
        version: str = SCHEMA_VERSION,
        metrics: Metrics | None = None,
    ) -> None:
        """Bind the chain's tenant, the actor writing it and the component it belongs to."""
        for name, value in (("actor", actor), ("component", component), ("version", version)):
            if not _IDENTIFIER.fullmatch(value):  # fail at startup, not on every import (silent audit gap)
                raise ValueError(f"audit {name} must be a plain identifier")
        self._metrics = metrics
        self._store = store
        self._tenant_id = tenant_id
        self._clock = clock
        self._actor = actor
        self._component = component
        self._version = version
        # Serialises writes made through this writer. Two writers for one tenant (two replicas) do not
        # share this lock: the second append fails on the duplicate chain_seq, so the action is blocked
        # rather than forking the chain. shortcut: a conditional append in the store is the real guard.
        self._lock = asyncio.Lock()

    async def write(
        self,
        *,
        action: str,
        phase: AuditPhase,
        status: str,
        run_id: UUID | None = None,
        trace_id: str | None = None,
        evidence_ref: str | None = None,
        details: Mapping[str, Any] | None = None,
        at: datetime | None = None,
        content_hash: str | None = None,
    ) -> ChainRecord:
        """Append one record. Raises `AuditWriteError` if the store refuses it.

        `content_hash` is a SHA-256 digest of the stored object. It is checked as a digest, not by the detector,
        and it is sealed into the record's details. Only this parameter can carry a digest, not `details`.
        """
        check_details(details or {})
        if content_hash is not None and not _SHA256_HEX.fullmatch(content_hash):
            raise ValueError("audit content_hash must be a SHA-256 hex digest")
        sealed = dict(details or {})
        if content_hash is not None:
            sealed["content_hash"] = content_hash
        when = at or self._clock.now()
        if when.tzinfo is None:
            # A naive time is read in the host's zone when hashed, so the hash would differ per host.
            raise ValueError("audit time must be timezone-aware")
        for name, value in (("action", action), ("trace_id", trace_id), ("evidence_ref", evidence_ref)):
            if value is not None and (not _IDENTIFIER.fullmatch(value) or detect(value).matched):
                raise ValueError(f"audit {name} must be a plain identifier")
        for name, value in (
            ("actor", self._actor),
            ("component", self._component),
            ("version", self._version),
        ):
            if not _IDENTIFIER.fullmatch(value):
                raise ValueError(f"audit {name} must be a plain identifier")
        if not _IDENTIFIER.fullmatch(str(status)):
            raise ValueError("audit status must be an identifier")
        async with self._lock:
            try:
                last = await self._store.last(self._tenant_id)
                seq = 1 if last is None else last.chain_seq + 1
                unsealed = ChainRecord(
                    audit_id=new_id(),
                    tenant_id=self._tenant_id,
                    at=when,
                    actor=self._actor,
                    component=self._component,
                    action=action,
                    phase=phase,
                    status=status,
                    version=self._version,
                    chain_seq=seq,
                    prev_hash=GENESIS_HASH if last is None else last.record_hash,
                    record_hash="",
                    run_id=run_id,
                    trace_id=trace_id,
                    evidence_ref=evidence_ref,
                    details=sealed,
                )
                record = replace(unsealed, record_hash=hash_record(unsealed))
                await self._store.append(record)
            except Exception as exc:
                if self._metrics is not None:
                    self._metrics.add(
                        "usep_audit_write_failures_total", 1, tenant=str(self._tenant_id), location="chain"
                    )
                raise AuditWriteError(f"audit write failed: {type(exc).__name__}") from exc
        return record

    async def record(self, event: AuditEvent) -> None:
        """`AuditPort` adapter: write an ingestion audit event as an event record.

        A detail value the rules refuse (a source object id that looks like a secret or personal data, or is
        too long) is stored as the marker "withheld" instead of refusing the whole record. Refusing would leave
        the import with no record in the chain (OB-10: no audit, no action). No digest of the value is kept:
        a digest of a low-entropy identifier can be reversed by enumeration.
        """
        try:
            await self.write(
                action=event.action,
                phase=AuditPhase.EVENT,
                status=event.status,
                at=event.at,
                details=screen_details(event, str(self._tenant_id)),
                content_hash=event.content_hash,
            )
        except ValueError:  # a refused record (a bad action, status or time): counted, then raised as before
            _count("usep_audit_write_failures_total", tenant=str(self._tenant_id), location="import")
            raise


async def guarded[T](
    writer: AuditWriter,
    *,
    action: str,
    details: Mapping[str, Any],
    run: Callable[[], Awaitable[T]],
    run_id: UUID | None = None,
    trace_id: str | None = None,
) -> T:
    """Run a commit-class action with an intent record before it and a result record after it.

    If the intent record cannot be written, `run` is never called (OB-10: no audit, no action).
    If `run` raises, a failed result record is written and the error is re-raised.
    If `run` succeeds but its result record cannot be written, `ResultNotRecordedError` is raised with
    the result. The action happened, so the caller must reconcile it, not retry it.
    """
    await writer.write(
        action=action,
        phase=AuditPhase.INTENT,
        status=RecordStatus.PENDING,
        run_id=run_id,
        trace_id=trace_id,
        details=details,
    )
    try:
        result = await run()
    except BaseException as exc:  # includes cancellation: the intent must not stay pending
        with contextlib.suppress(AuditWriteError):  # the original error is what the caller needs
            await writer.write(
                action=action,
                phase=AuditPhase.RESULT,
                status=RecordStatus.FAILED,
                run_id=run_id,
                trace_id=trace_id,
                details={**details, "exception_type": type(exc).__name__},
            )
        raise
    try:
        await writer.write(
            action=action,
            phase=AuditPhase.RESULT,
            status=RecordStatus.OK,
            run_id=run_id,
            trace_id=trace_id,
            details=details,
        )
    except AuditWriteError as exc:
        raise ResultNotRecordedError(result) from exc
    return result


class MirroredStore:
    """Writes every record to two locations and fails if either refuses it (OB-10).

    shortcut: a failure on the second location leaves the record in the primary only. Writes then stop
    (fail closed) until a repair job copies the missing record to the secondary. Build that job before
    the pilot.
    """

    def __init__(self, primary: AuditStorePort, secondary: AuditStorePort) -> None:
        """Bind the two locations. The primary is read for the chain head."""
        self._primary = primary
        self._secondary = secondary

    async def last(self, tenant_id: UUID) -> ChainRecord | None:
        """The older of the two heads. After a secondary failure the primary is ahead, so the next
        write reuses the lagging sequence number, the primary refuses it, and the action is blocked
        rather than the chain forking."""
        primary, secondary = await self._primary.last(tenant_id), await self._secondary.last(tenant_id)
        if primary is None or secondary is None:
            return None
        return min(primary, secondary, key=lambda r: r.chain_seq)

    async def append(self, record: ChainRecord) -> None:
        """Write to the primary, then the secondary."""
        await self._primary.append(record)
        await self._secondary.append(record)

    async def list_for_tenant(self, tenant_id: UUID) -> list[ChainRecord]:
        """The primary's copy of the chain."""
        return await self._primary.list_for_tenant(tenant_id)
