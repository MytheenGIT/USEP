"""Runs the Settings page's schedule: one cron job per connector. When one fires, that connector is read again for
every ready configuration that uses it, exactly as the Refetch button does, so each read starts from the connector's
cursor and fetches only what changed since the last one.

The saved choices live in Postgres (``SchedulerSettingsStore``); ``apply`` makes the jobs match them, at start-up and
whenever the admin saves.

shortcut: jobs live in this process only, so run one service instance; two would each fire every job. Move the
jobs to a shared job store (or a lock in Postgres) before running more than one.
"""

from __future__ import annotations

import asyncio

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from console_api.processor import ConfigProcessor
from console_api.store import ConfigurationStore

logger = structlog.get_logger(__name__)

JOB_PREFIX = "console-refetch-"


class ConsoleScheduler:
    def __init__(self, store: ConfigurationStore, processor: ConfigProcessor, secrets, tenant_id: str) -> None:
        self._store = store
        self._processor = processor
        self._secrets = secrets
        self._tenant_id = tenant_id
        self._scheduler = AsyncIOScheduler(timezone="UTC")
        # One lock per configuration, made the first time it is needed: two connectors due in the same minute
        # both want a configuration that uses them both, and the second would find it busy and skip it, every
        # time. Scoped to the configuration (not one lock for everything) so a slow read in one configuration
        # never delays an unrelated one.
        self._locks: dict[str, asyncio.Lock] = {}

    def apply(self, enabled: bool, cron: dict[str, str]) -> None:
        """Make the jobs match the saved settings: remove all of them, then add one per connector if updates are on."""
        for job in self._scheduler.get_jobs():
            if job.id.startswith(JOB_PREFIX):
                job.remove()
        if not enabled:
            logger.info("console_scheduler.off")
            return
        for connector, expression in cron.items():
            try:
                trigger = CronTrigger.from_crontab(expression, timezone="UTC")
            except ValueError as exc:
                logger.warning("console_scheduler.bad_cron", connector=connector, error=str(exc))
                continue
            self._scheduler.add_job(
                self._run,
                trigger=trigger,
                args=[connector],
                id=f"{JOB_PREFIX}{connector}",
                name=f"refetch {connector}",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,  # a busy moment must not silently drop a run
            )
            logger.info("console_scheduler.job", connector=connector, cron=expression)

    def start(self) -> None:
        self._scheduler.start()

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    async def _run(self, connector: str) -> None:
        for config in await self._store.list(self._tenant_id):
            summary = config.connectors.get(connector)
            if not (summary and summary.enabled):
                continue  # does not use this connector: skip before touching its lock, so it is never held up by it
            async with self._locks.setdefault(config.id, asyncio.Lock()):
                try:
                    await self._refetch_one(config.id, connector)
                except Exception as exc:  # noqa: BLE001 -- one configuration's problem must not stop the others
                    logger.error("console_scheduler.refetch_failed", configuration_id=config.id, connector=connector, error=type(exc).__name__)

    async def _refetch_one(self, config_id: str, connector: str) -> None:
        config = await self._store.get(self._tenant_id, config_id)  # read again: it may have changed while this waited for the lock
        summary = config.connectors.get(connector) if config else None
        if config is None or summary is None or not summary.enabled or config.status != "ready":
            return  # no longer using it, or busy (the admin pressed Refetch): the next time will do
        if not (summary.credentials == "server" or (summary.credentials == "provided" and self._secrets.persistent)):
            logger.info("console_scheduler.skipped", configuration_id=config_id, connector=connector, reason="typed credentials are not kept without the vault")
            return
        # No await between the check above and this save, so the Refetch button cannot start a second read of it.
        config.status, config.status_detail = "processing", None
        await self._store.save(config)
        logger.info("console_scheduler.refetch", configuration_id=config_id, connector=connector)
        await self._processor.refetch(config, connector, "scheduler")
