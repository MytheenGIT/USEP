import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from common.storage_paths import normalized_data_key, raw_data_key, run_folder

CONNECTOR = uuid.UUID("0196f0a0-0000-7000-8000-000000000001")
ACTIVITY = uuid.UUID("0196f0a0-0000-7000-8000-000000000002")
NORMALIZATION = uuid.UUID("0196f0a0-0000-7000-8000-000000000003")
WHEN = datetime(2026, 12, 3, 18, 37, 41, tzinfo=UTC)


def test_run_folder_uses_utc_and_no_colons() -> None:
    assert run_folder(WHEN) == "2026-12-03T18-37-41Z"
    assert run_folder(WHEN.astimezone(timezone(timedelta(hours=5, minutes=30)))) == "2026-12-03T18-37-41Z"
    with pytest.raises(ValueError):
        run_folder(datetime(2026, 12, 3, 18, 37, 41))


def test_raw_and_normalized_keys_follow_the_two_folder_layouts() -> None:
    assert raw_data_key(CONNECTOR, ACTIVITY, WHEN, "issue-ab12-cd34.json") == (
        f"raw_data/{CONNECTOR}/{ACTIVITY}/2026-12-03T18-37-41Z/issue-ab12-cd34.json"
    )
    assert normalized_data_key(NORMALIZATION, WHEN, "issue-ab12-cd34.json") == (
        f"normalized_data/{NORMALIZATION}/2026-12-03T18-37-41Z/issue-ab12-cd34.json"
    )
