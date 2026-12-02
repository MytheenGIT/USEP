from __future__ import annotations

from common.source_document import SourceType
from config import SchedulerSettings
from scheduler import IngestionScheduler, job_id
from sync_service import SyncService
from tests.conftest import FakeConnector


async def test_one_job_per_source_and_scope(cursor_manager, raw_payload_writer, audit_writer) -> None:
    service = SyncService(
        connectors={"jira": FakeConnector(SourceType.JIRA, [], scopes=["project = A", "project = B"])},
        cursor_manager=cursor_manager,
        writer_factory=lambda _connector_activity_id, _audit, **_kw: raw_payload_writer,
        audit_writer_factory=lambda _connector_activity_id: audit_writer,
    )
    scheduler = IngestionScheduler(service, SchedulerSettings(jira_cron="", jira_interval_minutes=15))
    scheduler.start()
    try:
        jobs = {job.id: job for job in scheduler._scheduler.get_jobs()}
        assert set(jobs) == {job_id("jira", "project = A"), job_id("jira", "project = B")}
        assert jobs[job_id("jira", "project = B")].kwargs == {"scopes": ["project = B"]}
    finally:
        scheduler.shutdown()


async def test_scope_interval_override(cursor_manager, raw_payload_writer, audit_writer) -> None:
    service = SyncService(
        connectors={"jira": FakeConnector(SourceType.JIRA, [], scopes=["project = A", "project = B"])},
        cursor_manager=cursor_manager,
        writer_factory=lambda _connector_activity_id, _audit, **_kw: raw_payload_writer,
        audit_writer_factory=lambda _connector_activity_id: audit_writer,
    )
    settings = SchedulerSettings(jira_cron="", jira_interval_minutes=30, scope_interval_minutes={"jira:project = A": 5})
    scheduler = IngestionScheduler(service, settings)
    scheduler.start()
    try:
        jobs = {job.id: job for job in scheduler._scheduler.get_jobs()}
        assert jobs[job_id("jira", "project = A")].trigger.interval.total_seconds() == 5 * 60
        assert jobs[job_id("jira", "project = B")].trigger.interval.total_seconds() == 30 * 60
    finally:
        scheduler.shutdown()


def _service(source: SourceType, scopes, cursor_manager, raw_payload_writer, audit_writer) -> SyncService:
    return SyncService(
        connectors={source.value: FakeConnector(source, [], scopes=scopes)},
        cursor_manager=cursor_manager,
        writer_factory=lambda _connector_activity_id, _audit, **_kw: raw_payload_writer,
        audit_writer_factory=lambda _connector_activity_id: audit_writer,
    )


async def test_jira_and_confluence_run_on_cron_and_others_on_an_interval(cursor_manager, raw_payload_writer, audit_writer) -> None:
    from apscheduler.triggers.cron import CronTrigger

    service = SyncService(
        connectors={
            "jira": FakeConnector(SourceType.JIRA, [], scopes=["project = A"]),
            "confluence": FakeConnector(SourceType.CONFLUENCE, [], scopes=["ENG"]),
            "github": FakeConnector(SourceType.GITHUB, [], scopes=["acme/app"]),
        },
        cursor_manager=cursor_manager,
        writer_factory=lambda _connector_activity_id, _audit, **_kw: raw_payload_writer,
        audit_writer_factory=lambda _connector_activity_id: audit_writer,
    )
    scheduler = IngestionScheduler(service, SchedulerSettings(jira_cron="15 6 * * 1-5", confluence_cron="0 2 * * *"))
    scheduler.start()
    try:
        jobs = {job.id: job for job in scheduler._scheduler.get_jobs()}
        jira, confluence, github = (jobs[job_id(s, scope)].trigger for s, scope in [("jira", "project = A"), ("confluence", "ENG"), ("github", "acme/app")])
        assert isinstance(jira, CronTrigger) and str(jira.fields[6]) == "15" and str(jira.fields[5]) == "6" and str(jira.fields[4]) == "1-5"
        assert isinstance(confluence, CronTrigger) and str(confluence.fields[5]) == "2"
        assert github.interval.total_seconds() == 30 * 60
    finally:
        scheduler.shutdown()


def test_a_bad_cron_expression_is_refused_at_start() -> None:
    import pytest

    with pytest.raises(ValueError):
        SchedulerSettings(jira_cron="every day")


async def test_webhook_events_during_a_sync_cost_one_extra_run(cursor_manager, raw_payload_writer, audit_writer) -> None:
    import asyncio

    service = _service(SourceType.GITLAB, ["acme/app"], cursor_manager, raw_payload_writer, audit_writer)
    scheduler = IngestionScheduler(service, SchedulerSettings())
    started, release, runs = asyncio.Event(), asyncio.Event(), []

    async def slow_sync(source, scopes=None):
        runs.append(scopes)
        started.set()
        await release.wait()

    service.sync_source = slow_sync  # type: ignore[method-assign]
    scheduler.scope_changed("gitlab", "acme/app")
    await started.wait()
    for _ in range(5):  # a burst of pushes while the first sync runs
        scheduler.scope_changed("gitlab", "acme/app")
    release.set()
    await asyncio.gather(*scheduler._tasks)

    assert runs == [["acme/app"], ["acme/app"]]
    assert scheduler._changed == {}
