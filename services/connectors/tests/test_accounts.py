"""The admin and the user are set from the environment at start-up (as a salted hash of the SHA-256 digest) and checked at login."""

from __future__ import annotations

import sqlite3
import uuid

import pytest
from console_api.accounts import (
    check_login,
    hash_password,
    is_sha256_hex,
    set_startup_accounts,
    sha256_hex,
    verify_password,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TENANT = uuid.UUID("e8327925-c811-4b88-a51d-bddf8f4bd51d")
sqlite3.register_adapter(uuid.UUID, str)  # the test database is SQLite; Postgres takes UUIDs natively


def test_a_hash_checks_only_the_digest_it_was_made_from() -> None:
    digest = sha256_hex("s3cret-test")
    stored = hash_password(digest)
    assert stored.startswith("scrypt$") and digest not in stored and "s3cret-test" not in stored
    assert verify_password(digest, stored)
    assert not verify_password(sha256_hex("s3cret-tesT"), stored)


def test_a_stored_value_that_is_not_a_hash_never_matches() -> None:
    assert not verify_password("anything", None)
    assert not verify_password("anything", "plain-text-password")
    assert not verify_password("anything", "md5$00$00")


def test_sha256_is_the_standard_hex_digest() -> None:
    assert sha256_hex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert is_sha256_hex(sha256_hex("abc"))
    assert not is_sha256_hex("abc") and not is_sha256_hex("z" * 64)


@pytest.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/accounts.db")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE groups (id TEXT PRIMARY KEY, role_type TEXT UNIQUE)"))
        await conn.execute(text("INSERT INTO groups VALUES ('g-admin', 'ADMIN'), ('g-user', 'USER')"))
        await conn.execute(text(
            "CREATE TABLE users (u_email TEXT PRIMARY KEY, u_firstname TEXT, u_tenant_id TEXT, u_role TEXT, u_password TEXT)"
        ))
    yield async_sessionmaker(engine)
    await engine.dispose()


async def _start(db, admin=("admin", "adm-pw"), user=("user", "usr-pw")):
    await set_startup_accounts(db, TENANT, admin[0], admin[1], user[0], user[1])


async def test_start_up_sets_both_accounts_and_login_returns_the_role(db) -> None:
    await _start(db)

    assert await check_login(db, TENANT, "admin", sha256_hex("adm-pw")) == "admin"
    assert await check_login(db, TENANT, "user", sha256_hex("usr-pw")) == "user"


async def test_login_refuses_wrong_digest_wrong_user_and_the_plain_password(db) -> None:
    await _start(db)

    assert await check_login(db, TENANT, "user", sha256_hex("adm-pw")) is None
    assert await check_login(db, TENANT, "user", sha256_hex("nope")) is None
    assert await check_login(db, TENANT, "nobody", sha256_hex("usr-pw")) is None
    assert await check_login(db, TENANT, "user", "usr-pw") is None  # the typed password is not the digest


async def test_a_changed_env_password_replaces_the_stored_one_on_restart(db) -> None:
    await _start(db, user=("user", "first"))
    await _start(db, user=("user", "second"))

    assert await check_login(db, TENANT, "user", sha256_hex("second")) == "user"
    assert await check_login(db, TENANT, "user", sha256_hex("first")) is None


async def test_the_user_account_is_optional_but_all_or_nothing(db) -> None:
    await _start(db, user=("", ""))
    assert await check_login(db, TENANT, "admin", sha256_hex("adm-pw")) == "admin"
    assert await check_login(db, TENANT, "user", sha256_hex("usr-pw")) is None

    with pytest.raises(RuntimeError, match="both be set, or both left empty"):
        await _start(db, user=("user", ""))


async def test_start_up_refuses_missing_admin_and_a_user_named_like_the_admin(db) -> None:
    with pytest.raises(RuntimeError, match="ADMIN_USERNAME and INGESTION_ADMIN_PASSWORD"):
        await _start(db, admin=("admin", ""))
    with pytest.raises(RuntimeError, match="must differ"):
        await _start(db, user=("ADMIN", "x"))
