"""Composition root: wires clients -> connectors -> SyncService -> Scheduler.

Adding a new source connector means adding one entry here (client +
connector) -- SyncService, the scheduler and the API routes are unaffected
beyond adding one more route, matching the existing four.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import structlog
from common.client_base import ClientRuntime
from common.event_publisher import LogEventPublisher
from common.json_file_sink import JsonFileSink
from common.observer import StructlogObserver
from config import APP_VERSION, Settings, public_settings
from db.base import create_engine, create_session_factory, create_tables
from db.connector_registry import ConnectorRegistry
from db.ports_sql import ConfigScopedCursorStore, SqlCursorStore, SqlQuarantine, SqlRunSnapshots
from db.repository import SyncRunRepository
from normalize_job import NormalizeJob
from raw_store import make_audit_factory, make_object_store
from scheduler import IngestionScheduler
from sync_service import SyncService

from usep.adapters.local_kek.key_store import LocalKeyEncryption
from usep.core.clock import SystemClock
from usep.core.errors import ConfigError
from usep.ingestion.cursor.manager import CursorManager
from usep.ingestion.raw.writer import RawPayloadWriter
from usep.ingestion.runtime.rate_limiter import RateLimiter, RateLimitKey
from usep.ingestion.runtime.retry import RetryPolicy

logger = structlog.get_logger(__name__)


def _require_ingestion_settings(settings: Settings) -> None:
    """Fail closed: no tenant, bucket or key means nothing may be stored; a selected source must be complete.

    A source nobody selected is not checked and not started: the admin may have no Jira, or no Figma.
    """
    required = [
        ("INGESTION_TENANT_ID", settings.tenant_id),
        ("INGESTION_DEV_KEK_B64", settings.dev_kek_b64),
    ]
    if settings.raw_store == "s3":
        required.append(("INGESTION_S3_BUCKET", settings.s3_bucket))
    missing = [name for name, value in required if not value]
    lines = [f"missing required setting(s): {', '.join(missing)}"] if missing else []
    if lines:
        raise ConfigError(" | ".join(lines))


def _kek(settings: Settings) -> bytes:
    try:
        return base64.b64decode(settings.dev_kek_b64, validate=True)
    except binascii.Error as exc:
        raise ConfigError("INGESTION_DEV_KEK_B64 is not valid base64") from exc


class Container:
    """Holds the long-lived singletons for one running app instance."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        _require_ingestion_settings(settings)
        tenant_id = settings.tenant_id
        assert tenant_id is not None  # checked above

        engine = create_engine(settings.database_url)
        self._engine = engine
        session_factory = create_session_factory(engine)
        self.session_factory = session_factory
        self.sync_run_repository = SyncRunRepository(session_factory, tenant_id)

        clock = SystemClock()
        limiter = RateLimiter(clock, backfill_fraction=0.5)  # LLD 4.3: backfill lane gets half the live rate
        observer = StructlogObserver()

        def runtime(source: str, base_url: str, requests_per_second: float) -> ClientRuntime:
            account = urlparse(base_url).hostname or source
            key = RateLimitKey(tenant_id, source, account, "live")
            if not limiter.is_configured(key):  # a console run and a scheduled run on one host share one bucket
                limiter.configure(tenant_id, source, account, rate_per_second=requests_per_second)
            return ClientRuntime(
                source_system=source,
                key=key,
                policy=RetryPolicy(),  # LLD 4.3: base 2 s, doubling, cap 10 min, 5 attempts
                rate_limiter=limiter,
                clock=clock,
                observer=observer,
            )


        # Connectors come only from the connections the admin makes in the console. The source settings in .env
        # are not read, so nothing is started from them.
        connectors: dict[str, Any] = {}
        self._clients = []
        self._blocked: dict[str, str] = {}
        logger.info("sources.enabled", sources="console connections only")

        quarantine = SqlQuarantine(session_factory)
        object_store = make_object_store(settings)
        self._object_store = object_store
        key_store = LocalKeyEncryption(_kek(settings))
        self._key_store = key_store
        event_publisher = LogEventPublisher()
        # The new data model (db/init_usep_schema.sql) exists only on Postgres; a SQLite test database never has
        # these tables, so the registry is a no-op there (see ConnectorRegistry's own docstring).
        self.connector_registry = ConnectorRegistry(session_factory, engine.dialect.name == "postgresql", app_version=APP_VERSION)

        snapshots = SqlRunSnapshots(session_factory, tenant_id)
        self._snapshots = snapshots
        self._session_factory = session_factory
        self._tenant_id = tenant_id
        self._sync_run_repository = self.sync_run_repository

        def writer_factory(connector_activity_id, audit, connector_row_id=None, activity_row_id=None):
            return RawPayloadWriter(
                object_store, key_store, event_publisher, quarantine, audit, clock, tenant_id,
                connector_activity_id, connector_row_id=connector_row_id, activity_row_id=activity_row_id,
            )

        audit_factory = make_audit_factory(settings, session_factory, tenant_id, APP_VERSION)

        self._writer_factory = writer_factory
        self._audit_factory = audit_factory
        self._runtime = runtime
        # The console's own actions (sign-in, configurations) share one chain, written by one writer.
        self.console_audit = audit_factory(None)

        async def record_snapshot(connector_activity_id, source: str, scopes: list[str]) -> None:
            await snapshots.record(
                connector_activity_id,
                source,
                {
                    "scopes": scopes,
                    "source_settings": public_settings(getattr(settings, source)),
                    "cursor_overlap_seconds": settings.cursor_overlap_seconds,
                    "app_version": APP_VERSION,
                },
            )

        readable = Path(settings.output_dir) / "normalized" if settings.json_sink_enabled else None
        self._normalizer = NormalizeJob(self.connector_registry, object_store, key_store, tenant_id, readable_dir=readable)
        self.sync_service = SyncService(
            connectors=connectors,
            cursor_manager=CursorManager(
                SqlCursorStore(session_factory, tenant_id), overlap_seconds=settings.cursor_overlap_seconds
            ),
            writer_factory=writer_factory,
            audit_writer_factory=audit_factory,
            record_snapshot=record_snapshot,
            sync_run_repository=self.sync_run_repository,
            json_sink=JsonFileSink(settings.output_dir) if settings.json_sink_enabled else None,
            connector_registry=self.connector_registry,
            tenant_id=tenant_id,
            normalizer=self._normalizer,
        )
        self.scheduler = IngestionScheduler(self.sync_service, settings.scheduler)

    def runtime_for(self, source: str, base_url: str) -> ClientRuntime:
        """Rate limit and retry for a client built outside the container (the admin console's)."""
        return self._runtime(source, base_url, getattr(self.settings, source).requests_per_second)

    def new_sync_service(
        self,
        connectors: dict[str, Any],
        *,
        config_id: str,
        json_sink: JsonFileSink | None = None,
        snapshot_extra: dict[str, dict[str, Any]] | None = None,
        connector_ids: dict[str, UUID] | None = None,
        configuration_ids: dict[str, UUID] | None = None,
    ) -> SyncService:
        """A service for one console configuration: the same writer, raw store and audit as everything else, and the
        same persistent, per-scope cursor as a scheduled run (keyed by configuration, source and scope, e.g. one
        Jira project or JQL query). A scope read for the first time by this configuration has no cursor yet and is
        read in full; pressing Refetch reads only what changed since this configuration last read that scope.
        The configuration id is part of the key so two configurations that read the same scope -- including a
        resubmitted configuration, which gets a new id -- never share a cursor and each starts with a full read."""
        extra = snapshot_extra or {}

        async def record_snapshot(connector_activity_id, source: str, scopes: list[str]) -> None:
            await self._snapshots.record(connector_activity_id, source, {"scopes": scopes, "app_version": APP_VERSION, **extra.get(source, {})})

        return SyncService(
            connectors=connectors,
            cursor_manager=CursorManager(
                ConfigScopedCursorStore(SqlCursorStore(self._session_factory, self._tenant_id), config_id),
                overlap_seconds=self.settings.cursor_overlap_seconds,
            ),
            writer_factory=self._writer_factory,
            audit_writer_factory=self._audit_factory,
            record_snapshot=record_snapshot,
            sync_run_repository=self._sync_run_repository,
            json_sink=json_sink,
            connector_registry=self.connector_registry,
            connector_ids=connector_ids,
            configuration_ids=configuration_ids,
            tenant_id=self._tenant_id,
            normalizer=self._normalizer,
        )

    async def encrypt_connector_token(self, token: str) -> str:
        """``connector.connector_password``: the same AES-GCM wrap the raw data keys use, under the tenant's own
        KEK, never the token in plain text. ``"<kek_id>:<base64 of nonce+ciphertext>"``."""
        import base64

        wrapped, kek_id = await self._key_store.wrap(self._tenant_id, token.encode("utf-8"))
        return f"{kek_id}:{base64.b64encode(wrapped).decode('ascii')}"

    def source_overview(self) -> list[dict[str, Any]]:
        """The sources the server reads on its own. None: connections are made in the console, not in .env."""
        return []

    async def prepare_object_folders(self) -> None:
        """Creates the empty folders the data goes into, so they show before the first sync: raw_id/<tenant>/ and
        normalize_id/<tenant>/. In S3 a folder is a zero-byte object whose name ends with '/'; locally it is a directory."""
        tenant = str(self.settings.tenant_id)
        folders = (f"raw_id/{tenant}/", f"normalize_id/{tenant}/")
        if self.settings.raw_store == "s3":
            for folder in folders:
                await self._object_store.put(folder, b"")
        else:
            root = Path(self.settings.raw_store_dir or f"{self.settings.output_dir}/raw")
            for folder in folders:
                (root / folder).mkdir(parents=True, exist_ok=True)
        logger.info("raw_store.folders_ready", folders=list(folders))

    async def check_object_store(self) -> None:
        """Raise if the raw store cannot be used; log what write-once protection it lacks."""
        for warning in await self._object_store.check():
            logger.warning("raw_store.write_once_protection", store=self.settings.raw_store, detail=warning)
        logger.info("raw_store.ready", store=self.settings.raw_store)

    async def init_db(self) -> None:
        await create_tables(self._engine)

    async def aclose(self) -> None:
        for client in self._clients:
            await client.aclose()
        await self._engine.dispose()
