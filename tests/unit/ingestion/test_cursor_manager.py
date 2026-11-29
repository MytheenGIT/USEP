from __future__ import annotations

from uuid import uuid4

import pytest
from tests.fakes.cursor_store import InMemoryCursorStore

from usep.ingestion.cursor.cursor_manager import CursorManager, effective_cursor
from usep.ingestion.domain.outcome import Outcome
from usep.ingestion.runtime.retry import Outcome as RetryOutcome


def test_timestamp_cursor_is_moved_back_by_the_overlap() -> None:
    assert effective_cursor("2026-01-01T00:10:00Z", 300) == "2026-01-01T00:05:00Z"


@pytest.mark.parametrize("opaque", ["abc123def", "20260101", "12345678"])
def test_opaque_cursor_is_returned_unchanged(opaque: str) -> None:
    assert effective_cursor(opaque, 300) == opaque


def test_no_cursor_means_a_full_sync() -> None:
    assert effective_cursor(None, 300) is None


@pytest.mark.asyncio
async def test_batch_starts_from_the_stored_cursor_minus_overlap() -> None:
    store = InMemoryCursorStore(uuid4())
    await store.set_cursor("jira", "2026-01-01T00:10:00Z")

    batch = await CursorManager(store, overlap_seconds=300).start_batch("jira")

    assert batch.fetch_from == "2026-01-01T00:05:00Z"


@pytest.mark.asyncio
async def test_cursor_advances_when_every_outcome_is_resolved() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira")

    await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.SKIPPED_UNCHANGED, Outcome.QUARANTINED])

    assert await store.get_cursor("jira") == "c2"


@pytest.mark.asyncio
async def test_cursor_does_not_advance_past_a_failed_object() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira")

    with pytest.raises(ValueError, match="failed"):
        await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.FAILED])

    assert await store.get_cursor("jira") is None


@pytest.mark.asyncio
async def test_a_deferred_call_keeps_the_cursor_until_it_is_recorded() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira")

    with pytest.raises(ValueError, match="deferred"):
        await manager.advance(batch, "c2", [RetryOutcome.DEFERRED])

    assert await store.get_cursor("jira") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", [Outcome.OK, Outcome.DEFERRED, Outcome.REJECTED, Outcome.DEAD_LETTER, Outcome.FAILED]
)
async def test_only_final_object_outcomes_let_the_cursor_advance(outcome: Outcome) -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira")

    with pytest.raises(ValueError, match=r"only .* are final"):
        await manager.advance(batch, "c2", [Outcome.WRITTEN, outcome])

    assert await store.get_cursor("jira") is None


@pytest.mark.parametrize(
    ("cursor", "moved"),
    [
        ("2026-01-01T00:10:00.5Z", "2026-01-01T00:05:00.5Z"),
        ("2026-01-01T00:10:00.25Z", "2026-01-01T00:05:00.25Z"),
        ("2026-01-01T00:10:00.2500Z", "2026-01-01T00:05:00.2500Z"),
        ("2026-01-01T00:10:00.25000Z", "2026-01-01T00:05:00.25000Z"),
        ("2026-01-01T00:10:00+05:30", "2026-01-01T00:05:00+05:30"),
        ("2026-01-01T00:10:00-0800", "2026-01-01T00:05:00-0800"),
        ("2026-01-01T00:10:00.123+02:00", "2026-01-01T00:05:00.123+02:00"),
    ],
)
def test_fraction_width_and_zone_offset_are_kept_exactly(cursor: str, moved: str) -> None:
    assert effective_cursor(cursor, 300) == moved


@pytest.mark.parametrize(
    ("cursor", "moved"),
    [
        ("2026-01-01T00:10:00Z", "2026-01-01T00:05:00Z"),
        ("2026-01-01T00:10:00+00:00", "2026-01-01T00:05:00+00:00"),
        ("2026-01-01T00:10:00+0000", "2026-01-01T00:05:00+0000"),
        ("2026-01-01T00:10:00.250Z", "2026-01-01T00:05:00.250Z"),
        ("2026-01-01T00:10:00.250000Z", "2026-01-01T00:05:00.250000Z"),
        ("2026-01-01 00:10:00", "2026-01-01 00:05:00"),
        ("2026-01-01T00:10", "2026-01-01T00:05"),
        ("2026-01-01T00:02:00Z", "2025-12-31T23:57:00Z"),
        ("2026-01-01T00:10:00", "2026-01-01T00:05:00"),
    ],
)
def test_shifted_cursor_keeps_the_form_it_was_written_in(cursor: str, moved: str) -> None:
    assert effective_cursor(cursor, 300) == moved


def test_date_only_cursor_is_returned_unchanged() -> None:
    assert effective_cursor("2026-01-01", 300) == "2026-01-01"


@pytest.mark.parametrize("cursor", ["2026-13-45T99:99:99Z", "not-a-timestamp-at-all"])
def test_text_that_only_looks_like_a_timestamp_is_returned_unchanged(cursor: str) -> None:
    assert effective_cursor(cursor, 300) == cursor


@pytest.mark.parametrize(
    "cursor",
    [
        "2026-01-01T100000Z",  # basic-format time: cannot be written back exactly
        "2026-01-01T00:10:00+05",  # hours-only offset
        "0001-01-01T00:00:00Z",  # moving back would leave the valid range
    ],
)
def test_a_timestamp_form_that_cannot_be_reproduced_exactly_is_left_alone(cursor: str) -> None:
    assert effective_cursor(cursor, 300) == cursor


@pytest.mark.asyncio
async def test_advance_refuses_an_empty_outcome_list_unless_allowed() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira")

    with pytest.raises(ValueError, match="no outcomes"):
        await manager.advance(batch, "2026-01-02T00:00:00Z", [])
    assert await store.get_cursor("jira") is None

    await manager.advance(batch, "2026-01-02T00:00:00Z", [], allow_empty=True)
    assert await store.get_cursor("jira") == "2026-01-02T00:00:00Z"
