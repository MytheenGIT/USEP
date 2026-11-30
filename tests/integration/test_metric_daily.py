"""Integration test: the daily rollup table (migrations/0002_metric_daily.sql). Needs USEP_TEST_POSTGRES_DSN."""

from __future__ import annotations

import datetime as dt
import os
import pathlib
import uuid

import psycopg
import pytest

from usep.observability.rollup import DailyRow, purge_older_than, store

DSN = os.environ.get("USEP_TEST_POSTGRES_DSN")
MIGRATIONS = pathlib.Path(__file__).resolve().parents[2] / "src/usep/adapters/postgres/migrations"
pytestmark = pytest.mark.skipif(DSN is None, reason="USEP_TEST_POSTGRES_DSN is not set")
DAY = dt.date(2026, 11, 20)


@pytest.fixture
async def connection():
    """Runs in its own schema, so the purge test cannot touch a real metric_daily table in the same database."""
    schema = f"rollup_test_{uuid.uuid4().hex[:12]}"
    async with await psycopg.AsyncConnection.connect(DSN) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
        await conn.execute(f"SET search_path TO {schema}")
        await conn.execute((MIGRATIONS / "0002_metric_daily.sql").read_text())
        await conn.commit()
        yield conn
        await conn.rollback()
        await conn.execute(f"DROP SCHEMA {schema} CASCADE")
        await conn.commit()


@pytest.mark.asyncio
async def test_rerunning_a_day_replaces_its_rows(connection) -> None:
    rows = [DailyRow(DAY, "usep_quarantine_total", {"tenant": "t1", "reason": "Q-PII"}, 2.0)]

    await store(connection, rows)
    await store(connection, rows)  # the same day again: no duplicate rows

    cursor = await connection.execute("SELECT count(*) FROM metric_daily WHERE day = %s", (DAY,))
    (count,) = await cursor.fetchone()
    assert count == 1


@pytest.mark.asyncio
async def test_rows_past_thirteen_months_are_purged_and_recent_ones_kept(connection) -> None:
    old = dt.date(2024, 1, 1)
    await store(connection, [DailyRow(old, "usep_quarantine_total", {"tenant": "t1"}, 1.0)])
    await store(connection, [DailyRow(DAY, "usep_quarantine_total", {"tenant": "t1"}, 1.0)])

    removed = await purge_older_than(connection, dt.date(2026, 11, 30), days=396)
    await connection.commit()

    cursor = await connection.execute("SELECT day FROM metric_daily WHERE day IN (%s, %s)", (old, DAY))
    remaining = {row[0] for row in await cursor.fetchall()}
    assert removed >= 1 and remaining == {DAY}
