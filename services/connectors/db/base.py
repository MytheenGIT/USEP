from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


DB_SCHEMA = "esl"


def create_engine(database_url: str) -> AsyncEngine:
    connect_args = {"server_settings": {"search_path": DB_SCHEMA}} if database_url.startswith("postgresql") else {}
    return create_async_engine(database_url, pool_pre_ping=True, connect_args=connect_args)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_tables(engine: AsyncEngine) -> None:
    """SQLite (tests) gets its tables from the models. Postgres gets its schema only from db/init/001_schema.sql."""
    if engine.dialect.name == "postgresql":
        return
    import db.models  # noqa: F401  -- registers the models on Base.metadata
    from db.seeds import seed_lookups

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await seed_lookups(session)
