from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def create_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(database_url, pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_tables(engine: AsyncEngine) -> None:
    """Create this service's own bookkeeping tables if missing (no migrations tool yet)."""
    import db.models  # noqa: F401  -- registers the models on Base.metadata

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "postgresql":
            # create_all does not add a column to a table that already exists: development databases created before
            # run records had a tenant get it here. Their old rows keep no tenant and so never show in a tenant query.
            await conn.execute(text("ALTER TABLE ingestion_sync_runs ADD COLUMN IF NOT EXISTS tenant_id uuid"))
            await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_ingestion_sync_runs_tenant_id ON ingestion_sync_runs (tenant_id)"))
            # run_id was renamed connector_activity_id. create_all cannot rename a column, so a database created before
            # the rename is brought over here; on a new database the old column is absent and nothing happens.
            for table in ("ingestion_sync_runs", "raw_object", "run_snapshot"):
                await conn.execute(
                    text(
                        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = "
                        f"current_schema() AND table_name = '{table}' AND column_name = 'run_id') THEN "
                        f"ALTER TABLE {table} RENAME COLUMN run_id TO connector_activity_id; END IF; END $$"
                    )
                )
            # Append-only audit trail (spec 7.5): refuse UPDATE and DELETE, even for the table owner.
            await conn.execute(
                text(
                    "CREATE OR REPLACE FUNCTION audit_event_append_only() RETURNS trigger AS $$ "
                    "BEGIN RAISE EXCEPTION 'audit_event is append-only'; END; $$ LANGUAGE plpgsql"
                )
            )
            await conn.execute(text("DROP TRIGGER IF EXISTS audit_event_append_only ON audit_event"))
            await conn.execute(
                text(
                    "CREATE TRIGGER audit_event_append_only BEFORE UPDATE OR DELETE ON audit_event "
                    "FOR EACH ROW EXECUTE FUNCTION audit_event_append_only()"
                )
            )
