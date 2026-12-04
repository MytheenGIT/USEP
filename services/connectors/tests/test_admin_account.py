"""The admin password is stored as a hash in users, set from INGESTION_ADMIN_PASSWORD at start-up, and checked at login."""

from __future__ import annotations

import sqlite3
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.ext.asyncio import async_sessionmaker

from console_api.admin_account import check_admin_login, hash_password, set_admin_password, verify_password

TENANT = uuid.UUID("e8327925-c811-4b88-a51d-bddf8f4bd51d")
sqlite3.register_adapter(uuid.UUID, str)  # the test database is SQLite; Postgres takes UUIDs natively


def test_a_hash_checks_only_its_own_password_and_is_not_the_password() -> None:
    stored = hash_password("s3cret-test")
    assert stored.startswith("scrypt$") and "s3cret-test" not in stored
    assert verify_password("s3cret-test", stored)
    assert not verify_password("s3cret-tesT", stored)


def test_a_stored_value_that_is_not_a_hash_never_matches() -> None:
    assert not verify_password("anything", None)
    assert not verify_password("anything", "plain-text-password")
    assert not verify_password("anything", "md5$00$00")


@pytest.fixture
async def users(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/users.db")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE users (u_email TEXT PRIMARY KEY, u_tenant_id TEXT, u_password TEXT)"))
        await conn.execute(text("INSERT INTO users VALUES ('admin@console.local', :t, NULL)"), {"t": str(TENANT)})
    yield async_sessionmaker(engine)
    await engine.dispose()


async def test_start_up_sets_the_password_and_login_checks_it(users) -> None:
    await set_admin_password(users, TENANT, "admin", "s3cret-test")

    assert await check_admin_login(users, TENANT, "admin", "s3cret-test")
    assert not await check_admin_login(users, TENANT, "admin", "wrong")


async def test_a_changed_password_in_env_replaces_the_stored_one(users) -> None:
    await set_admin_password(users, TENANT, "admin", "first")
    await set_admin_password(users, TENANT, "admin", "second")

    assert await check_admin_login(users, TENANT, "admin", "second")
    assert not await check_admin_login(users, TENANT, "admin", "first")


async def test_a_user_with_no_password_cannot_log_in(users) -> None:
    assert not await check_admin_login(users, TENANT, "admin", "anything")


async def test_start_up_refuses_without_the_admin_row(users) -> None:
    with pytest.raises(RuntimeError, match="not in the users table"):
        await set_admin_password(users, TENANT, "someone-else", "pw")
