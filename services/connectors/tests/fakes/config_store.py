"""The configuration store on a temporary SQLite database, with the same tables as Postgres (the ORM models)."""

from __future__ import annotations

from pathlib import Path

from console_api.store import ConfigurationStore
from db.base import create_engine, create_session_factory, create_tables


async def sqlite_store(folder: Path) -> ConfigurationStore:
    engine = create_engine(f"sqlite+aiosqlite:///{folder}/console.db")
    await create_tables(engine)
    return ConfigurationStore(create_session_factory(engine))
