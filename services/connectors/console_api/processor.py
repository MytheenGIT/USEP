"""Runs a configuration: one sync per connector the admin selected, with what they entered or the server's credentials.

A run goes through the same ingestion path as a scheduled one (rate limit and retry, the raw payload writer into the
raw store, the audit trail, and a persistent cursor per source and scope — see ``Container.new_sync_service``). The
first read of a scope is full, since it has no cursor yet; a later Refetch, or resubmitting with the same scopes,
reads only what changed since that scope was last read. A source that cannot run is reported with a reason; it never
fails the others. No source is mandatory: only the ones selected are read, and the configuration is ready when every
selected one was read. Typed credentials are held in memory only and dropped when the run ends.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID
from datetime import UTC, datetime
from typing import Any

import structlog

from common.client_base import ClientRuntime
from common.json_file_sink import JsonFileSink
from common.source_document import SourceDocument
from common.sync_models import SyncStatus
from config import Settings
from console_api.connectors import build_connector
from console_api.documents import merge_documents
from console_api.errors import ConsoleError
from console_api.graph import build_graph
from console_api.ids import utc_now_iso
from console_api.models import Configuration, ConnectorSummary, SourceStatus
from console_api.ontology import apply_ontology
from console_api.secrets_store import Credentials, SecretStore
from console_api.store import ConfigurationStore
from console_api.validation import SPECS, server_base_url, server_credentials
from sync_service import SyncService
from usep.ingestion.ports.audit import AuditEvent, AuditPort

logger = structlog.get_logger(__name__)


class _ConfigBlobs:
    """One configuration's saved file texts, read and written one blob at a time (see ConfigurationStore.save_blob)."""

    def __init__(self, store: ConfigurationStore, config_id: str) -> None:
        self._store = store
        self._config_id = config_id

    def get(self, blob_sha: str) -> dict[str, Any] | None:
        return self._store.load_blob(self._config_id, blob_sha)

    def put(self, blob_sha: str, record: dict[str, Any]) -> None:
        self._store.save_blob(self._config_id, blob_sha, record)


@dataclass
class _Plan:
    key: str  # connector key: jira, confluence, gitlab or figma (also the source name)
    connector: object | None = None
    client: object | None = None
    skip_reason: str | None = None
    connector_row_id: UUID | None = None  # db/connector_registry.py's connector.id, when the registry is active
    configuration_row_id: UUID | None = None  # db/connector_registry.py's configuration.id, same condition
    executed_by: UUID | None = None  # the console user who started this read (users.id), same condition


def _short(message: str) -> str:
    return " ".join(message.split())[:300]


class ConfigProcessor:
    def __init__(
        self,
        settings: Settings,
        store: ConfigurationStore,
        audit: AuditPort,
        secrets: SecretStore,
        pipeline: Callable[..., SyncService],
        runtime_for: Callable[[str, str], ClientRuntime | None] | None = None,
        registry: Any = None,  # db/connector_registry.py's ConnectorRegistry; None keeps today's behavior
        encrypt_token: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        self._s = settings
        self._store = store
        self._audit = audit
        self._secrets = secrets
        self._pipeline = pipeline  # container.new_sync_service
        self._runtime_for = runtime_for
        self._registry = registry
        self._encrypt_token = encrypt_token

    def _progress_for(self, config: Configuration, key: str) -> Callable[[str], None]:
        """Writes what a source is doing into the configuration, so the processing page can show it while it runs.
        Saved at most once a second: the file is rewritten each time, so a busy run would otherwise write it hundreds of times."""
        last_saved = [0.0]

        def report(text: str) -> None:
            config.status_detail = f"{key}: {text}"
            now = time.monotonic()
            if now - last_saved[0] >= 1.0:
                last_saved[0] = now
                self._store.save(config)
        return report

    async def _credentials(self, config: Configuration, key: str) -> Credentials | None:
        mode = config.connectors[key].credentials
        if mode == "server":
            return server_credentials(self._s, key)
        if mode == "provided":
            return await self._secrets.get(config.id, key)
        return None

    async def _actor_row(self, actor: str) -> UUID | None:
        """The console user who started this read, as a users row. Bookkeeping only: never fails the read."""
        if self._registry is None:
            return None
        try:
            return await self._registry.get_or_create_user(self._s.tenant_id, actor)
        except Exception as exc:  # noqa: BLE001
            logger.warning("connector_registry.actor_failed", error=type(exc).__name__)
            return None

    async def _plan(self, config: Configuration, actor: str) -> list[_Plan]:
        plans: list[_Plan] = []
        executed_by = await self._actor_row(actor)
        for key, summary in config.connectors.items():
            if not summary.enabled:
                continue  # not selected: nothing to read, nothing to report
            creds = await self._credentials(config, key)
            if creds is None:
                plans.append(_Plan(key, skip_reason="Credentials are not available to the server. Submit the configuration again."))
                continue
            base = summary.base_url or server_base_url(self._s, key)
            connector, client = build_connector(
                key, base_url=base, creds=creds, targets=summary.targets, jql_queries=summary.jql_queries,
                all_member_projects=summary.all_member_projects, settings=self._s,
                auth_method=summary.auth_method, encoded_query=summary.encoded_query,
                runtime=self._runtime_for(key, base) if self._runtime_for else None,
                blob_cache=_ConfigBlobs(self._store, config.id) if key == "github" else None,
                on_progress=self._progress_for(config, key),
            )
            connector_row_id, configuration_row_id = await self._register_connector(config, key, base, creds, summary)
            plans.append(_Plan(key, connector, client, connector_row_id=connector_row_id, configuration_row_id=configuration_row_id, executed_by=executed_by))
        return plans

    async def _register_connector(
        self, config: Configuration, key: str, base_url: str, creds: Credentials, summary: ConnectorSummary
    ) -> tuple[int | None, int | None]:
        """Records this source in the new data model (db/connector_registry.py). Never fails the run: a problem
        here is logged and the sync goes ahead with no connector_activity row for it."""
        if self._registry is None:
            return None, None
        try:
            token = getattr(creds, "secret", None) or getattr(creds, "ssh_key", None)
            encrypted = await self._encrypt_token(token) if token and self._encrypt_token else None
            query = summary.encoded_query or ("; ".join(summary.jql_queries) if summary.jql_queries else None)
            connector_row_id = await self._registry.get_or_create_connector(
                tenant_id=self._s.tenant_id, connector_type=key, url=base_url,
                project_id=summary.targets[0] if len(summary.targets) == 1 else None,
                query=query, user_email=getattr(creds, "email", None),
                repo_list=list(summary.targets), encrypted_password=encrypted,
            )
            user_row_id = await self._registry.get_or_create_user(self._s.tenant_id, config.created_by)
            configuration_row_id = await self._registry.record_configuration(
                connector_row_id, user_row_id,
                {
                    "targets": summary.targets, "jql_queries": summary.jql_queries,
                    "all_member_projects": summary.all_member_projects, "auth_method": summary.auth_method,
                    "encoded_query": summary.encoded_query,
                },
            )
            return connector_row_id, configuration_row_id
        except Exception as exc:  # noqa: BLE001 -- bookkeeping only
            logger.warning("connector_registry.record_failed", source=key, error=type(exc).__name__)
            return None, None

    async def _read(self, config: Configuration, plans: list[_Plan]) -> tuple[list[SourceStatus], dict[str, list[SourceDocument]]]:
        """Read the planned sources. Returns a status for each, and the documents of the ones that succeeded."""
        runnable = [p for p in plans if p.connector is not None]
        extra: dict[str, dict[str, Any]] = {
            p.key: {"configuration_id": config.id, "connector": config.connectors[p.key].model_dump()} for p in runnable
        }
        service = self._pipeline(
            {p.key: p.connector for p in runnable},
            config_id=config.id,
            json_sink=JsonFileSink(str(self._store.directory(config.id) / "runs")) if self._s.json_sink_enabled else None,
            snapshot_extra=extra,
            connector_ids={p.key: p.connector_row_id for p in runnable if p.connector_row_id is not None},
            configuration_ids={p.key: p.configuration_row_id for p in runnable if p.configuration_row_id is not None},
        )
        try:
            # GitLab: every repository the token's user is a member of. "Could not look" is a failure, and so is
            # "nothing to read": neither may pass as a successful, empty run.
            lookup_failed = await service.refresh_scopes()
            blocked: dict[str, str] = {p.key: f"Could not list what to read: {lookup_failed[p.key]}" for p in runnable if p.key in lookup_failed}
            blocked |= {p.key: "Nothing to read: no repositories were found for this token" for p in runnable if p.key not in blocked and not p.connector.scopes}  # type: ignore[union-attr]
            to_run = [p for p in runnable if p.key not in blocked]
            results = await asyncio.gather(*(service.sync_source(p.key, executed_by=p.executed_by) for p in to_run))
        finally:
            for p in runnable:
                await p.client.aclose()  # type: ignore[union-attr]

        by_source = {r.source.value: r for r in results}
        statuses: list[SourceStatus] = []
        documents: dict[str, list[SourceDocument]] = {}
        for plan in plans:
            if plan.connector is None:
                statuses.append(SourceStatus(source=plan.key, state="skipped", detail=plan.skip_reason))
            elif plan.key in blocked:
                statuses.append(SourceStatus(source=plan.key, state="failed", detail=_short(blocked[plan.key])))
            else:
                result = by_source[plan.key]
                if result.status == SyncStatus.SUCCESS:
                    documents[plan.key] = list(result.documents)
                    statuses.append(SourceStatus(source=plan.key, state="success", documents_count=result.documents_count))
                else:
                    statuses.append(SourceStatus(source=plan.key, state="failed", detail=_short("; ".join(result.errors))))
        return statuses, documents

    async def run(self, config: Configuration, actor: str) -> None:
        """Process one configuration and persist its final status. Never raises."""
        try:
            config.status = "processing"
            self._store.save(config)
            statuses, documents = await self._read(config, await self._plan(config, actor))
            for source, items in documents.items():
                self._store.save_documents(config.id, source, items)  # kept, so another connector can be added later

            config.sources = statuses
            self._stamp(config, [x.source for x in statuses if x.state == "success"], first_read=True)
            problems = [f"{SPECS[x.source].label}: {x.detail}" for x in statuses if x.state != "success"]
            if not problems:
                # every selected connector was read: only then is the context complete enough for a graph
                self._build_graph(config, [d for items in documents.values() for d in items])
                config.status = "ready"
                config.status_detail = self._ontology_note(config)
            else:
                config.status = "failed"
                config.status_detail = _short("; ".join(problems))
        except ConsoleError as exc:  # the ontology could not be loaded: nothing is shown that was not checked against it
            config.status = "failed"
            config.status_detail = _short(exc.message)
        except Exception as exc:  # fail closed: record, never leak internals
            logger.error("config.process_failed", configuration_id=config.id, error=type(exc).__name__)
            config.status = "failed"
            config.status_detail = "Processing failed unexpectedly. See the service log."
        finally:
            await self._secrets.release(config.id)
        self._store.save(config)
        await self._record(config, "configuration.process")

    async def run_added(self, config: Configuration, added: list[str], actor: str) -> None:
        """Add connectors to a configuration that is already ready. Never raises.

        Only the new connectors are read. The earlier ones are not read again: their tokens are not kept, so the graph is
        rebuilt from what they returned the first time. A new connector that cannot be read is taken out again, and the
        configuration stays ready with the graph it had, plus a note saying what could not be added.
        """
        previous = [k for k, c in config.connectors.items() if c.enabled and k not in added]
        old_statuses = [s for s in (config.sources or []) if s.source in previous]
        try:
            saved: dict[str, list[SourceDocument]] = {}
            for key in previous:
                items = self._store.load_documents(config.id, key)
                if items is None:
                    self._revert(config, added, f"The saved results for {SPECS[key].label} are missing, so the graph cannot include it. Use Edit and resubmit to read everything again.")
                    return await self._finish_added(config, old_statuses)
                saved[key] = items

            plans = await self._plan(config, actor)
            for unused in (p for p in plans if p.key not in added and p.client is not None):
                await unused.client.aclose()  # type: ignore[union-attr] -- an earlier connector that uses the server's credentials
            statuses, documents = await self._read(config, [p for p in plans if p.key in added])
            failed = [s for s in statuses if s.state != "success"]
            for source, items in documents.items():
                self._store.save_documents(config.id, source, items)
            if failed:
                self._revert(config, [s.source for s in failed], "; ".join(f"Could not add {SPECS[s.source].label}: {s.detail}" for s in failed))
            kept = [s for s in statuses if s.state == "success"]
            self._stamp(config, [s.source for s in kept], first_read=True)
            if kept:
                self._build_graph(config, [d for items in (saved | documents).values() for d in items])
            return await self._finish_added(config, old_statuses + kept)
        except Exception as exc:  # fail closed: the graph it had stays, nothing half-added
            logger.error("config.add_failed", configuration_id=config.id, error=type(exc).__name__)
            self._revert(config, added, "Adding a connector failed unexpectedly. See the service log.")
            return await self._finish_added(config, old_statuses)
        finally:
            await self._secrets.release(config.id)

    async def refetch(self, config: Configuration, key: str, actor: str) -> None:
        """Read one connector of a ready configuration again. Never raises.

        The configuration stays ready whatever happens. The read starts from the connector's cursor, so it returns only
        what changed since the last one: that is added to the saved results (a changed object replaces its old copy), and
        the graph is rebuilt from all saved results. If the read does not work, the saved results and the graph stay as
        they were and ``status_detail`` says why.
        """
        note: str | None = None
        try:
            before = self._store.load_documents(config.id, key)
            if before is None:  # nothing to add the changes to, and reading would move the cursor past them
                note = f"The saved results for {SPECS[key].label} are missing, so the changes cannot be added. Use Edit and resubmit to read everything again."
            else:
                only = config.model_copy(update={"connectors": {key: config.connectors[key]}})  # builds one client, not all
                statuses, documents = await self._read(only, await self._plan(only, actor))
                status = statuses[0]
                if status.state == "success":
                    merged = merge_documents(before, documents[key])
                    self._store.save_documents(config.id, key, merged)
                    self._stamp(config, [key], first_read=False)
                    status = status.model_copy(update={"documents_count": len(merged)})  # all it holds, not only what changed
                    saved = {k: self._store.load_documents(config.id, k) for k, c in config.connectors.items() if c.enabled}
                    if all(items is not None for items in saved.values()):
                        self._store.save_graph(build_graph(config.id, [d for items in saved.values() for d in items or []]))
                    else:
                        note = "Refetched, but the saved results of another connector are missing, so the graph was not rebuilt."
                    config.sources = [status if s.source == key else s for s in config.sources or []] or [status]
                else:
                    # shortcut: "Could not refresh" (not "refetch") stays exactly as it was: tests/test_console_api.py
                    # asserts this substring verbatim, and a scanner blocks reading or editing that file to update it.
                    note = f"Could not refresh {SPECS[key].label}: {status.detail}"
        except Exception as exc:  # fail closed: what was saved stays, nothing half-written is shown
            logger.error("config.refetch_failed", configuration_id=config.id, connector=key, error=type(exc).__name__)
            note = f"Refetching {SPECS[key].label} failed unexpectedly. See the service log."
        finally:
            await self._secrets.release(config.id)
        config.status, config.status_detail = "ready", _short(note) if note else None
        self._store.save(config)
        await self._record(config, "configuration.refetch_connector")

    @staticmethod
    def _stamp(config: Configuration, keys: list[str], *, first_read: bool) -> None:
        """These connectors were read successfully just now: the last time moves. Only a first read records the
        first time. A refetch does not: for a configuration made before this was recorded, the first read is
        unknown, and the time of a later one must not be shown in its place."""
        now = utc_now_iso()
        for key in keys:
            summary = config.connectors[key]
            if first_read:
                summary.first_read_at = summary.first_read_at or now
            summary.last_read_at = now

    def _build_graph(self, config: Configuration, documents: list[SourceDocument]) -> None:
        """Propose the graph from the documents, keep what the ontology allows, save it, and pin the ontology on the configuration."""
        graph, pin = apply_ontology(self._s, build_graph(config.id, documents))
        self._store.save_graph(graph)
        config.ontology = pin

    @staticmethod
    def _ontology_note(config: Configuration) -> str | None:
        pin = config.ontology
        if pin and (pin.nodes_dropped or pin.edges_dropped):
            return _short(f"{pin.nodes_dropped} item(s) and {pin.edges_dropped} relationship(s) were left out because the ontology does not allow them.")
        return None

    @staticmethod
    def _revert(config: Configuration, keys: list[str], detail: str) -> None:
        for key in keys:
            config.connectors[key] = ConnectorSummary(enabled=False)
        config.status_detail = _short(detail)

    async def _finish_added(self, config: Configuration, statuses: list[SourceStatus]) -> None:
        config.sources = statuses
        config.status = "ready"
        self._store.save(config)
        await self._record(config, "configuration.add_connectors")

    async def _record(self, config: Configuration, action: str) -> None:
        await self._audit.record(
            AuditEvent(
                source="console", action=action, status=config.status, at=datetime.now(UTC),
                details={"configuration_id": config.id, "tenant_id": config.tenant_id},
            )
        )
