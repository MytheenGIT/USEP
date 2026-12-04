"""Each audit action is named with the area it belongs to, so the Logs page can show it."""

import pytest
from db.trace_types import trace_type_for


@pytest.mark.parametrize(
    ("action", "area"),
    [
        ("auth.login", "USER"),
        ("configuration.create", "CONFIGURATION"),
        ("graph.read", "CONFIGURATION"),
        ("organization.save", "TENANT"),
        ("settings.scheduler.save", "SCHEDULER"),
        ("connector.test", "CONNECTORS"),
        ("sync_scope", "CONNECTORS"),
        ("object.imported", "CONNECTORS"),
        ("connector_activity.finish", "CONNECTOR_ACTIVITY"),
        ("service.start", None),
        ("http.request", None),
    ],
)
def test_each_action_names_its_area(action: str, area: str | None) -> None:
    assert trace_type_for(action) == area
