"""Verify job, signed checkpoints and WORM batch copies (USEP_Observability 6.2, 9.3, OB-10).

A daily checkpoint signs the chain head for one tenant, so a later rewrite of the whole chain (which
the database trigger alone does not stop) is still caught. The signature here is HMAC-SHA256 with a
tenant key, a stand-in for signing with a KMS key; the pilot should move to KMS.

shortcut: the checkpoint key comes from the caller. Move it to a KMS signing key before the pilot.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from usep.ingestion.ports.object_store import ObjectStorePort
from usep.observability.audit import (
    GENESIS_HASH,
    AuditChainBrokenError,
    AuditStorePort,
    ChainRecord,
    canonical_bytes,
    verify_chain,
)
from usep.observability.metrics import Metrics


def sign_checkpoint(tenant_id: UUID, records: Sequence[ChainRecord], key: bytes) -> dict[str, Any]:
    """Sign the head of `records` for `tenant_id`. An empty chain signs the genesis hash at seq 0."""
    head = max(records, key=lambda r: r.chain_seq) if records else None
    seq = head.chain_seq if head else 0
    head_hash = head.record_hash if head else GENESIS_HASH
    body = {"tenant_id": str(tenant_id), "chain_seq": seq, "head_hash": head_hash}
    signature = hmac.new(key, json.dumps(body, sort_keys=True).encode(), hashlib.sha256).hexdigest()
    return {**body, "signature": signature}


_CHECKPOINT_FIELDS = {"tenant_id": str, "chain_seq": int, "head_hash": str, "signature": str}


def checkpoint_problem(checkpoint: object) -> str | None:
    """Why a checkpoint cannot be used, or None when it has the expected shape."""
    if checkpoint is None:
        return None
    if not isinstance(checkpoint, Mapping):
        return "checkpoint is malformed: not a JSON object"
    for name, kind in _CHECKPOINT_FIELDS.items():
        if name not in checkpoint:
            return f"checkpoint is malformed: missing {name}"
        if not isinstance(checkpoint[name], kind) or isinstance(checkpoint[name], bool) and kind is int:
            return f"checkpoint is malformed: {name} has the wrong type"
    return None


def checkpoint_is_authentic(checkpoint: Mapping[str, Any], key: bytes) -> bool:
    """Whether the checkpoint's signature matches its contents under `key`."""
    body = {k: checkpoint[k] for k in ("tenant_id", "chain_seq", "head_hash")}
    expected = hmac.new(key, json.dumps(body, sort_keys=True).encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(checkpoint.get("signature", "")))


@dataclass(frozen=True, slots=True)
class VerifyResult:
    """Outcome of verifying one tenant's chain."""

    tenant_id: UUID
    ok: bool
    records: int
    reason: str = ""


def verify_tenant(
    records: Sequence[ChainRecord], tenant_id: UUID, checkpoint: Mapping[str, Any] | None, key: bytes
) -> VerifyResult:
    """Check the chain and, when a checkpoint is given, that it is authentic and matches the head.

    Without a checkpoint only the internal links are checked. Removing the newest records is then not
    detected, which is why the daily job always passes the latest checkpoint.
    """
    problem = checkpoint_problem(checkpoint)
    if problem is None and checkpoint is not None and str(checkpoint["tenant_id"]) != str(tenant_id):
        problem = "checkpoint belongs to another tenant"
    if problem:
        return VerifyResult(tenant_id, False, len(records), problem)
    if checkpoint is not None and not checkpoint_is_authentic(checkpoint, key):
        return VerifyResult(tenant_id, False, len(records), "checkpoint signature does not match")
    try:
        verify_chain(records)
    except AuditChainBrokenError as exc:
        return VerifyResult(tenant_id, False, len(records), str(exc))
    if checkpoint is None:
        return VerifyResult(tenant_id, True, len(records))
    seq = int(checkpoint["chain_seq"])
    if seq == 0:  # the checkpoint was taken on an empty chain; later records are fine
        ok = checkpoint["head_hash"] == GENESIS_HASH
    else:
        # Records written after the checkpoint are expected. The checkpointed record must still be there.
        at_seq = next((r for r in records if r.chain_seq == seq), None)
        ok = at_seq is not None and at_seq.record_hash == checkpoint["head_hash"]
    if not ok:
        return VerifyResult(tenant_id, False, len(records), "checkpointed record is missing or changed")
    return VerifyResult(tenant_id, True, len(records))


async def verify_from_store(
    store: AuditStorePort, tenant_id: UUID, checkpoint: Mapping[str, Any] | None, key: bytes
) -> VerifyResult:
    """Read the tenant's chain from `store` and verify it."""
    return verify_tenant(await store.list_for_tenant(tenant_id), tenant_id, checkpoint, key)


async def run_verify(
    store: AuditStorePort,
    tenant_id: UUID,
    checkpoint: Mapping[str, Any] | None,
    key: bytes,
    metrics: Metrics | None = None,
) -> VerifyResult:
    """Verify and count a failure on `usep_audit_chain_verify_failures_total` (AuditChainMismatch alert)."""
    result = await verify_from_store(store, tenant_id, checkpoint, key)
    if not result.ok and metrics is not None:
        metrics.add("usep_audit_chain_verify_failures_total", 1, tenant=str(tenant_id))
    return result


def worm_batch_key(tenant_id: UUID, first_seq: int, last_seq: int) -> str:
    """The object key for one batch: named by tenant and sequence range, so it can be listed in order."""
    return f"audit/{tenant_id}/{first_seq:012d}-{last_seq:012d}.json"


async def write_worm_batch(
    objects: ObjectStorePort, tenant_id: UUID, records: Sequence[ChainRecord]
) -> str | None:
    """Write `records` (one tenant, consecutive) as one immutable object. Returns its key, or None if empty.

    The bucket must have Object Lock in compliance mode (OB-16); the S3 adapter reports that setting.
    """
    if not records:
        return None
    ordered = sorted(records, key=lambda r: r.chain_seq)
    key = worm_batch_key(tenant_id, ordered[0].chain_seq, ordered[-1].chain_seq)
    # The batch keeps record_hash, which canonical_bytes leaves out, so each copy verifies on its own.
    lines = [{**json.loads(canonical_bytes(r)), "record_hash": r.record_hash} for r in ordered]
    await objects.put(key, json.dumps(lines, sort_keys=True, separators=(",", ":")).encode())
    return key
