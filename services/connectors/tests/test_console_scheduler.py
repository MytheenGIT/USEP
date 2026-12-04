"""The Settings page's schedule: what the admin saves becomes cron jobs that refetch the configurations."""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest
from apscheduler.triggers.cron import CronTrigger

from console_api.models import Configuration, ConnectorSummary
from console_api.scheduler_store import SchedulerSettingsStore
from console_api.scheduling import JOB_PREFIX, ConsoleScheduler
from console_api.store import ConfigurationStore
from tests.fakes.config_store import sqlite_store
from db.base import create_engine, create_session_factory, create_tables
from tests.test_console_api import _auth, _make_client

TENANT = str(uuid.uuid4())
ALL = ["ado", "jira", "confluence", "gitlab", "github", "servicenow", "figma"]


class _Secrets:
    def __init__(self, persistent: bool) -> None:
        self.persistent = persistent


class _Processor:
    """Records each refetch, and what was on disk while it ran (the Refetch button's busy state)."""

    def __init__(self, store: ConfigurationStore, fail_for: tuple[str, ...] = (), pause: float = 0, pause_for: tuple[str, ...] | None = None) -> None:
        self.store, self.fail_for, self.pause, self.pause_for = store, fail_for, pause, pause_for
        self.calls: list[tuple[str, str]] = []
        self.status_while_running: dict[str, str] = {}

    async def refetch(self, config: Configuration, key: str, actor: str) -> None:
        self.calls.append((config.id, key))
        self.status_while_running[config.id] = (await self.store.get(TENANT, config.id)).status
        if self.pause_for is None or config.id in self.pause_for:
            await asyncio.sleep(self.pause)
        if config.id in self.fail_for:
            raise RuntimeError("boom")
        config.status = "ready"
        await self.store.save(config)


async def _config(store, *, status="ready", **connectors: str | None) -> Configuration:
    """connectors: name -> credentials mode ("server" or "provided"), or None for a connector that is switched off."""
    config = Configuration(
        id=str(uuid.uuid4()), tenant_id=TENANT, name="c", status=status, created_at="2026-01-01T00:00:00Z", created_by="admin",
        connectors={k: ConnectorSummary(enabled=v is not None, credentials=v or "none") for k, v in connectors.items()},
    )
    await store.save(config)
    return config


@pytest.fixture
async def make(tmp_path):
    started: list[ConsoleScheduler] = []

    async def build(secrets_persistent=True, **processor_kw):
        store = await sqlite_store(tmp_path)
        processor = _Processor(store, **processor_kw)
        scheduler = ConsoleScheduler(store, processor, _Secrets(secrets_persistent), TENANT)
        scheduler.start()
        started.append(scheduler)
        return scheduler, store, processor

    yield build
    for scheduler in started:
        scheduler.shutdown()


def _jobs(scheduler: ConsoleScheduler) -> dict[str, str]:
    return {j.id.removeprefix(JOB_PREFIX): str(j.trigger) for j in scheduler._scheduler.get_jobs()}


def _trigger(expression: str) -> str:
    return str(CronTrigger.from_crontab(expression, timezone="UTC"))


async def test_saving_a_schedule_makes_one_job_per_connector_with_that_cron(make) -> None:
    scheduler, _, _ = await make()

    scheduler.apply(True, {"jira": "*/15 * * * *", "github": "0 2 * * *"})

    assert _jobs(scheduler) == {"jira": _trigger("*/15 * * * *"), "github": _trigger("0 2 * * *")}


async def test_a_new_save_replaces_the_jobs_and_turning_it_off_removes_them_all(make) -> None:
    scheduler, _, _ = await make()
    scheduler.apply(True, {"jira": "*/15 * * * *", "github": "0 2 * * *"})

    scheduler.apply(True, {"jira": "0 1 * * *"})
    assert _jobs(scheduler) == {"jira": _trigger("0 1 * * *")}  # github's job is gone, jira's has the new time

    scheduler.apply(False, {"jira": "0 1 * * *"})
    assert _jobs(scheduler) == {}


async def test_a_bad_expression_is_skipped_and_the_others_still_run(make) -> None:
    scheduler, _, _ = await make()

    scheduler.apply(True, {"jira": "not a cron", "github": "0 2 * * *"})

    assert list(_jobs(scheduler)) == ["github"]


async def test_a_run_refetches_only_the_ready_configurations_that_use_that_connector(make) -> None:
    scheduler, store, processor = await make()
    uses = await _config(store, github="server", jira="server")
    off = await _config(store, github=None, jira="server")  # github is switched off in it
    other = await _config(store, jira="server")  # does not have github at all
    busy = await _config(store, status="processing", github="server")  # the admin pressed Refetch
    failed = await _config(store, status="failed", github="server")

    await scheduler._run("github")

    assert processor.calls == [(uses.id, "github")]
    assert processor.status_while_running[uses.id] == "processing"  # the Refetch button is held off while it reads
    assert {off.id, other.id, busy.id, failed.id}.isdisjoint(processor.status_while_running)
    assert (await store.get(TENANT, busy.id)).status == "processing"  # left exactly as it was


async def test_a_typed_token_is_not_used_when_the_vault_does_not_keep_it(make) -> None:
    scheduler, store, processor = await make(secrets_persistent=False)
    config = await _config(store, github="provided", jira="server")

    await scheduler._run("github")
    assert processor.calls == []  # the token was dropped after the first run: nothing to read with
    assert (await store.get(TENANT, config.id)).status == "ready"  # and no warning is written on every tick

    await scheduler._run("jira")
    assert processor.calls == [(config.id, "jira")]  # server credentials need no vault


async def test_a_typed_token_is_used_when_the_vault_keeps_it(make) -> None:
    scheduler, store, processor = await make(secrets_persistent=True)
    config = await _config(store, github="provided")

    await scheduler._run("github")

    assert processor.calls == [(config.id, "github")]


async def test_one_configuration_failing_does_not_stop_the_others(make) -> None:
    scheduler, store, processor = await make()
    first = await _config(store, github="server")
    second = await _config(store, github="server")
    processor.fail_for = (first.id, second.id)[:1]

    await scheduler._run("github")

    assert {c for c, _ in processor.calls} == {first.id, second.id}


async def test_two_connectors_due_together_both_get_to_refetch_a_configuration_that_uses_both(make) -> None:
    scheduler, store, processor = await make(pause=0.02)
    config = await _config(store, github="server", jira="server")

    await asyncio.gather(scheduler._run("jira"), scheduler._run("github"))

    assert sorted(processor.calls) == sorted([(config.id, "jira"), (config.id, "github")])


async def test_a_slow_configuration_does_not_delay_an_unrelated_configuration(make) -> None:
    scheduler, store, processor = await make()
    slow = await _config(store, jira="server")
    fast = await _config(store, github="server")
    processor.pause, processor.pause_for = 0.3, (slow.id,)

    start = time.monotonic()
    slow_task = asyncio.create_task(scheduler._run("jira"))
    await asyncio.sleep(0.05)  # let jira's refetch of the slow configuration begin and enter its pause
    await scheduler._run("github")
    fast_elapsed = time.monotonic() - start
    await slow_task

    assert (fast.id, "github") in processor.calls
    assert fast_elapsed < 0.3  # github's refetch of an unrelated configuration was not held up behind it


async def test_a_restart_during_a_refetch_puts_a_finished_configuration_back_to_ready(tmp_path) -> None:
    store = await sqlite_store(tmp_path)
    refetching = await _config(store, status="processing", jira="server")  # was ready, and being refetched
    await store.save_documents(refetching.id, "jira", [])
    first_read = await _config(store, status="processing", jira="server")  # never finished: no saved results
    adding = await _config(store, status="processing", jira="server", github="server")  # a new connector had no results yet
    await store.save_documents(adding.id, "jira", [])

    await store.mark_interrupted()

    assert (await store.get(TENANT, refetching.id)).status == "ready"
    assert "unchanged" in (await store.get(TENANT, refetching.id)).status_detail
    assert (await store.get(TENANT, first_read.id)).status == "failed"
    assert (await store.get(TENANT, adding.id)).status == "failed"


def test_saving_in_the_settings_page_changes_the_running_jobs(tmp_path, monkeypatch) -> None:
    body = {"enabled": True, "cron": {k: "*/15 * * * *" for k in ALL}}
    with _make_client(tmp_path, monkeypatch) as c:
        headers = _auth(c)
        assert c.put("/api/settings/scheduler", json=body, headers=headers).status_code == 200
        assert _jobs(c.app.state.console_scheduler) == {k: _trigger("*/15 * * * *") for k in ALL}

        bad = c.put("/api/settings/scheduler", json={"enabled": True, "cron": {**body["cron"], "jira": "nope"}}, headers=headers)
        assert bad.status_code == 422  # refused, and the running jobs are untouched
        assert _jobs(c.app.state.console_scheduler)["jira"] == _trigger("*/15 * * * *")

        assert c.put("/api/settings/scheduler", json={**body, "enabled": False}, headers=headers).status_code == 200
        assert _jobs(c.app.state.console_scheduler) == {}


async def test_the_saved_choice_is_applied_again_after_a_restart(make, tmp_path) -> None:
    url, tenant = f"sqlite+aiosqlite:///{tmp_path}/settings.db", uuid.uuid4()
    engine = create_engine(url)
    await create_tables(engine)
    await SchedulerSettingsStore(create_session_factory(engine)).save(tenant, True, {k: "0 2 * * *" for k in ALL})
    await engine.dispose()  # the service stops

    engine = create_engine(url)  # and starts again: what main.py does at start-up
    enabled, cron = await SchedulerSettingsStore(create_session_factory(engine)).get(tenant, ALL)
    scheduler, _, _ = await make()
    scheduler.apply(enabled, cron)
    await engine.dispose()

    assert _jobs(scheduler) == {k: _trigger("0 2 * * *") for k in ALL}
