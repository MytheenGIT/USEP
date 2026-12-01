"""Command line for the audit verify job and its checkpoints (OBS 6.2, 9.3).

    python -m usep.observability.verify_cli checkpoint --tenant <uuid> --out <file.json>
    python -m usep.observability.verify_cli verify --tenant <uuid> --checkpoint <file.json>

The Postgres DSN comes from USEP_AUDIT_DSN and the checkpoint key from USEP_CHECKPOINT_KEY. The key must be
at least 32 bytes. Neither the key nor any record is printed. Exit code 0 means the chain verifies and 1
means it does not. The schedule (a Kubernetes CronJob in the pilot) is the platform's job; see
docs/observability-decisions.md, section 3.

shortcut: the key is read from an environment variable. Move it to a KMS signing key before the pilot (OBS 6.2).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from usep.observability.audit import AuditStorePort, verify_chain
from usep.observability.metrics import Metrics
from usep.observability.verify import VerifyResult, run_verify, sign_checkpoint

MIN_KEY_BYTES = 32


class ConfigurationError(Exception):
    """The command cannot run as configured. The message names the variable, never its value."""


def checkpoint_key(environ: dict[str, str] | None = None) -> bytes:
    """Read and check the checkpoint key from the environment."""
    value = (os.environ if environ is None else environ).get("USEP_CHECKPOINT_KEY", "")
    key = value.encode("utf-8")
    if len(key) < MIN_KEY_BYTES:
        raise ConfigurationError(f"USEP_CHECKPOINT_KEY must be at least {MIN_KEY_BYTES} bytes")
    return key


async def make_checkpoint(store: AuditStorePort, tenant_id: UUID, key: bytes) -> dict[str, Any]:
    """Sign the tenant's current chain head. The result holds no key. Refuses a chain with a broken link, so a
    checkpoint never blesses one. A truncated chain still verifies on its own, so this does not catch deletion of
    the newest records; only a copy kept outside the database does (see write_worm_batch)."""
    records = await store.list_for_tenant(tenant_id)
    verify_chain(records)
    return sign_checkpoint(tenant_id, records, key)


def save_checkpoint(checkpoint: Mapping[str, Any], out: Path) -> None:
    """Write a checkpoint as JSON."""
    out.write_text(json.dumps(dict(checkpoint), indent=2, sort_keys=True) + "\n")


def load_checkpoint(path: Path) -> dict[str, Any]:
    """Read a checkpoint written by `save_checkpoint`. A file that is not a JSON object is refused here:
    a `null` would otherwise mean "no checkpoint", and the chain would be verified without its head."""
    loaded = json.loads(path.read_text())
    if not isinstance(loaded, dict):
        raise ValueError("checkpoint file must hold a JSON object")
    return loaded


async def verify_against(
    store: AuditStorePort,
    tenant_id: UUID,
    key: bytes,
    checkpoint: Mapping[str, Any],
    metrics: Metrics | None = None,
) -> VerifyResult:
    """Verify the tenant's chain against a checkpoint."""
    return await run_verify(store, tenant_id, checkpoint, key, metrics)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="usep-verify", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    cp = sub.add_parser("checkpoint", help="write a signed checkpoint of the tenant's chain head")
    cp.add_argument("--tenant", required=True, type=UUID)
    cp.add_argument("--out", required=True, type=Path)
    vf = sub.add_parser("verify", help="verify the tenant's chain against a checkpoint file")
    vf.add_argument("--tenant", required=True, type=UUID)
    vf.add_argument("--checkpoint", required=True, type=Path)
    return parser


async def _run(args: argparse.Namespace) -> int:
    import psycopg

    from usep.adapters.postgres.audit_store import PostgresAuditStore

    dsn = os.environ.get("USEP_AUDIT_DSN")
    if not dsn:
        raise ConfigurationError("USEP_AUDIT_DSN is not set")
    key = checkpoint_key()
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        store = PostgresAuditStore(conn)
        if args.command == "checkpoint":
            save_checkpoint(await make_checkpoint(store, args.tenant, key), args.out)
            print(f"checkpoint written for tenant {args.tenant}")  # noqa: T201
            return 0
        try:
            checkpoint = load_checkpoint(args.checkpoint)
        except (OSError, ValueError) as exc:
            raise ConfigurationError(f"checkpoint file is not usable: {exc}") from exc
        result = await verify_against(store, args.tenant, key, checkpoint)
        status = "verified" if result.ok else f"FAILED: {result.reason}"
        print(f"tenant {args.tenant}: {result.records} records, {status}")  # noqa: T201
        return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    """Run the command. Configuration errors exit with code 2 and a message on stderr."""
    args = _parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)  # noqa: T201
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
