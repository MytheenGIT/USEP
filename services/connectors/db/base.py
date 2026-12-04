from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

SCHEMA_SQL = Path(__file__).with_name("init_usep_schema.sql")
SEED_SQL = Path(__file__).with_name("seed_usep_defaults.sql")


class Base(DeclarativeBase):
    pass


def create_engine(database_url: str) -> AsyncEngine:
    # Every pooled Postgres connection resolves tables in schema esl (the scripts only set it per session).
    connect_args = {"server_settings": {"search_path": "esl"}} if database_url.startswith("postgresql") else {}
    return create_async_engine(database_url, pool_pre_ping=True, connect_args=connect_args)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_tables(engine: AsyncEngine) -> None:
    """Create or complete the schema. Postgres runs db/init_usep_schema.sql (the schema), then seed_usep_defaults.sql (default values).
    Other databases (the SQLite test engine) fall back to the ORM models."""
    import db.models  # noqa: F401  -- registers the models on Base.metadata

    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # asyncpg runs a multi-statement script only through its raw connection.
            raw = (await conn.get_raw_connection()).driver_connection
            await raw.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
            await raw.execute(SEED_SQL.read_text(encoding="utf-8"))
        else:
            await conn.run_sync(Base.metadata.create_all)
