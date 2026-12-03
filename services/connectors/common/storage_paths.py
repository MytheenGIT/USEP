"""S3 keys for the two folders the service writes: raw_data/ and normalized_data/. Keys have no leading slash."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID


def run_folder(when: datetime) -> str:
    """The datetime folder name, e.g. 2026-12-03T18-37-41Z. Colons are left out: they are awkward in S3 paths."""
    if when.tzinfo is None:
        raise ValueError("run time must be timezone-aware")
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")


def raw_data_key(connector_id: UUID | str, connector_activity_id: UUID | str, when: datetime, file_name: str) -> str:
    return f"raw_data/{connector_id}/{connector_activity_id}/{run_folder(when)}/{file_name}"


def normalized_data_key(normalization_id: UUID, when: datetime, file_name: str) -> str:
    return f"normalized_data/{normalization_id}/{run_folder(when)}/{file_name}"
