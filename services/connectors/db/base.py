from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

SCHEMA_SQL = Path(__file__).with_name("init_usep_schema.sql")


class Base(DeclarativeBase):
    pass


def create_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(database_url, pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_tables(engine: AsyncEngine) -> None:
    """Create or complete the schema. Postgres runs db/init_usep_schema.sql, the one place the schema is defined.
    Other databases (the SQLite test engine) fall back to the ORM models."""
    import db.models  # noqa: F401  -- registers the models on Base.metadata

    async with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # asyncpg runs a multi-statement script only through its raw connection.
            raw = (await conn.get_raw_connection()).driver_connection
            await raw.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        else:
            await conn.run_sync(Base.metadata.create_all)
