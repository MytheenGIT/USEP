from config import JiraSettings, SchedulerSettings


def test_a_blank_source_setting_falls_back_to_its_default(monkeypatch):
    # A .env template line left blank (USEP_INGESTION_JIRA_ENABLED=) must not crash startup.
    monkeypatch.setenv("USEP_INGESTION_JIRA_ENABLED", "")
    monkeypatch.setenv("USEP_INGESTION_JIRA_PAGE_SIZE", "")
    assert JiraSettings().enabled is False  # the field's own default
    assert JiraSettings().page_size == 50


def test_a_blank_scheduler_cron_still_means_use_the_interval_instead(monkeypatch):
    # Unlike the source settings, a blank cron here is a real value, not "unset": it must not be replaced
    # by the field's default cron string.
    monkeypatch.setenv("USEP_INGESTION_SCHEDULER_JIRA_CRON", "")
    assert SchedulerSettings().jira_cron == ""


def test_a_stored_run_snapshot_never_carries_a_credential():
    from config import JiraSettings, public_settings

    stored = public_settings(JiraSettings(api_token="SECRET-XYZ", email="a@b.co", project_keys="PAY"))
    assert "SECRET-XYZ" not in str(stored)
    assert stored["project_keys"] == ["PAY"] and stored["email"] == "a@b.co"


async def test_run_records_are_listed_only_for_their_own_tenant(tmp_path):
    import uuid
    from datetime import UTC, datetime

    from common.source_document import SourceType
    from common.sync_models import SyncResult, SyncStatus
    from db.base import create_engine, create_session_factory, create_tables
    from db.repository import SyncRunRepository

    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/runs.db")
    await create_tables(engine)
    sf = create_session_factory(engine)
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    now = datetime.now(UTC)

    def result() -> SyncResult:
        return SyncResult(source=SourceType.JIRA, status=SyncStatus.SUCCESS, started_at=now, finished_at=now)

    await SyncRunRepository(sf, mine).record(result())
    await SyncRunRepository(sf, theirs).record(result())

    assert len(await SyncRunRepository(sf, mine).list_recent()) == 1
    assert len(await SyncRunRepository(sf, theirs).list_recent()) == 1
    await engine.dispose()
