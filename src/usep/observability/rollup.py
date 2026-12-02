"""Daily metric rollup for the 13-month retention class (decision 4; OBS 8, OI-92).

Prometheus keeps 30 days. Each night this job asks Prometheus for one day's increase of a short list of
metrics, grouped by tenant, and writes the results to `metric_daily` in Postgres. It runs as a CronJob in
the pilot. The job is idempotent: rerunning a day replaces that day's rows.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# (metric, PromQL template with {range}). Each query returns one sample per label set.
ROLLUP_QUERIES: Sequence[tuple[str, str]] = (
    ("usep_quarantine_total", "sum by (tenant, reason) (increase(usep_quarantine_total[{range}]))"),
    (
        "usep_http_requests_total",
        "sum by (tenant, service, outcome) (increase(usep_http_requests_total[{range}]))",
    ),
    ("usep_model_cost_usd_total", "sum by (tenant, model) (increase(usep_model_cost_usd_total[{range}]))"),
    (
        "usep_model_tokens_total",
        "sum by (tenant, model, purpose) (increase(usep_model_tokens_total[{range}]))",
    ),
    ("usep_harness_run_total", "sum by (tenant, state) (increase(usep_harness_run_total[{range}]))"),
)


@dataclass(frozen=True, slots=True)
class DailyRow:
    day: dt.date
    metric: str
    labels: Mapping[str, str]
    value: float


def prometheus_query(base_url: str, query: str, at: dt.datetime) -> list[dict[str, Any]]:
    """One instant query at time `at`. Returns the result vector."""
    params = urllib.parse.urlencode({"query": query, "time": at.timestamp()})
    with urllib.request.urlopen(f"{base_url}/api/v1/query?{params}", timeout=30) as response:  # noqa: S310 - configured URL
        body = json.loads(response.read())
    if body.get("status") != "success":
        raise RuntimeError("Prometheus did not answer the rollup query")
    result: list[dict[str, Any]] = body["data"]["result"]
    return result


def rows_for_day(day: dt.date, vectors: Mapping[str, list[dict[str, Any]]]) -> list[DailyRow]:
    """Turn query results into rows. Non-finite values (NaN, +Inf) are skipped, never stored."""
    rows = []
    for metric, vector in vectors.items():
        for sample in vector:
            value = float(sample["value"][1])
            if value != value or value in (float("inf"), float("-inf")):
                continue
            labels = {k: v for k, v in sample["metric"].items() if k != "__name__"}
            rows.append(DailyRow(day, metric, labels, value))
    return rows


def collect(base_url: str, day: dt.date) -> list[DailyRow]:
    """Query every rollup metric for one day, evaluated at the end of that day (UTC)."""
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), tzinfo=dt.UTC)
    vectors = {
        metric: prometheus_query(base_url, template.format(range="1d"), end)
        for metric, template in ROLLUP_QUERIES
    }
    return rows_for_day(day, vectors)


async def store(connection: Any, rows: Sequence[DailyRow]) -> int:
    """Upsert each row on its key (day, metric, labels). Idempotent: rerunning a day gives the same rows.
    Nothing is deleted, so a series missing from a partial Prometheus answer keeps its stored value."""
    async with connection.transaction():
        for row in rows:
            await connection.execute(
                "INSERT INTO metric_daily (day, metric, labels, value) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (day, metric, labels) DO UPDATE SET value = EXCLUDED.value",
                (row.day, row.metric, json.dumps(dict(row.labels), sort_keys=True), row.value),
            )
    return len(rows)


async def purge_older_than(connection: Any, today: dt.date, days: int) -> int:
    """Delete rows past the 13-month class (396 days by default). Returns how many rows were removed."""
    cutoff = today - dt.timedelta(days=days)
    cursor = await connection.execute("DELETE FROM metric_daily WHERE day < %s", (cutoff,))
    return int(cursor.rowcount or 0)


async def run(
    prometheus_url: str, dsn: str, day: dt.date, today: dt.date, retention_days: int = 396
) -> dict[str, int]:
    """Roll up one day, store it, and purge rows past the retention period. Returns the counts."""
    import psycopg

    rows = collect(prometheus_url, day)
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        stored = await store(connection, rows)
        purged = await purge_older_than(connection, today, retention_days)
        await connection.commit()
    return {"stored": stored, "purged": purged}


def main(argv: Sequence[str] | None = None) -> int:
    """Roll up yesterday (UTC) unless --day is given. Reads USEP_OBSERVABILITY_DSN and PROMETHEUS_URL."""
    import argparse
    import asyncio
    import os

    parser = argparse.ArgumentParser(prog="usep-rollup", description="daily metric rollup (13-month class)")
    parser.add_argument("--day", type=dt.date.fromisoformat, default=None)
    parser.add_argument("--expect-data", action="store_true", help="exit 3 when the day stores no rows")
    args = parser.parse_args(argv)
    today = dt.datetime.now(dt.UTC).date()
    day = args.day or today - dt.timedelta(days=1)
    dsn = os.environ.get("USEP_OBSERVABILITY_DSN", "")
    if not dsn:
        print("configuration error: USEP_OBSERVABILITY_DSN is not set")  # noqa: T201
        return 2
    counts = asyncio.run(run(os.environ.get("PROMETHEUS_URL", "http://localhost:9090"), dsn, day, today))
    print(f"rolled up {day}: stored {counts['stored']}, purged {counts['purged']}")  # noqa: T201
    if args.expect_data and counts["stored"] == 0:
        # A quiet day and a broken scrape look the same in the data, so the job fails loudly when told to expect data.
        print(
            f"no samples for {day}: check the Prometheus scrape before trusting the 13-month history",
            file=sys.stderr,
        )  # noqa: T201
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
