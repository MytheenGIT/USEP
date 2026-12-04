"""Bridges the console's per-source connectors to the new data model (``db/init_usep_schema.sql``): a ``connector``
row per configured source, a ``configuration`` row for its settings, a ``connector_activity`` row per sync, a
``schedule`` row recording whether that sync was a full or an incremental read, and an ``audit_log`` row for its
outcome.

Those tables are created only by the init script, which runs only against Postgres -- a SQLite test database
never has them. So every method here is a no-op (returns ``None`` / does nothing) when ``enabled`` is False,
which the caller sets from ``engine.dialect.name == "postgresql"``.

shortcut: a connector is matched by (type, tenant, url, project_id, user_email) with a plain SELECT-then-INSERT,
not a unique constraint, so two concurrent first-time runs of the same connector could each insert a row. The
console processes one configuration at a time, so this is not reachable today; add a unique index and
``ON CONFLICT`` before this is used from anywhere concurrent. The same shortcut applies to ``get_or_create_user``.

Assumption worth confirming: the sheet's ``schedule`` table is read here as "was this one sync full or
incremental", not the admin's cron settings (those already have their own table, ``console_scheduler_settings``,
and their own page). A sync counts as full when it is the first ``connector_activity`` ever recorded for that
connector; every one after is incremental. Tell me if ``schedule`` is meant to mean something else.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from db.ports_sql import audit_hash
from db.trace_types import trace_type_for
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from usep.core.ids import new_id

# The Logs table's sortable columns, by the name the page uses.
SORT_COLUMNS = {
    "when": "created_at",
    "event": "action",
    "connector": "connector_type",
    "status": "status",
    "created_by": "created_by",
    "details": "details_text",
}


def _contains(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _audit_conditions(connector: str | None, authentication: bool, filters: dict[str, str]) -> tuple[list[str], dict]:
    conditions: list[str] = []
    params: dict = {}
    if authentication:  # the sign-in and sign-out events
        conditions.append("action LIKE 'auth.%'")
    connector = connector or filters.get("connector")
    if connector:
        conditions.append("(UPPER(connector_type) = :cu OR jsonb_exists(COALESCE(details->'connectors', '[]'::jsonb), :ck))")
        params.update(cu=connector.upper(), ck=connector.lower())
    if filters.get("when_from"):
        conditions.append("created_at >= :wf")
        params["wf"] = _day_start(filters["when_from"])
    if filters.get("when_to"):
        conditions.append("created_at < :wt")
        params["wt"] = _day_start(filters["when_to"]) + timedelta(days=1)
    for key, column in (("event", "action"), ("created_by", "created_by"), ("details", "details_text")):
        if filters.get(key):
            conditions.append(f"{column} ILIKE :f_{key}")
            params[f"f_{key}"] = _contains(filters[key])
    if filters.get("status"):  # an exact state from the status table; stored case varies, so compare without case
        conditions.append("UPPER(status) = :f_status")
        params["f_status"] = filters["status"].upper()
    return conditions, params


def _day_start(iso_day: str) -> datetime:
    """A date from the Logs filters (YYYY-MM-DD) as the start of that day, UTC."""
    return datetime.fromisoformat(iso_day).replace(tzinfo=UTC)


# The connector a row belongs to: its activity's connector type, else the connector named in its details or source.
_CONNECTOR_TYPE_SQL = (
    "COALESCE(ct.ct_type, UPPER(a.al_details->>'connector'), "
    "CASE WHEN LOWER(a.al_source) IN ('jira','confluence','gitlab','github','servicenow','figma','ado') THEN UPPER(a.al_source) END)"
)


class ConnectorRegistry:
    def __init__(self, session_factory: async_sessionmaker, enabled: bool, app_version: str = "") -> None:
        self._sf = session_factory
        self.enabled = enabled
        self._app_version = app_version
        self._ensured_tenants: set[UUID] = set()

    async def _ensure_tenant(self, tenant_id: UUID) -> UUID:
        """Creates the tenant row on first use. Its id is the tenant id itself (every id is a UUID)."""
        if tenant_id not in self._ensured_tenants:
            async with self._sf() as session:
                await session.execute(
                    text("INSERT INTO tenant (id, t_name) VALUES (:id, :n) ON CONFLICT (id) DO NOTHING"),
                    {"id": tenant_id, "n": str(tenant_id)},
                )
                await session.commit()
            self._ensured_tenants.add(tenant_id)
        return tenant_id

    async def get_or_create_user(self, tenant_id: UUID, username: str) -> UUID | None:
        """One row per console sign-in name. This does not become how sign-in works: the console still checks the
        admin's username and password against the server's own settings, never this table, and ``u_password``
        stays null for the account it creates here -- there is no hash to store."""
        if not self.enabled or not username:
            return None
        tenant_row_id = await self._ensure_tenant(tenant_id)
        email = f"{username}@console.local"  # shortcut: the console has no real email for its one built-in admin
        async with self._sf() as session:
            row = (await session.execute(text("SELECT id FROM users WHERE u_email = :e"), {"e": email})).first()
            if row is None:
                admin_role = (await session.execute(text("SELECT id FROM groups WHERE role_type = 'ADMIN'"))).first()
                row = (
                    await session.execute(
                        text(
                            "INSERT INTO users (u_firstname, u_tenant_id, u_email, u_role) "
                            "VALUES (:n, :tn, :e, :r) RETURNING id"
                        ),
                        {"n": username, "tn": tenant_row_id, "e": email, "r": admin_role[0] if admin_role else None},
                    )
                ).first()
                await session.commit()
            return row[0]

    async def get_or_create_connector(
        self,
        *,
        tenant_id: UUID,
        connector_type: str,
        url: str | None,
        project_id: str | None,
        query: str | None,
        user_email: str | None,
        repo_list: list[str],
        encrypted_password: str | None,
    ) -> UUID | None:
        """Returns the ``connector.id`` row for this source, creating or updating it. ``None`` when disabled."""
        if not self.enabled:
            return None
        url = url.rstrip("/") if url else url  # https://x.atlassian.net/ and https://x.atlassian.net are one connection
        tenant_row_id = await self._ensure_tenant(tenant_id)
        async with self._sf() as session:
            type_row = (
                await session.execute(text("SELECT ct_id FROM connector_type WHERE ct_type = :t"), {"t": connector_type.upper()})
            ).first()
            if type_row is None:
                raise ValueError(f"unknown connector_type {connector_type!r} -- is the schema script up to date?")
            type_id = type_row[0]
            existing = (
                await session.execute(
                    text(
                        "SELECT id FROM connector WHERE ct_id = :t AND connector_tenant_id = :tn "
                        "AND coalesce(connector_url, '') = :u AND coalesce(connector_project_id, '') = :p "
                        "AND coalesce(connector_user_email, '') = :e"
                    ),
                    {"t": type_id, "tn": tenant_row_id, "u": url or "", "p": project_id or "", "e": user_email or ""},
                )
            ).first()
            params = {
                "t": type_id, "pw": encrypted_password, "u": url, "p": project_id, "q": query,
                "e": user_email, "r": repo_list, "tn": tenant_row_id,
            }
            if existing is not None:
                connector_id = existing[0]
                await session.execute(
                    text(
                        "UPDATE connector SET connector_password = :pw, connector_query = :q, "
                        "connector_repo_list = :r WHERE id = :id"
                    ),
                    {**params, "id": connector_id},
                )
            else:
                row = (
                    await session.execute(
                        text(
                            "INSERT INTO connector (ct_id, connector_password, connector_url, "
                            "connector_project_id, connector_query, connector_user_email, connector_repo_list, "
                            "connector_tenant_id) VALUES (:t, :pw, :u, :p, :q, :e, :r, :tn) RETURNING id"
                        ),
                        params,
                    )
                ).first()
                connector_id = row[0]
            await session.commit()
            return connector_id

    async def record_configuration(self, connector_row_id: UUID | None, user_row_id: UUID | None, settings: dict) -> UUID | None:
        """One ``configuration`` row per connector, holding its current settings (targets, queries, auth method) as
        JSON text under the ``INGESTION`` config type. Updated in place -- a configuration edited and resubmitted
        gets a new connector row (see ``get_or_create_connector``), so this never needs more than one row each."""
        if not self.enabled or connector_row_id is None:
            return None
        value = json.dumps(settings, sort_keys=True)
        async with self._sf() as session:
            ingestion_type = (await session.execute(text("SELECT cf_id FROM config_type WHERE cf_type = 'INGESTION'"))).first()
            existing = (
                await session.execute(
                    text("SELECT id FROM configuration WHERE configuration_connector_id = :c"), {"c": connector_row_id}
                )
            ).first()
            params = {"c": connector_row_id, "u": user_row_id, "v": value, "ct": ingestion_type[0] if ingestion_type else None}
            if existing is not None:
                await session.execute(
                    text(
                        "UPDATE configuration SET configuration_user_id = :u, configuration_cf_value = :v, "
                        "configuration_cf_id = :ct WHERE id = :id"
                    ),
                    {**params, "id": existing[0]},
                )
                configuration_id = existing[0]
            else:
                row = (
                    await session.execute(
                        text(
                            "INSERT INTO configuration (configuration_connector_id, configuration_user_id, "
                            "configuration_cf_value, configuration_cf_id) VALUES (:c, :u, :v, :ct) RETURNING id"
                        ),
                        params,
                    )
                ).first()
                configuration_id = row[0]
            await session.commit()
            return configuration_id

    async def start_activity(self, connector_row_id: UUID | None, executed_by: UUID | None = None) -> tuple[UUID | None, bool]:
        """Call at the start of a sync. Returns ``(connector_activity.ca_id, is_first_activity_for_this_connector)``;
        both are meaningless (``None``, ``False``) when there is no connector row to attach the run to (disabled,
        or a run started outside the console)."""
        if not self.enabled or connector_row_id is None:
            return None, False
        now = datetime.now(UTC)
        async with self._sf() as session:
            prior = (
                await session.execute(
                    text("SELECT count(*) FROM connector_activity WHERE ca_connector_id = :c"), {"c": connector_row_id}
                )
            ).scalar_one()
            row = (
                await session.execute(
                    text(
                        "INSERT INTO connector_activity (ca_connector_id, ca_start_time, ca_executed_start_time, "
                        "ca_status_name, ca_executed_by) VALUES (:c, :s, :s, 'IN_PROGRESS', :by) RETURNING ca_id"
                    ),
                    {"c": connector_row_id, "s": now, "by": executed_by},
                )
            ).first()
            await session.execute(
                text("UPDATE connector SET connector_status_name = 'IN_PROGRESS' WHERE id = :c"), {"c": connector_row_id}
            )
            await session.commit()
            return row[0], prior == 0

    async def finish_activity(
        self,
        activity_row_id: UUID | None,
        *,
        status: str,
        message: str | None,
        size: int | None,
        hash_key: str | None,
        tenant_id: UUID | None = None,
        configuration_row_id: UUID | None = None,
        is_first: bool = False,
        executed_by: UUID | None = None,
    ) -> None:
        if not self.enabled or activity_row_id is None:
            return
        if tenant_id is not None:
            await self._ensure_tenant(tenant_id)  # before this session, so the audit row's tenant foreign key resolves
        now = datetime.now(UTC)
        async with self._sf() as session:
            await session.execute(
                text(
                    "UPDATE connector_activity SET ca_endtime = :e, ca_executed_end_time = :e, "
                    "ca_status_name = :st, ca_details = :m, ca_size = :sz, ca_hash_key = :hk WHERE ca_id = :id"
                ),
                {"e": now, "st": status, "m": message, "sz": size, "hk": hash_key, "id": activity_row_id},
            )
            # the connector shows the outcome of its latest run
            await session.execute(
                text("UPDATE connector SET connector_status_name = :st WHERE id = (SELECT ca_connector_id FROM connector_activity WHERE ca_id = :id)"),
                {"st": status, "id": activity_row_id},
            )
            if configuration_row_id is not None:
                st_type = (
                    await session.execute(
                        text("SELECT st_id FROM schedule_type WHERE st_type = :t"),
                        {"t": "FULL_INGESTION" if is_first else "DELTA_INGESTION"},
                    )
                ).first()
                await session.execute(
                    text(
                        "INSERT INTO schedule (scheduler_configuration_id, scheduler_configuration_id_value, "
                        "scheduler_st_id) VALUES (:c, :v, :st)"
                    ),
                    {"c": configuration_row_id, "v": str(activity_row_id), "st": st_type[0] if st_type else None},
                )
            if tenant_id is not None:
                trace_type = (await session.execute(text("SELECT tt_id FROM trace_type WHERE tt_type = 'CONNECTOR_ACTIVITY'"))).first()
                # One audit row per finished activity, in the same hash-chained table as the run trail. Its trace is
                # this activity, so each activity is a chain of one row and verifies on its own.
                details = {"message": message}
                row_id, at = new_id(), datetime.now(UTC)
                body = {
                    "id": str(row_id), "tenant_id": str(tenant_id), "trace_id": str(activity_row_id), "at": at.isoformat(),
                    "source": "console", "action": "connector_activity.finish", "status": status, "details": details,
                    "app_version": self._app_version,
                }
                await session.execute(
                    text(
                        "INSERT INTO audit_log (al_id, al_created_at, al_tenant_id, al_trace_type, al_trace_id, al_details, "
                        "al_source, al_action, al_status, al_app_version, al_prev_hash, al_hash, al_created_by, "
                        "al_last_update_by, al_last_update_date) VALUES (:id, :at, :tn, :tt, "
                        ":ti, CAST(:d AS jsonb), :src, :act, :st, :av, NULL, :h, :by, :by, :at)"
                    ),
                    {
                        "id": row_id, "at": at, "tn": tenant_id, "tt": trace_type[0] if trace_type else None,
                        "ti": activity_row_id, "d": json.dumps(details), "src": "console",
                        "act": "connector_activity.finish", "st": status, "av": self._app_version, "h": audit_hash(None, body),
                        "by": executed_by,
                    },
                )
            await session.commit()

    async def start_normalize(self, activity_row_id: UUID | None) -> UUID | None:
        """Call before a normalize run starts. Returns the ``normalize.id`` for the run's files' folder."""
        if not self.enabled or activity_row_id is None:
            return None
        async with self._sf() as session:
            row = (
                await session.execute(
                    text(
                        "INSERT INTO normalize (normalize_ca_id, status, normalize_startdate) "
                        "VALUES (:a, 'IN_PROGRESS', :s) RETURNING id"
                    ),
                    {"a": activity_row_id, "s": datetime.now(UTC)},
                )
            ).first()
            await session.commit()
            return row[0]

    async def finish_normalize(
        self, normalize_id: UUID | None, *, status: str, details: str | None, size: int, hash_key: str
    ) -> None:
        if not self.enabled or normalize_id is None:
            return
        async with self._sf() as session:
            await session.execute(
                text(
                    "UPDATE normalize SET status = :st, normalize_details = :d, normalize_size = :sz, "
                    "normalize_enddate = :e, normalize_hashkey = :hk WHERE id = :id"
                ),
                {"st": status, "d": details, "sz": size, "e": datetime.now(UTC), "hk": hash_key, "id": normalize_id},
            )
            await session.commit()

    # --- reads, for the console's Activity page. connector_password is never selected. ---

    async def _rows(self, sql: str, params: dict) -> list[dict]:
        async with self._sf() as session:
            return [dict(r) for r in (await session.execute(text(sql), params)).mappings()]

    async def list_connectors(self, tenant_id: UUID) -> list[dict]:
        if not self.enabled:
            return []
        return await self._rows(
            "SELECT c.id, ct.ct_type AS type, ct.ct_name AS name, c.connector_url AS url, "
            "c.connector_project_id AS project_id, c.connector_query AS query, c.connector_user_email AS user_email, "
            "c.connector_repo_list AS repo_list, c.connector_password IS NOT NULL AS has_token, "
            "count(ca.ca_id) AS activities, max(ca.ca_start_time) AS last_activity_at "
            "FROM connector c JOIN connector_type ct ON ct.ct_id = c.ct_id "
            "LEFT JOIN connector_activity ca ON ca.ca_connector_id = c.id "
            "WHERE c.connector_tenant_id = :tn GROUP BY c.id, ct.ct_type, ct.ct_name ORDER BY c.id DESC",
            {"tn": tenant_id},
        )

    async def list_activities(self, tenant_id: UUID, limit: int = 50) -> list[dict]:
        if not self.enabled:
            return []
        return await self._rows(
            "SELECT ca.ca_id AS id, ca.ca_connector_id AS connector_id, ct.ct_type AS connector_type, "
            "c.connector_url AS url, ca.ca_start_time AS started_at, ca.ca_endtime AS ended_at, "
            "ca.ca_status_name AS status, ca.ca_details AS details, ca.ca_size AS size, "
            "ca.ca_hash_key AS hash_key, "
            "(SELECT st.st_type FROM schedule s JOIN schedule_type st ON st.st_id = s.scheduler_st_id "
            " WHERE s.scheduler_configuration_id_value = ca.ca_id::text ORDER BY s.id DESC LIMIT 1) AS ingestion_type "
            "FROM connector_activity ca JOIN connector c ON c.id = ca.ca_connector_id "
            "JOIN connector_type ct ON ct.ct_id = c.ct_id "
            "WHERE c.connector_tenant_id = :tn ORDER BY ca.ca_start_time DESC, ca.ca_id DESC LIMIT :n",
            {"tn": tenant_id, "n": limit},
        )

    async def list_statuses(self) -> list[dict]:
        """The states from the status table, for the Logs page's Status dropdown."""
        if not self.enabled:
            return []
        return await self._rows("SELECT status_type AS type, status_name AS name FROM status ORDER BY status_name", {})

    async def list_audit(
        self, tenant_id: UUID, page: int = 1, page_size: int = 25, *, connector: str | None = None,
        authentication: bool = False, sort: str = "when", descending: bool = True, filters: dict[str, str] | None = None,
    ) -> dict:
        """One page of the Logs table, sorted and filtered on the server so the whole log is searched, not one page.

        Each row names who did it (the user on the row, else the actor in its details, else System) and its connector
        (from the connector activity it belongs to, or the connector in its details or source). ``filters`` keys:
        when_from / when_to (ISO dates, inclusive), event, status, created_by, details (case-insensitive contains),
        connector (exact connector key). ``sort`` is one of SORT_COLUMNS."""
        empty = {"items": [], "total": 0, "page": page, "page_size": page_size}
        if not self.enabled:
            return empty
        conditions, params = _audit_conditions(connector, authentication, filters or {})
        where = " AND ".join(["TRUE", *conditions])
        order = f"{SORT_COLUMNS.get(sort, SORT_COLUMNS['when'])} {'DESC' if descending else 'ASC'}, id DESC"
        base = (
            "WITH rows AS (SELECT a.al_id AS id, a.al_created_at AS created_at, tt.tt_type AS trace_type, "
            "a.al_trace_id AS trace_id, a.al_source AS source, a.al_action AS action, a.al_status AS status, "
            "a.al_details AS details, a.al_details::text AS details_text, "
            "COALESCE(NULLIF(TRIM(CONCAT_WS(' ', u.u_firstname, u.u_lastname)), ''), a.al_details->>'actor', 'System') AS created_by, "
            f"{_CONNECTOR_TYPE_SQL} AS connector_type "
            "FROM audit_log a LEFT JOIN trace_type tt ON tt.tt_id = a.al_trace_type "
            "LEFT JOIN connector_activity ca ON a.al_trace_id IS NOT NULL AND ca.ca_id = a.al_trace_id "
            "LEFT JOIN connector c ON c.id = ca.ca_connector_id "
            "LEFT JOIN connector_type ct ON ct.ct_id = c.ct_id "
            "LEFT JOIN users u ON u.id = a.al_created_by "
            "WHERE a.al_tenant_id = :tn) "
        )
        params["tn"] = tenant_id
        async with self._sf() as session:
            total = (await session.execute(text(f"{base} SELECT count(*) FROM rows WHERE {where}"), params)).scalar() or 0
            found = (
                await session.execute(
                    text(
                        f"{base} SELECT id, created_at, trace_type, trace_id, source, action, status, details, created_by, "
                        f"connector_type FROM rows WHERE {where} ORDER BY {order} LIMIT :n OFFSET :o"
                    ),
                    {**params, "n": page_size, "o": (page - 1) * page_size},
                )
            ).mappings()
            rows = [dict(r) for r in found]
        for row in rows:
            if row["trace_type"] is None:
                row["trace_type"] = trace_type_for(row["action"] or "")
            if isinstance(row["details"], str):
                row["details"] = json.loads(row["details"])
        return {"items": rows, "total": total, "page": page, "page_size": page_size}
