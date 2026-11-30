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
