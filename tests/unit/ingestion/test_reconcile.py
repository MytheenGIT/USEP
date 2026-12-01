from __future__ import annotations

import datetime as dt
import logging
from uuid import uuid4

import pytest
from tests.fakes.raw_index import InMemoryRawIndex

from usep.core.ids import new_id
from usep.ingestion.cursor.reconcile import reconcile_scope
from usep.ingestion.domain.raw_object import RawObjectRef

TENANT = uuid4()
T0 = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
HOURS_21 = dt.timedelta(hours=21)
STILL_THERE = {"PROJ-KEEP": "kv"}  # keeps the scope's listing non-empty


def _ref(
    object_id: str,
    content_hash: str,
    *,
    object_type: str = "issue",
    imported_at: dt.datetime = T0,
    source_version: str | None = None,
) -> RawObjectRef:
    return RawObjectRef(
        tenant_id=TENANT,
        source="jira",
        object_type=object_type,
        object_id=object_id,
        content_hash=content_hash,
        scope_id="PROJ",
        object_key=f"raw/{object_id}/{content_hash}.json",
        byte_size=1,
        run_id=uuid4(),
        imported_at=imported_at,
        published_at=imported_at,
        wrapped_dek=b"wrapped",
        kek_id="kek-1",
        event_id=new_id(),
        source_version=source_version,
    )


async def _index_with_keeper() -> InMemoryRawIndex:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("PROJ-KEEP", "k", source_version="kv"))
    return index


def _key(object_id: str, object_type: str = "issue") -> tuple[str, str]:
    return (object_type, object_id)


async def _reconcile(
    index: InMemoryRawIndex, now: dt.datetime, listed: dict[str, str], *, complete: bool = True
):
    versions = {_key(object_id): version for object_id, version in listed.items()}
    return await reconcile_scope(
        index,
        tenant_id=TENANT,
        source="jira",
        scope_id="PROJ",
        listed_object_types=frozenset({"issue"}),
        source_ids=frozenset(versions),
        source_versions=versions,
        listing_complete=complete,
        now=now,
    )


def _by_hash(index: InMemoryRawIndex, content_hash: str) -> RawObjectRef:
    return next(r for r in index.all_refs() if r.content_hash == content_hash)


@pytest.mark.asyncio
async def test_missing_and_changed_objects_are_reported_for_refetch() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("PROJ-1", "h1", source_version="2026-01-01T10:00:00Z"))

    result = await _reconcile(index, T0, {"PROJ-1": "2026-01-02T10:00:00Z", "PROJ-2": "x"})

    assert result.missing == frozenset({_key("PROJ-2")})
    assert result.stale == frozenset({_key("PROJ-1")})


@pytest.mark.asyncio
async def test_object_is_not_stale_when_the_source_version_is_unchanged() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("PROJ-1", "h1", source_version="2026-01-01T10:00:00Z"))

    result = await _reconcile(index, T0, {"PROJ-1": "2026-01-01T10:00:00Z"})

    assert result.stale == frozenset()


@pytest.mark.asyncio
async def test_object_with_no_recorded_source_version_counts_as_stale() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("PROJ-1", "h1"))

    result = await _reconcile(index, T0, {"PROJ-1": "v1"})

    assert result.stale == frozenset({_key("PROJ-1")})


@pytest.mark.asyncio
async def test_object_is_not_stale_when_the_source_has_the_newest_stored_version() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("PROJ-1", "old", imported_at=T0, source_version="v1"))
    await index.insert_if_absent(
        _ref("PROJ-1", "new", imported_at=T0 + dt.timedelta(days=1), source_version="v2")
    )

    result = await _reconcile(index, T0 + dt.timedelta(days=2), {"PROJ-1": "v2"})

    assert result.stale == frozenset()


@pytest.mark.asyncio
async def test_absent_object_is_marked_on_first_sight_and_kept() -> None:
    index = await _index_with_keeper()
    await index.insert_if_absent(_ref("PROJ-1", "h1"))

    await _reconcile(index, T0, STILL_THERE)

    stored = _by_hash(index, "h1")
    assert stored.first_seen_extra_at == T0
    assert stored.tombstoned_at is None


@pytest.mark.asyncio
async def test_absent_object_is_not_tombstoned_before_the_waiting_period() -> None:
    index = await _index_with_keeper()
    await index.insert_if_absent(_ref("PROJ-1", "h1"))
    await _reconcile(index, T0, STILL_THERE)

    await _reconcile(index, T0 + dt.timedelta(hours=19), STILL_THERE)

    assert _by_hash(index, "h1").tombstoned_at is None


@pytest.mark.asyncio
async def test_confirmed_absence_tombstones_every_stored_version() -> None:
    index = await _index_with_keeper()
    await index.insert_if_absent(_ref("PROJ-1", "old", imported_at=T0))
    await index.insert_if_absent(_ref("PROJ-1", "new", imported_at=T0 + dt.timedelta(hours=1)))
    await _reconcile(index, T0 + dt.timedelta(hours=2), STILL_THERE)

    await _reconcile(index, T0 + dt.timedelta(hours=2) + HOURS_21, STILL_THERE)

    assert _by_hash(index, "old").tombstoned_at is not None
    assert _by_hash(index, "new").tombstoned_at is not None
    assert _by_hash(index, "old").wrapped_dek is None
    assert _by_hash(index, "k").tombstoned_at is None


@pytest.mark.asyncio
async def test_object_that_reappears_needs_a_fresh_two_sighting_confirmation() -> None:
    index = await _index_with_keeper()
    await index.insert_if_absent(_ref("PROJ-1", "h1", source_version="v1"))
    await _reconcile(index, T0, STILL_THERE)  # a source glitch hides the object
    await _reconcile(index, T0 + dt.timedelta(days=2), {**STILL_THERE, "PROJ-1": "v1"})  # it is back

    await _reconcile(index, T0 + dt.timedelta(days=9), STILL_THERE)  # a later glitch hides it again

    stored = _by_hash(index, "h1")
    assert stored.tombstoned_at is None
    assert stored.first_seen_extra_at == T0 + dt.timedelta(days=9)


@pytest.mark.asyncio
async def test_an_empty_complete_listing_shreds_only_after_two_sightings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    index = InMemoryRawIndex()
    for i in range(3):
        await index.insert_if_absent(_ref(f"PROJ-{i}", f"h{i}"))

    await _reconcile(index, T0, {})
    assert all(r.tombstoned_at is None for r in index.all_refs())  # first sighting: marked only
    await _reconcile(index, T0 + dt.timedelta(days=2), {})

    assert all(r.tombstoned_at is not None for r in index.all_refs())


@pytest.mark.asyncio
async def test_an_empty_listing_for_an_empty_scope_is_not_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="usep.ingestion.cursor.reconcile"):
        result = await _reconcile(InMemoryRawIndex(), T0, {})

    assert result.missing == result.extra == result.stale == frozenset()
    assert caplog.text == ""


@pytest.mark.asyncio
async def test_same_id_under_two_object_types_is_two_objects() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("5", "i5", object_type="issue", source_version="v1"))
    await index.insert_if_absent(_ref("5", "m5", object_type="mr", source_version="v1"))
    await index.insert_if_absent(_ref("keep", "ik", object_type="issue", source_version="v1"))

    result = await reconcile_scope(
        index,
        tenant_id=TENANT,
        source="jira",
        scope_id="PROJ",
        listed_object_types=frozenset({"issue", "mr"}),
        source_ids=frozenset({_key("5", "mr"), _key("keep")}),
        source_versions={_key("5", "mr"): "v1", _key("keep"): "v1"},
        listing_complete=True,
        now=T0,
    )

    assert result.extra == frozenset({_key("5", "issue")})
    assert result.stale == frozenset()


@pytest.mark.asyncio
async def test_losing_one_object_type_never_shreds_the_other_with_the_same_id() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("5", "i5", object_type="issue", source_version="v1"))
    await index.insert_if_absent(_ref("5", "m5", object_type="mr", source_version="v1"))
    await index.insert_if_absent(_ref("keep", "ik", object_type="issue", source_version="v1"))
    listed = {_key("5", "mr"): "v1", _key("keep"): "v1"}
    for now in (T0, T0 + dt.timedelta(hours=21)):
        await reconcile_scope(
            index,
            tenant_id=TENANT,
            source="jira",
            scope_id="PROJ",
            listed_object_types=frozenset({"issue", "mr"}),
            source_ids=frozenset(listed),
            source_versions=listed,
            listing_complete=True,
            now=now,
        )

    assert _by_hash(index, "i5").tombstoned_at is not None
    assert _by_hash(index, "m5").tombstoned_at is None


@pytest.mark.asyncio
async def test_an_incomplete_listing_never_marks_or_tombstones_anything(
    caplog: pytest.LogCaptureFixture,
) -> None:
    index = await _index_with_keeper()
    for i in range(3):
        await index.insert_if_absent(_ref(f"PROJ-{i}", f"h{i}"))

    with caplog.at_level(logging.WARNING, logger="usep.ingestion.cursor.reconcile"):
        await _reconcile(index, T0, STILL_THERE, complete=False)
        await _reconcile(index, T0 + dt.timedelta(days=2), STILL_THERE, complete=False)

    assert all(r.tombstoned_at is None and r.first_seen_extra_at is None for r in index.all_refs())
    assert "listing is incomplete" in caplog.text


@pytest.mark.asyncio
async def test_a_stored_object_with_no_known_version_is_stale_even_if_the_source_gives_none() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("PROJ-1", "h1"))

    result = await reconcile_scope(
        index,
        tenant_id=TENANT,
        source="jira",
        scope_id="PROJ",
        listed_object_types=frozenset({"issue"}),
        source_ids=frozenset({_key("PROJ-1")}),
        source_versions={},
        listing_complete=True,
        now=T0,
    )

    assert result.stale == frozenset({_key("PROJ-1")})


@pytest.mark.asyncio
async def test_a_skipped_run_reports_no_extra_objects() -> None:
    index = await _index_with_keeper()
    await index.insert_if_absent(_ref("PROJ-1", "h1"))

    incomplete = await _reconcile(index, T0, STILL_THERE, complete=False)

    assert incomplete.extra == frozenset()


@pytest.mark.asyncio
async def test_a_type_the_listing_did_not_cover_is_never_marked_or_shredded() -> None:
    index = await _index_with_keeper()
    await index.insert_if_absent(_ref("7", "m7", object_type="mr", source_version="v1"))

    for now in (T0, T0 + HOURS_21):
        await _reconcile(index, now, STILL_THERE)  # lists issues only

    stored = _by_hash(index, "m7")
    assert stored.first_seen_extra_at is None
    assert stored.tombstoned_at is None


@pytest.mark.asyncio
async def test_a_listed_type_that_comes_back_empty_is_shredded_only_after_two_sightings() -> None:
    index = InMemoryRawIndex()
    await index.insert_if_absent(_ref("1", "i1", object_type="issue", source_version="v1"))
    await index.insert_if_absent(_ref("5", "m5", object_type="mr", source_version="v1"))
    listed = {_key("5", "mr"): "v1"}  # the issues endpoint returned nothing

    await reconcile_scope(
        index,
        tenant_id=TENANT,
        source="jira",
        scope_id="PROJ",
        listed_object_types=frozenset({"issue", "mr"}),
        source_ids=frozenset(listed),
        source_versions=listed,
        listing_complete=True,
        now=T0,
    )
    assert _by_hash(index, "i1").first_seen_extra_at is not None  # marked
    assert _by_hash(index, "i1").tombstoned_at is None

    await reconcile_scope(
        index,
        tenant_id=TENANT,
        source="jira",
        scope_id="PROJ",
        listed_object_types=frozenset({"issue", "mr"}),
        source_ids=frozenset(listed),
        source_versions=listed,
        listing_complete=True,
        now=T0 + HOURS_21,
    )
    assert _by_hash(index, "i1").tombstoned_at is not None
    assert _by_hash(index, "m5").tombstoned_at is None  # the type that was listed is untouched
