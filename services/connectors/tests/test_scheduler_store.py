from console_api.scheduler_store import resolve_cron_settings, validate_cron_settings


def test_valid_cron_expressions_pass_through():
    values, errors = validate_cron_settings({"jira": "*/30 * * * *", "github": "0 2 * * *"}, ["jira", "github"])
    assert values == {"jira": "*/30 * * * *", "github": "0 2 * * *"}
    assert errors == {}


def test_a_missing_or_malformed_expression_is_reported_per_connector():
    values, errors = validate_cron_settings({"jira": "", "github": "not a cron"}, ["jira", "github"])
    assert values == {}
    assert set(errors) == {"cron.jira", "cron.github"}


def test_turning_automatic_updates_off_is_never_blocked_by_a_bad_expression():
    cron, errors = resolve_cron_settings(False, {"jira": "not a cron", "github": ""}, ["jira", "github"])
    assert errors == {}
    assert cron == {"jira": "not a cron", "github": ""}  # kept as typed, not reset, not validated


def test_turning_automatic_updates_on_still_validates():
    cron, errors = resolve_cron_settings(True, {"jira": "not a cron", "github": "0 2 * * *"}, ["jira", "github"])
    assert set(errors) == {"cron.jira"}
    assert cron == {"github": "0 2 * * *"}
