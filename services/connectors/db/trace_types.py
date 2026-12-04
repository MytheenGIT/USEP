"""Which trace type (the ``trace_type`` table, seeded in seed_usep_defaults.sql) an audit action belongs to.

The Logs page shows the name, so every audit row gets one when it is written, and rows written before this was
recorded are resolved from their action when they are read (the audit table is append-only, so they cannot be updated).
An action that belongs to no area (the service starting or stopping, HTTP requests) has no trace type and shows as "System".
"""

from __future__ import annotations

TRACE_CONNECTOR_ACTIVITY = "CONNECTOR_ACTIVITY"
TRACE_CONNECTORS = "CONNECTORS"
TRACE_CONFIGURATION = "CONFIGURATION"
TRACE_USER = "USER"
TRACE_TENANT = "TENANT"
TRACE_SCHEDULER = "SCHEDULER"


def trace_type_for(action: str) -> str | None:
    if action.startswith("connector_activity."):
        return TRACE_CONNECTOR_ACTIVITY
    if action.startswith("auth."):
        return TRACE_USER
    if action.startswith(("configuration.", "graph.")):
        return TRACE_CONFIGURATION
    if action.startswith("organization."):
        return TRACE_TENANT
    if action.startswith("settings.scheduler"):
        return TRACE_SCHEDULER
    if action.startswith(("connector.", "sync", "object.", "snapshot", "normalize")):
        return TRACE_CONNECTORS
    return None
