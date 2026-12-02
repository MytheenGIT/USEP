"""Bridges the console's per-source connectors to the new data model (``db/init/001_schema.sql``): a ``connector``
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

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker


class ConnectorRegistry:
    def __init__(self, session_factory: async_sessionmaker, enabled: bool) -> None:
        self._sf = session_factory
        self.enabled = enabled
        self._tenant_row_ids: dict[str, int] = {}

    async def _tenant_row_id(self, tenant_id: UUID) -> int:
        key = str(tenant_id)
        if key in self._tenant_row_ids:
            return self._tenant_row_ids[key]
        async with self._sf() as session:
            row = (await session.execute(text("SELECT id FROM tenant WHERE t_name = :n"), {"n": key})).first()
            if row is None:
                row = (
                    await session.execute(text("INSERT INTO tenant (t_name) VALUES (:n) RETURNING id"), {"n": key})
                ).first()
                await session.commit()
            self._tenant_row_ids[key] = row[0]
            return row[0]

    async def get_or_create_user(self, tenant_id: UUID, username: str) -> int | None:
        """One row per console sign-in name. This does not become how sign-in works: the console still checks the
        admin's username and password against the server's own settings, never this table, and ``user_password``
        stays null for the account it creates here -- there is no hash to store."""
        if not self.enabled or not username:
            return None
        tenant_row_id = await self._tenant_row_id(tenant_id)
        email = f"{username}@console.local"  # shortcut: the console has no real email for its one built-in admin
        async with self._sf() as session:
            row = (await session.execute(text("SELECT id FROM users WHERE user_email = :e"), {"e": email})).first()
            if row is None:
                admin_role = (await session.execute(text("SELECT id FROM role WHERE role_type = 'ADMIN'"))).first()
                row = (
                    await session.execute(
                        text(
                            "INSERT INTO users (user_firstname, user_tenant_id, user_email, user_role) "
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
    ) -> int | None:
        """Returns the ``connector.id`` row for this source, creating or updating it. ``None`` when disabled."""
        if not self.enabled:
            return None
        tenant_row_id = await self._tenant_row_id(tenant_id)
        async with self._sf() as session:
            type_row = (
                await session.execute(text("SELECT id FROM connector_type WHERE type = :t"), {"t": connector_type.upper()})
            ).first()
            if type_row is None:
                raise ValueError(f"unknown connector_type {connector_type!r} -- is db-init up to date?")
            type_id = type_row[0]
            existing = (
                await session.execute(
                    text(
                        "SELECT id FROM connector WHERE connector_type_id = :t AND connector_tenant_id = :tn "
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
                            "INSERT INTO connector (connector_type_id, connector_password, connector_url, "
                            "connector_project_id, connector_query, connector_user_email, connector_repo_list, "
                            "connector_tenant_id) VALUES (:t, :pw, :u, :p, :q, :e, :r, :tn) RETURNING id"
                        ),
                        params,
                    )
                ).first()
                connector_id = row[0]
            await session.commit()
            return connector_id

    async def record_configuration(self, connector_row_id: int | None, user_row_id: int | None, settings: dict) -> int | None:
        """One ``configuration`` row per connector, holding its current settings (targets, queries, auth method) as
        JSON text under the ``INGESTION`` config type. Updated in place -- a configuration edited and resubmitted
        gets a new connector row (see ``get_or_create_connector``), so this never needs more than one row each."""
        if not self.enabled or connector_row_id is None:
            return None
        import json

        value = json.dumps(settings, sort_keys=True)
        async with self._sf() as session:
            ingestion_type = (await session.execute(text("SELECT id FROM config_type WHERE config_type = 'INGESTION'"))).first()
            existing = (
                await session.execute(
                    text("SELECT id FROM configuration WHERE configuration_connector_id = :c"), {"c": connector_row_id}
                )
            ).first()
            params = {"c": connector_row_id, "u": user_row_id, "v": value, "ct": ingestion_type[0] if ingestion_type else None}
            if existing is not None:
                await session.execute(
                    text(
                        "UPDATE configuration SET configuration_user_id = :u, configuration_config_type_field_value = :v, "
                        "configuration_config_type_field = :ct WHERE id = :id"
                    ),
                    {**params, "id": existing[0]},
                )
                configuration_id = existing[0]
            else:
                row = (
                    await session.execute(
                        text(
                            "INSERT INTO configuration (configuration_connector_id, configuration_user_id, "
                            "configuration_config_type_field_value, configuration_config_type_field) "
                            "VALUES (:c, :u, :v, :ct) RETURNING id"
                        ),
                        params,
                    )
                ).first()
                configuration_id = row[0]
            await session.commit()
            return configuration_id

    async def start_activity(self, connector_row_id: int | None) -> tuple[int | None, bool]:
        """Call at the start of a sync. Returns ``(connector_activity.id, is_first_activity_for_this_connector)``;
        both are meaningless (``None``, ``False``) when there is no connector row to attach the run to (disabled,
        or a run started outside the console)."""
        if not self.enabled or connector_row_id is None:
            return None, False
        now = datetime.now(timezone.utc)
        async with self._sf() as session:
            prior = (
                await session.execute(
                    text("SELECT count(*) FROM connector_activity WHERE connector_id = :c"), {"c": connector_row_id}
                )
            ).scalar_one()
            row = (
                await session.execute(
                    text(
                        "INSERT INTO connector_activity (connector_id, connector_activity_start_time, "
                        "connector_activity_executed_start_time, connector_activity_status_name) "
                        "VALUES (:c, :s, :s, 'IN_PROGRESS') RETURNING id"
                    ),
                    {"c": connector_row_id, "s": now},
                )
            ).first()
            await session.commit()
            return row[0], prior == 0

    async def finish_activity(
        self,
        activity_row_id: int | None,
        *,
        status: str,
        message: str | None,
        size: int | None,
        hash_key: str | None,
        tenant_id: UUID | None = None,
        configuration_row_id: int | None = None,
        is_first: bool = False,
    ) -> None:
        if not self.enabled or activity_row_id is None:
            return
        now = datetime.now(timezone.utc)
        async with self._sf() as session:
            await session.execute(
                text(
                    "UPDATE connector_activity SET connector_activity_endtime = :e, "
                    "connector_activity_executed_end_time = :e, connector_activity_status_name = :st, "
                    "connector_activity_message = :m, connector_activity_size = :sz, "
                    "connector_activity_hash_key = :hk WHERE id = :id"
                ),
                {"e": now, "st": status, "m": message, "sz": size, "hk": hash_key, "id": activity_row_id},
            )
            if configuration_row_id is not None:
                st_type = (
                    await session.execute(
                        text(
                            "SELECT id FROM schedule_type WHERE st_type = :t"
                        ),
                        {"t": "FULL_DATA_INGESTION" if is_first else "DELTA_INGESTION"},
                    )
                ).first()
                await session.execute(
                    text(
                        "INSERT INTO schedule (scheduler_configuration_id, scheduler_configuration_id_value, "
                        "scheduler_st_type) VALUES (:c, :v, :st)"
                    ),
                    {"c": configuration_row_id, "v": str(activity_row_id), "st": st_type[0] if st_type else None},
                )
            if tenant_id is not None:
                tenant_row_id = await self._tenant_row_id(tenant_id)
                trace_type = (await session.execute(text("SELECT id FROM trace_type WHERE type = 'CONNECTOR_ACTIVITY'"))).first()
                await session.execute(
                    text(
                        "INSERT INTO audit_log (tenant_id, trace_type, trace_id, message) VALUES (:tn, :tt, :ti, :m)"
                    ),
                    {"tn": tenant_row_id, "tt": trace_type[0] if trace_type else None, "ti": activity_row_id, "m": f"{status}: {message}" if message else status},
                )
            await session.commit()
