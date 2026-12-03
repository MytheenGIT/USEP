"""SyncService: runs connectors scope by scope through the foundation's ingestion path.

For each scope: the Cursor Manager gives the resume point (stored cursor minus the overlap
window), the connector fetches, each document goes to the Raw Payload Writer (scan, dedupe,
encrypt, object store, index, publish), and the cursor moves only after the writes, to the
newest version that is safe. A write that failed holds the cursor back at that object, so it
is fetched again next run (LLD Table 1: checkpoint only after publish is acknowledged).

Cursors are keyed ``<source>:<scope>:<lane>`` so every JQL query, repository, space and file
advances independently. A per-scope lock stops a manual trigger and a scheduled run from
syncing the same scope at the same time.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from common.client_base import error_detail
from common.connector_base import ObjectError, ScopeFetch, SourceCheck, SourceConnector, next_cursor
from common.interfaces.audit_writer import AuditEvent, AuditWriter
from common.json_file_sink import JsonFileSink
from common.source_document import SourceDocument, SourceType
from common.sync_models import SyncResult, SyncStatus
from opentelemetry import trace

from usep.core.ids import new_id
from usep.ingestion.cursor.manager import CursorManager
from usep.ingestion.domain.raw_object import canonicalize, content_hash
from usep.ingestion.normalize.redact import mask_payload
from usep.ingestion.raw.writer import STORED_SECRET, Outcome, RawPayloadWriter
from db.ports_sql import ActivityCursorStore
from usep.observability import context
from usep.observability.metrics import Metrics

logger = structlog.get_logger(__name__)
_tracer = trace.get_tracer("usep.sync")

_KEY_SAFE_SCOPE = re.compile(r"[A-Za-z0-9._/-]{1,80}")


@contextmanager
def _run_scope(tenant_id: UUID | None, source: str, activity_id: UUID | None):
    """Binds the ids every log line and metric of this run carries, and opens the run's span."""
    ids = {k: str(v) for k, v in (("tenant_id", tenant_id), ("connector_activity_id", activity_id)) if v is not None}
    with context.bind(**ids), _tracer.start_as_current_span("sync", attributes={"source": source, **ids}):
        yield


def _masked(document: SourceDocument) -> SourceDocument:
    """The document as the results and graph see it: the same masking the normalize step writes to S3."""
    return type(document).model_validate(mask_payload(document.model_dump(mode="json"), Counter()))


def _run_hash(digests: list[str]) -> str | None:
    """One SHA-256 over the sorted content hashes of the objects this run stored or found. Two runs that read the same
    content get the same hash, so a PASSED run whose hash equals the connector's previous one has nothing new."""
    if not digests:
        return None
    return content_hash(canonicalize(sorted(digests)))


class UnknownSourceError(ValueError):
    """No connector is registered for this source name. A route maps this to 404, never a bare 500."""


class UnknownScopeError(ValueError):
    """One or more requested scopes are not configured for this source. A route maps this to 400."""


def scope_id(scope: str) -> str:
    """The scope as it appears in object keys and the raw index.

    A repository path or space key is used as it is. A JQL query or a URL can be long and holds
    spaces and quotes, and an S3 key is limited to 1024 bytes, so those become a short stable hash.
    The readable scope stays in cursors, audit events and the run snapshot.
    """
    return scope if _KEY_SAFE_SCOPE.fullmatch(scope) else "s-" + hashlib.sha256(scope.encode()).hexdigest()[:16]


class SyncService:
    def __init__(
        self,
        connectors: dict[str, SourceConnector],
        cursor_manager_factory: Callable[[ActivityCursorStore], CursorManager],
        writer_factory: Callable[..., RawPayloadWriter],
        audit_writer_factory: Callable[[UUID | None], AuditWriter],
        json_sink: JsonFileSink | None = None,
        connector_registry: Any = None,
        connector_ids: dict[str, UUID] | None = None,
        normalizer: Any = None,
        tenant_id: UUID | None = None,
        metrics: Metrics | None = None,
    ) -> None:
        self._connectors = connectors
        self._normalizer = normalizer
        self._tenant_id = tenant_id
        self._metrics = metrics
        self._cursor_manager_factory = cursor_manager_factory  # one cursor store per run, seeded from its connector's last PASSED run
        self._writer_factory = writer_factory  # the writer is bound to one run
        self._audit_writer_factory = audit_writer_factory  # one audit chain per run
        self._json_sink = json_sink
        # One connector_activity row per run, when this source has a connector row (console runs and the server's own
        # sources, see Container.register_server_connectors; none for a SQLite test database).
        self._connector_registry = connector_registry
        self._connector_ids = connector_ids or {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._active_runs: dict[str, str] = {}  # source -> connector_activity_id, while sync_source is in flight

    def set_registry_ids(self, connector_ids: dict[str, UUID]) -> None:
        """Gives the server's own sources (the /sync route and the scheduler) their connector rows, so their runs
        are recorded as connector_activity rows like a console run's (see Container.register_server_connectors)."""
        self._connector_ids = connector_ids

    @property
    def available_sources(self) -> list[str]:
        return list(self._connectors.keys())

    def scopes(self, source: str) -> list[str]:
        return list(self._get_connector(source).scopes)

    @property
    def has_dynamic_scopes(self) -> bool:
        """True when some connector finds scopes on its own (GitLab member repositories)."""
        return any(hasattr(c, "refresh_scopes") for c in self._connectors.values())

    async def refresh_scopes(self) -> dict[str, str]:
        """Let connectors re-discover their scopes. A failure keeps the previous scopes and is logged.

        Returns the reason for each source that failed, so a caller that must not treat "could not look" as
        "found nothing" (a console configuration) can tell the difference.
        """
        failures: dict[str, str] = {}
        for source, connector in self._connectors.items():
            refresh = getattr(connector, "refresh_scopes", None)
            if refresh is None:
                continue
            try:
                await refresh()
            except Exception as exc:  # noqa: BLE001 -- the source may be down; the last known scopes stay
                logger.warning("sync.scope_refresh_failed", source=source, error=str(exc))
                failures[source] = error_detail(exc)
        return failures

    async def check_source(self, source: str) -> SourceCheck:
        """Ask the source whether the saved credentials and scopes work (read-only calls)."""
        connector = self._get_connector(source)
        check = getattr(connector, "check", None)
        if check is None:
            raise NotImplementedError(f"The {source} connector has no check")
        return await check()

    def _get_connector(self, source: str) -> SourceConnector:
        connector = self._connectors.get(source)
        if connector is None:
            raise UnknownSourceError(f"No connector registered for source '{source}'")
        return connector

    def active_run(self, source: str) -> str | None:
        """The run id already in flight for this source, if any. For a caller (the HTTP route) that must
        reject a second trigger with 409 instead of silently skipping every scope (sync_source itself already
        skips a scope whose own lock is held, so this is only about not starting a redundant run)."""
        return self._active_runs.get(source)

    async def _record_run(self, result: SyncResult) -> None:
        """Best-effort operational bookkeeping; must never fail the sync itself."""
        if self._json_sink:
            try:
                path = self._json_sink.write(result)
                logger.info("sync.saved_json", source=result.source.value, run_id=result.connector_activity_id, path=str(path))
            except Exception as exc:
                logger.warning("json_sink.write_failed", source=result.source.value, error=str(exc))

    async def _audit(self, audit: AuditWriter, source: str, action: str, status: str, details: dict) -> None:
        try:
            await audit.record(AuditEvent(source=source, action=action, status=status, at=datetime.now(UTC), details=details))
        except Exception as exc:
            logger.warning("audit_writer.record_failed", source=source, action=action, error=str(exc))

    def _count_quarantine(self, source: str, reason: str) -> None:
        if self._metrics is None or self._tenant_id is None:
            return
        try:
            self._metrics.add("usep_quarantine_total", 1, tenant=str(self._tenant_id), source_family=source, reason=reason)
        except Exception as exc:  # noqa: BLE001 -- telemetry never fails a sync
            logger.warning("telemetry.metric_failed", metric="usep_quarantine_total", error=type(exc).__name__)

    async def _land_raw(
        self, writer: RawPayloadWriter, fetched: ScopeFetch, scope: str
    ) -> tuple[ScopeFetch, list[SourceDocument], list[str]]:
        """Write each document. Returns (what to report, documents the cursor may pass, outcomes).

        A failed write becomes an object error and is not in the cursor list, so the cursor
        will not pass it. A quarantined document is resolved for the cursor but left out of what is reported.
        A document stored with a secret inside is reported with the secret masked.
        """
        reported: list[SourceDocument] = []
        resolved: list[SourceDocument] = []
        outcomes: list[str] = []
        errors = list(fetched.errors)
        for document in fetched.documents:
            payload = {
                # The whole document, so the graph can be rebuilt from S3. retrieved_at is left out: it changes on every
                # run, and the content hash must not.
                **document.model_dump(mode="json", exclude={"retrieved_at"}),
                "_usep": {
                    "object_type": document.source_type,
                    "scope_id": scope_id(scope),
                    "checkpoint": document.source_version or document.retrieved_at.isoformat(),
                    "source_version": document.source_version,
                    "extracted_at": document.retrieved_at,
                    "acl": document.acl,
                },
            }
            try:
                result = await writer.write(document.source.value, document.source_object_id, payload)
                failure = f"raw payload write failed: {result.reason}" if result.outcome == Outcome.FAILED else None
            except Exception as exc:  # the writer's own contract was broken (for example no envelope)
                failure = f"raw payload write failed: {exc}"
            if failure:
                errors.append(
                    ObjectError(
                        scope=scope,
                        object_id=document.source_object_id,
                        source_version=document.source_version,
                        error=failure,
                    )
                )
                continue
            resolved.append(document)
            outcomes.append(result.outcome)
            if result.outcome == Outcome.QUARANTINED:
                self._count_quarantine(document.source.value, result.reason)
            else:
                reported.append(_masked(document) if result.reason == STORED_SECRET else document)
        return ScopeFetch(documents=reported, errors=errors), resolved, outcomes

    async def _sync_scope(
        self, connector_activity_id: UUID, source: str, connector: SourceConnector, scope: str, writer: RawPayloadWriter,
        audit: AuditWriter, cursor_manager: CursorManager,
    ) -> tuple[ScopeFetch, str | None, bool]:
        """Returns (fetched, new_cursor, scope_failed)."""
        batch = None
        try:
            batch = await cursor_manager.start_batch(source, scope)
            fetched = await connector.fetch_scope(scope, batch.fetch_from)
        except Exception as exc:  # the cursor or the scope itself could not be read
            logger.error("sync.scope_failed", source=source, scope=scope, run_id=str(connector_activity_id), error=str(exc))
            await self._audit(audit, source, "sync_scope", SyncStatus.FAILED.value, {"run_id": str(connector_activity_id), "scope": scope, "error": str(exc)})
            return ScopeFetch(errors=[ObjectError(scope=scope, error=str(exc))]), batch.cursor if batch else None, True

        fetched, resolved, outcomes = await self._land_raw(writer, fetched, scope)
        new_cursor = next_cursor(batch.cursor, ScopeFetch(documents=resolved, errors=fetched.errors))
        if new_cursor and new_cursor != batch.cursor:
            try:
                await cursor_manager.advance(batch, new_cursor, outcomes)
            except Exception as exc:  # data is stored; the next run fetches it again and the writer dedupes
                logger.error("sync.cursor_not_saved", source=source, scope=scope, run_id=str(connector_activity_id), error=str(exc))
                fetched.errors.append(ObjectError(scope=scope, error=f"cursor not saved: {exc}"))
                new_cursor = batch.cursor

        for error in fetched.errors:
            await self._audit(
                audit,
                source,
                "fetch_object",
                SyncStatus.FAILED.value,
                {"run_id": str(connector_activity_id), "scope": scope, "object_id": error.object_id, "error": error.error},
            )
        await self._audit(
            audit,
            source,
            "sync_scope",
            SyncStatus.PARTIAL.value if fetched.errors else SyncStatus.SUCCESS.value,
            {
                "run_id": str(connector_activity_id),
                "scope": scope,
                "documents_count": len(fetched.documents),
                "quarantined_count": len(resolved) - len(fetched.documents),
                "errors_count": len(fetched.errors),
                "cursor_before": batch.cursor,
                "cursor_after": new_cursor,
            },
        )
        return fetched, new_cursor, False

    async def sync_source(self, source: str, scopes: list[str] | None = None) -> SyncResult:
        connector = self._get_connector(source)
        configured = list(connector.scopes)
        if scopes is not None:
            unknown = [s for s in scopes if s not in configured]
            if unknown:
                raise UnknownScopeError(f"Unknown scope(s) for source '{source}': {unknown}")
        target_scopes = scopes if scopes is not None else configured

        connector_activity_id = new_id()
        # Recorded before any await, so a second caller's active_run() check (the HTTP route's 409 guard) can
        # never interleave with this one going unseen: nothing yields control between this line and the try.
        self._active_runs[source] = str(connector_activity_id)
        connector_row_id = self._connector_ids.get(source)
        run = None
        if self._connector_registry is not None:
            try:
                run = await self._connector_registry.start_activity(connector_row_id, connector_activity_id)
            except Exception as exc:  # bookkeeping only; the run still goes ahead
                logger.warning("connector_registry.start_failed", source=source, error=str(exc))
        try:
            with _run_scope(self._tenant_id, source, connector_activity_id):
                started_at = datetime.now(UTC)
                audit = self._audit_writer_factory(connector_activity_id)
                cursor_store = ActivityCursorStore(run.initial_cursor if run else None)
                cursor_manager = self._cursor_manager_factory(cursor_store)
                writer = self._writer_factory(connector_activity_id, audit, started_at, connector_row_id)
                documents: list[SourceDocument] = []
                object_errors: list[ObjectError] = []
                cursors: dict[str, str | None] = {}
                skipped: list[str] = []
                failed_scopes = 0

                for scope in target_scopes:
                    lock = self._locks.setdefault((source, scope), asyncio.Lock())
                    if lock.locked():
                        logger.info("sync.scope_skipped_already_running", source=source, scope=scope)
                        skipped.append(scope)
                        continue
                    async with lock:
                        with _tracer.start_as_current_span("sync_scope", attributes={"source": source, "scope_id": scope_id(scope)}):
                            fetched, new_cursor, scope_failed = await self._sync_scope(
                                connector_activity_id, source, connector, scope, writer, audit, cursor_manager
                            )
                    documents.extend(fetched.documents)
                    object_errors.extend(fetched.errors)
                    cursors[scope] = new_cursor
                    failed_scopes += int(scope_failed)

                attempted = len(target_scopes) - len(skipped)
                if attempted and failed_scopes == attempted:
                    status = SyncStatus.FAILED
                elif object_errors or skipped:
                    status = SyncStatus.PARTIAL
                else:
                    status = SyncStatus.SUCCESS

                result = SyncResult(
                    connector_activity_id=str(connector_activity_id),
                    source=connector.source,
                    status=status,
                    started_at=started_at,
                    finished_at=datetime.now(UTC),
                    documents=documents,
                    cursors=cursors,
                    skipped_scopes=skipped,
                    object_errors=object_errors,
                    errors=[str(e) for e in object_errors],
                )
                await self._audit(
                    audit,
                    source,
                    "sync",
                    status.value,
                    {"run_id": str(connector_activity_id), "documents_count": result.documents_count, "errors_count": len(object_errors), "skipped_scopes": skipped},
                )
                await self._record_run(result)
                logger.info("sync.completed", source=source, run_id=str(connector_activity_id), status=status.value, documents_count=result.documents_count)
                digest = _run_hash(writer.digests)
                unchanged = run is not None and digest is not None and digest == run.previous_hash
                if self._connector_registry is not None:
                    try:
                        await self._connector_registry.finish_activity(
                            connector_activity_id,
                            status="FAILED" if status == SyncStatus.FAILED else "PASSED",
                            message="; ".join(result.errors[:3]) or ("no changes since the previous run" if unchanged else None),
                            size=writer.bytes_written,
                            hash_key=digest,
                            cursor=cursor_store.snapshot(),
                            has_error=bool(object_errors),
                        )
                    except Exception as exc:  # bookkeeping only
                        logger.warning("connector_registry.finish_failed", source=source, error=str(exc))
                if self._normalizer is not None and status != SyncStatus.FAILED:
                    try:
                        await self._normalizer.run(connector_activity_id, source, writer.landed, started_at)
                    except Exception as exc:  # the raw data is stored; a failed normalize does not fail the sync
                        logger.warning("normalize.run_failed", source=source, error=type(exc).__name__)
                return result
        finally:
            self._active_runs.pop(source, None)

    async def sync_all(self) -> list[SyncResult]:
        """Every configured source, one after another's own failure notwithstanding: a connector that raises
        (instead of returning a FAILED SyncResult, which sync_source already turns most errors into) does not
        cost the other sources their results."""
        sources = list(self._connectors)
        outcomes = await asyncio.gather(*(self.sync_source(source) for source in sources), return_exceptions=True)
        results: list[SyncResult] = []
        now = datetime.now(UTC)
        for source, outcome in zip(sources, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                logger.error("sync.source_failed_in_sync_all", source=source, error=str(outcome))
                results.append(SyncResult(
                    source=SourceType(source), status=SyncStatus.FAILED, started_at=now, finished_at=now,
                    errors=[f"{type(outcome).__name__}: {outcome}"],
                ))
            else:
                results.append(outcome)
        return results
