"""Periodic source synchronization, one job per source and scope.

Every configured scope (JQL query, repository, space, file) gets its own
interval job calling ``SyncService.sync_source(source, scopes=[scope])``.
The same method backs the manual-trigger API routes, so "scheduled" and
"manual" are two callers of one path; SyncService's per-scope lock stops
them from running the same scope at once.
"""

from __future__ import annotations

import asyncio
import hashlib

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from config import SchedulerSettings
from sync_service import SyncService

logger = structlog.get_logger(__name__)


def job_id(source: str, scope: str) -> str:
    # Scopes can be long URLs or JQL; a short hash keeps job ids readable and unique.
    return f"sync-{source}-{hashlib.sha1(scope.encode()).hexdigest()[:10]}"


class IngestionScheduler:
    def __init__(self, sync_service: SyncService, settings: SchedulerSettings) -> None:
        self._sync_service = sync_service
        self._settings = settings
        self._scheduler = AsyncIOScheduler(timezone="UTC")
        self._changed: dict[tuple[str, str], bool] = {}  # scopes being synced after a webhook; True = changed again meanwhile
        self._tasks: set[asyncio.Task] = set()

    def _trigger(self, source: str, scope: str):
        """A cron expression for the sources that have one (Jira, Confluence), else an interval. A per-scope interval wins."""
        jitter = self._settings.jitter_seconds or None
        cron = getattr(self._settings, f"{source}_cron", "")
        if cron and f"{source}:{scope}" not in self._settings.scope_interval_minutes:
            trigger = CronTrigger.from_crontab(cron, timezone="UTC")
            trigger.jitter = jitter  # from_crontab does not take it
            return trigger, f"cron {cron}"
        minutes = self._interval_minutes(source, scope)
        return IntervalTrigger(minutes=minutes, jitter=jitter), f"every {minutes} min"

    def _interval_minutes(self, source: str, scope: str) -> int:
        """Per-scope override if configured, else the source's default interval."""
        override = self._settings.scope_interval_minutes.get(f"{source}:{scope}")
        if override:
            return int(override)
        return int(getattr(self._settings, f"{source}_interval_minutes", 60))

    def _register_jobs(self) -> None:
        """One interval job per source and scope. Safe to call again: new scopes get jobs, gone ones lose theirs."""
        wanted: set[str] = set()
        for source in self._sync_service.available_sources:
            scopes = self._sync_service.scopes(source)
            if not scopes:
                logger.info("scheduler.no_scopes", source=source)
            for scope in scopes:
                trigger, schedule = self._trigger(source, scope)
                wanted.add(job_id(source, scope))
                self._scheduler.add_job(
                    self._sync_service.sync_source,
                    trigger=trigger,
                    args=[source],
                    kwargs={"scopes": [scope]},
                    id=job_id(source, scope),
                    name=f"{source}: {scope}",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
                logger.info("scheduler.job_registered", source=source, scope=scope, schedule=schedule)
        for job in self._scheduler.get_jobs():
            if job.id.startswith("sync-") and job.id not in wanted:
                self._scheduler.remove_job(job.id)
                logger.info("scheduler.job_removed", job=job.name)

    async def _refresh(self) -> None:
        await self._sync_service.refresh_scopes()
        self._register_jobs()

    def start(self) -> None:
        if not self._settings.enabled:
            logger.info("scheduler.disabled")
            return

        self._register_jobs()
        if self._sync_service.has_dynamic_scopes:
            self._scheduler.add_job(
                self._refresh,
                trigger=IntervalTrigger(minutes=self._settings.scope_refresh_minutes),
                id="refresh-scopes",
                name="refresh scopes",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )

        self._scheduler.start()

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    def scope_changed(self, source: str, scope: str) -> None:
        """A webhook said this scope changed: sync it in the background. Events that arrive while it is syncing
        make it run once more afterwards, so a burst of pushes costs one extra run, not one per push."""
        key = (source, scope)
        if key in self._changed:
            self._changed[key] = True
            return
        self._changed[key] = False
        task = asyncio.create_task(self._sync_until_quiet(source, scope))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _sync_until_quiet(self, source: str, scope: str) -> None:
        key = (source, scope)
        try:
            while True:
                self._changed[key] = False
                try:
                    await self._sync_service.sync_source(source, scopes=[scope])
                except Exception as exc:  # noqa: BLE001 -- the interval job is the safety net; a webhook run must not crash the loop
                    logger.error("scheduler.webhook_sync_failed", source=source, scope=scope, error=type(exc).__name__)
                if not self._changed[key]:
                    return
        finally:
            self._changed.pop(key, None)

    async def trigger_now(self, source: str, scopes: list[str] | None = None):
        """Manual trigger: runs the same job function immediately, out of band."""
        return await self._sync_service.sync_source(source, scopes=scopes)
