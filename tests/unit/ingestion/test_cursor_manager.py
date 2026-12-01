from __future__ import annotations

from uuid import uuid4

import pytest
from tests.fakes.cursor_store import InMemoryCursorStore

from usep.ingestion.cursor.cursor_manager import CursorManager, cursor_key, effective_cursor
from usep.ingestion.domain.cursor import Lane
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
    await store.set_cursor(cursor_key("jira", "PROJ", Lane.LIVE), "2026-01-01T00:10:00Z")

    batch = await CursorManager(store, overlap_seconds=300).start_batch("jira", "PROJ")

    assert batch.fetch_from == "2026-01-01T00:05:00Z"


@pytest.mark.asyncio
async def test_cursor_advances_when_every_outcome_is_resolved() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira", "PROJ")

    await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.SKIPPED_UNCHANGED, Outcome.QUARANTINED])

    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "c2"


@pytest.mark.asyncio
async def test_cursor_does_not_advance_past_a_failed_object() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="pending record"):
        await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.FAILED])

    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) is None


@pytest.mark.asyncio
async def test_a_deferred_call_keeps_the_cursor_until_it_is_recorded() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="pending record"):
        await manager.advance(batch, "c2", [RetryOutcome.DEFERRED])

    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [Outcome.DEFERRED, Outcome.DEAD_LETTER, Outcome.FAILED])
async def test_only_final_object_outcomes_let_the_cursor_advance(outcome: Outcome) -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="pending record"):
        await manager.advance(batch, "c2", [Outcome.WRITTEN, outcome])

    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) is None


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
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="no outcomes"):
        await manager.advance(batch, "2026-01-02T00:00:00Z", [])
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) is None

    await manager.advance(batch, "2026-01-02T00:00:00Z", [], allow_empty=True)
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "2026-01-02T00:00:00Z"


async def test_two_scopes_of_one_source_keep_separate_cursors() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store, overlap_seconds=0)
    first = await manager.start_batch("jira", "PROJ-A")
    await manager.advance(first, "2026-01-02T00:00:00Z", [Outcome.WRITTEN], allow_empty=False)

    other = await manager.start_batch("jira", "PROJ-B")

    assert other.fetch_from is None  # PROJ-B was never synced, so PROJ-A's cursor must not apply to it


async def test_a_colon_in_a_name_cannot_make_two_cursors_share_a_key() -> None:
    assert cursor_key("jira", "A:live", Lane.BACKFILL) != cursor_key("jira:A", "live", Lane.BACKFILL)


def test_a_numeric_cursor_is_left_alone_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from usep.ingestion.cursor.cursor_manager import effective_cursor

    with caplog.at_level(logging.WARNING):
        assert effective_cursor("1767261600", 300) == "1767261600"  # a number may be an ID: never rewritten
    assert "overlap cannot be applied" in caplog.text


def test_an_opaque_cursor_does_not_log_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from usep.ingestion.cursor.cursor_manager import effective_cursor

    with caplog.at_level(logging.WARNING):
        assert effective_cursor("9f2c1a7e03b4d5e6", 300) == "9f2c1a7e03b4d5e6"
    assert "overlap" not in caplog.text


class _DeadLetters:
    def __init__(self) -> None:
        self.recorded: list[tuple] = []

    async def dead_letter(self, tenant_id, source, scope_id, object_type, object_id, reason) -> None:
        self.recorded.append((source, scope_id, object_type, object_id, reason))


@pytest.mark.asyncio
async def test_a_refused_object_is_dead_lettered_and_the_cursor_moves_past_it() -> None:
    from usep.ingestion.cursor.cursor_manager import Refusal

    store = InMemoryCursorStore(uuid4())
    dead_letters = _DeadLetters()
    manager = CursorManager(store, tenant_id=uuid4(), dead_letters=dead_letters)
    batch = await manager.start_batch("jira", "PROJ")

    await manager.advance(
        batch,
        "c2",
        [Outcome.WRITTEN, Outcome.REJECTED],
        refusals=[Refusal("issue", "PROJ-37", "http_404")],
    )

    assert dead_letters.recorded == [("jira", "PROJ", "issue", "PROJ-37", "http_404")]
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "c2"


@pytest.mark.asyncio
async def test_a_refused_outcome_without_a_record_still_blocks_the_cursor() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store, tenant_id=uuid4(), dead_letters=_DeadLetters())
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="refusal record"):
        await manager.advance(batch, "c2", [Outcome.REJECTED])

    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) is None


@pytest.mark.asyncio
async def test_a_retry_exhausted_outcome_blocks_the_cursor_because_an_outage_causes_it() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store, tenant_id=uuid4(), dead_letters=_DeadLetters())
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="pending record"):
        await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.DEAD_LETTER])


@pytest.mark.asyncio
async def test_a_cursor_that_would_move_back_is_never_written() -> None:
    store = InMemoryCursorStore(uuid4())
    await store.set_cursor(cursor_key("jira", "PROJ", Lane.LIVE), "2026-01-01T10:00:00+00:00")
    manager = CursorManager(store, overlap_seconds=300)
    batch = await manager.start_batch("jira", "PROJ")

    assert await manager.advance(batch, "2026-01-01T09:00:00+00:00", [Outcome.WRITTEN]) is False
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "2026-01-01T10:00:00+00:00"


@pytest.mark.asyncio
async def test_a_stuck_object_holds_the_cursor_then_is_dead_lettered_at_the_limit() -> None:
    from tests.fakes.work_items import InMemoryWorkItems

    from usep.ingestion.cursor.cursor_manager import Refusal

    store = InMemoryCursorStore(uuid4())
    dead_letters = _DeadLetters()
    manager = CursorManager(
        store, tenant_id=uuid4(), dead_letters=dead_letters, work_items=InMemoryWorkItems(), max_attempts=3
    )
    stuck = [Refusal("issue", "PROJ-37", "failed")]
    # A resolved object in the same run shows the source works, so the failure counts against PROJ-37 alone.
    run = [Outcome.WRITTEN, Outcome.DEAD_LETTER]

    for _ in range(2):  # the first two failed runs hold the cursor
        batch = await manager.start_batch("jira", "PROJ")
        assert await manager.advance(batch, "c2", run, pending=stuck) is False
    assert dead_letters.recorded == []

    batch = await manager.start_batch("jira", "PROJ")
    assert await manager.advance(batch, "c2", run, pending=stuck) is True  # the third run gives up on it

    assert dead_letters.recorded == [("jira", "PROJ", "issue", "PROJ-37", "failed")]
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "c2"


@pytest.mark.asyncio
async def test_pending_objects_need_a_work_item_store() -> None:
    from usep.ingestion.cursor.cursor_manager import Refusal

    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store, tenant_id=uuid4(), dead_letters=_DeadLetters())
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="work-item store"):
        await manager.advance(batch, "c2", [Outcome.FAILED], pending=[Refusal("issue", "PROJ-1", "failed")])


@pytest.mark.asyncio
async def test_ok_is_an_http_result_and_is_refused_by_advance() -> None:
    store = InMemoryCursorStore(uuid4())
    manager = CursorManager(store)
    batch = await manager.start_batch("jira", "PROJ")

    with pytest.raises(ValueError, match="HTTP result"):
        await manager.advance(batch, "c2", [Outcome.OK])


@pytest.mark.asyncio
async def test_a_run_where_nothing_resolved_waits_longer_before_escalating() -> None:
    from tests.fakes.work_items import InMemoryWorkItems

    from usep.ingestion.cursor.cursor_manager import Refusal

    tenant = uuid4()
    dead_letters = _DeadLetters()
    manager = CursorManager(
        InMemoryCursorStore(tenant),
        tenant_id=tenant,
        dead_letters=dead_letters,
        work_items=InMemoryWorkItems(),
        max_attempts=2,
    )
    two = [Refusal("issue", "PROJ-1", "401"), Refusal("issue", "PROJ-2", "401")]
    failed = [Outcome.DEAD_LETTER, Outcome.DEAD_LETTER]

    for _ in range(5):  # max_attempts * 3 = 6 runs in an outage before anything is dead-lettered
        batch = await manager.start_batch("jira", "PROJ")
        assert await manager.advance(batch, "c2", failed, pending=two) is False
    assert dead_letters.recorded == []

    batch = await manager.start_batch("jira", "PROJ")
    assert await manager.advance(batch, "c2", failed, pending=two) is True
    assert len(dead_letters.recorded) == 2


@pytest.mark.asyncio
async def test_a_lone_object_that_always_fails_is_dead_lettered_at_the_outage_limit() -> None:
    from tests.fakes.work_items import InMemoryWorkItems

    from usep.ingestion.cursor.cursor_manager import Refusal

    tenant = uuid4()
    dead_letters = _DeadLetters()
    manager = CursorManager(
        InMemoryCursorStore(tenant),
        tenant_id=tenant,
        dead_letters=dead_letters,
        work_items=InMemoryWorkItems(),
        max_attempts=2,
    )
    lone = [Refusal("issue", "PROJ-9", "failed")]

    results = []
    for _ in range(6):  # a run where nothing resolved escalates after max_attempts * 3 runs
        batch = await manager.start_batch("jira", "PROJ")
        results.append(await manager.advance(batch, "c2", [Outcome.DEAD_LETTER], pending=lone))

    assert results == [False] * 5 + [True]
    assert dead_letters.recorded == [("jira", "PROJ", "issue", "PROJ-9", "failed")]


@pytest.mark.asyncio
async def test_a_successful_run_forgets_earlier_failures_of_its_scope() -> None:
    from tests.fakes.work_items import InMemoryWorkItems

    from usep.ingestion.cursor.cursor_manager import Refusal

    tenant = uuid4()
    dead_letters = _DeadLetters()
    manager = CursorManager(
        InMemoryCursorStore(tenant), tenant_id=tenant, dead_letters=dead_letters,
        work_items=InMemoryWorkItems(), max_attempts=3,
    )  # fmt: skip
    flaky = [Refusal("issue", "PROJ-1", "failed")]
    run = [Outcome.WRITTEN, Outcome.DEAD_LETTER]
    for _ in range(2):  # two failed runs, then the object recovers
        batch = await manager.start_batch("jira", "PROJ")
        assert await manager.advance(batch, "c2", run, pending=flaky) is False
    batch = await manager.start_batch("jira", "PROJ")
    assert (
        await manager.advance(batch, "c2", [Outcome.WRITTEN]) is True
    )  # the scope moves: counts are forgotten

    batch = await manager.start_batch("jira", "PROJ")  # one more failure is the first, not the third
    assert await manager.advance(batch, "c2", run, pending=flaky) is False
    assert dead_letters.recorded == []


@pytest.mark.asyncio
async def test_a_naive_cursor_is_compared_as_utc_and_cannot_slip_back() -> None:
    store = InMemoryCursorStore(uuid4())
    await store.set_cursor(cursor_key("jira", "PROJ", Lane.LIVE), "2026-01-01T10:00:00+00:00")
    manager = CursorManager(store)
    batch = await manager.start_batch("jira", "PROJ")

    assert (
        await manager.advance(batch, "2026-01-01T09:00:00", [Outcome.WRITTEN]) is False
    )  # naive, one hour earlier
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "2026-01-01T10:00:00+00:00"


@pytest.mark.asyncio
async def test_a_recovered_object_starts_its_failed_run_count_again() -> None:
    from tests.fakes.work_items import InMemoryWorkItems

    from usep.ingestion.cursor.cursor_manager import Refusal

    tenant = uuid4()
    work_items = InMemoryWorkItems()
    manager = CursorManager(
        InMemoryCursorStore(tenant),
        tenant_id=tenant,
        dead_letters=_DeadLetters(),
        work_items=work_items,
        max_attempts=3,
    )
    x, b = Refusal("issue", "PROJ-X", "failed"), Refusal("issue", "PROJ-B", "failed")

    batch = await manager.start_batch("jira", "PROJ")
    assert (
        await manager.advance(
            batch, "c2", [Outcome.WRITTEN, Outcome.DEAD_LETTER, Outcome.DEAD_LETTER], pending=[x, b]
        )
        is False
    )
    batch = await manager.start_batch("jira", "PROJ")  # X recovers; B still blocks the cursor
    assert (
        await manager.advance(
            batch, "c2", [Outcome.WRITTEN, Outcome.WRITTEN, Outcome.DEAD_LETTER], pending=[b]
        )
        is False
    )
    batch = await manager.start_batch("jira", "PROJ")  # X fails again: a count of one, not two
    assert await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.DEAD_LETTER], pending=[x]) is False

    # The next bump of X returns 2 only if X's count was 1 after the third run.
    assert await work_items.bump(tenant, "jira", "PROJ", "issue", "PROJ-X", reason="x") == 2


@pytest.mark.asyncio
async def test_a_failed_write_is_retried_and_never_dead_lettered() -> None:
    from tests.fakes.work_items import InMemoryWorkItems

    from usep.ingestion.cursor.cursor_manager import Refusal

    dead_letters = _DeadLetters()
    manager = CursorManager(
        InMemoryCursorStore(uuid4()), tenant_id=uuid4(), dead_letters=dead_letters,
        work_items=InMemoryWorkItems(), max_attempts=2,
    )  # fmt: skip
    bug = [Refusal("issue", "PROJ-9", "failed")]
    for _ in range(10):  # a parser bug fails the same object every run
        batch = await manager.start_batch("jira", "PROJ")
        assert await manager.advance(batch, "c2", [Outcome.WRITTEN, Outcome.FAILED], pending=bug) is False

    assert dead_letters.recorded == []


@pytest.mark.asyncio
async def test_an_empty_batch_that_returns_the_overlap_start_leaves_the_cursor_where_it_is() -> None:
    store = InMemoryCursorStore(uuid4())
    await store.set_cursor(cursor_key("jira", "PROJ", Lane.LIVE), "2026-01-01T10:00:00+00:00")
    manager = CursorManager(store, overlap_seconds=300)
    batch = await manager.start_batch("jira", "PROJ")

    assert (
        await manager.advance(batch, batch.fetch_from or "", [], allow_empty=True) is False
    )  # nothing newer to save
    assert await store.get_cursor(cursor_key("jira", "PROJ", Lane.LIVE)) == "2026-01-01T10:00:00+00:00"
