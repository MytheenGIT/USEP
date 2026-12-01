"""Cursor manager: the overlap window and the batch-advance rule.

Generic — no source-specific cursor encoding here. Uses `CursorStorePort`, keyed by `cursor_key`
(`get_cursor`/`set_cursor`, no version parameter — see ports/cursor_store.py).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from usep.ingestion.domain.cursor import Lane
from usep.ingestion.domain.outcome import Outcome
from usep.ingestion.ports.cursor_store import CursorStorePort
from usep.ingestion.ports.quarantine import DeadLetterPort, WorkItemPort

DEFAULT_OVERLAP_SECONDS = 300
logger = logging.getLogger(__name__)
_DATE_PREFIX = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATE_ONLY_LENGTH = len("2026-01-01")
# The time of day that `_format_like` can write back: HH[:MM[:SS[.fraction]]] and an optional zone.
# A cursor that is a time but not in the extended ISO form we can move back: basic ISO or epoch seconds/millis.
_TIME_LIKE_BUT_NOT_EXTENDED = re.compile(r"\d{8}T\d{6}Z?|\d{9,13}")
_TIME_FORM = re.compile(r"\d{2}(:\d{2}(:\d{2}(\.\d+)?)?)?(Z|z|[+-]\d{2}:?\d{2})?")
# Refused for good: a 4xx on this object that will not change. Final once recorded in the dead-letter store.
# DEAD_LETTER (retries exhausted) is not here: after an outage or an expired token it is not the object's fault,
# so the cursor waits for the next run.
_PERMANENT_OUTCOMES = frozenset({Outcome.REJECTED})
# An object that blocks the cursor (DEAD_LETTER, DEFERRED, pending) for this many failed runs is dead-lettered, so one
# such object cannot stall its scope for ever. Attempts are counted across runs in the work-item store. FAILED is the
# exception: it is a code or storage failure, retried until fixed, and never dead-lettered (see advance).
DEFAULT_MAX_ATTEMPTS = 5
# A run where nothing resolved may be a source outage: its failures escalate only after this many times the limit.
_OUTAGE_ATTEMPT_FACTOR = 3
_RESOLVED_OUTCOMES = (
    frozenset({Outcome.WRITTEN, Outcome.SKIPPED_UNCHANGED, Outcome.QUARANTINED}) | _PERMANENT_OUTCOMES
)


@dataclass(frozen=True, slots=True)
class Refusal:
    """One object refused for good. It is written to the dead-letter store before the cursor moves past it."""

    object_type: str
    object_id: str
    reason: str


def _moves_back(new_cursor: str, saved: str) -> bool:
    """Whether `new_cursor` is an earlier ISO timestamp than `saved`.

    A naive time is read as UTC. An opaque value cannot be compared, so it is not treated as moved back.
    """
    try:
        new, old = datetime.fromisoformat(new_cursor), datetime.fromisoformat(saved)
    except (TypeError, ValueError):
        return False
    new = new if new.tzinfo is not None else new.replace(tzinfo=UTC)
    old = old if old.tzinfo is not None else old.replace(tzinfo=UTC)
    return new < old


def _log_no_overlap() -> None:
    # Without the overlap, items changed inside the window before the saved cursor can be skipped. Logged so the gap
    # is visible; the cursor value itself is left out of the log.
    logger.warning(
        "cursor is a time the overlap cannot be applied to; items in the overlap window may be missed"
    )


def effective_cursor(cursor_value: str | None, overlap_seconds: int) -> str | None:
    """Return the cursor moved back by the overlap, when it is a timestamp.

    The cursor's encoding is opaque in general: a value that is not an ISO-8601 timestamp, such as a
    commit SHA, is returned unchanged.
    """
    if cursor_value is None or overlap_seconds <= 0:
        return cursor_value
    if "-" not in cursor_value:
        if _TIME_LIKE_BUT_NOT_EXTENDED.fullmatch(cursor_value):
            _log_no_overlap()
        return cursor_value  # fromisoformat also accepts an opaque ID such as "20260101" as a date
    if len(cursor_value) <= _DATE_ONLY_LENGTH:
        return cursor_value  # a date has no time of day to move back
    if not _TIME_FORM.fullmatch(cursor_value[_DATE_ONLY_LENGTH + 1 :]):
        if _DATE_PREFIX.match(
            cursor_value
        ):  # only a value that starts with a date is a time we failed to move
            _log_no_overlap()
        return cursor_value
    try:
        moved = datetime.fromisoformat(cursor_value) - timedelta(seconds=overlap_seconds)
    except (ValueError, OverflowError):
        _log_no_overlap()
        return cursor_value
    return _format_like(cursor_value, moved)


def _format_like(original: str, moved: datetime) -> str:
    """Write `moved` the way `original` was written, so a source that expects its own form accepts it.

    Keeps the date and time separator, the number of time components and of fractional digits, and
    the style of the zone suffix (`Z`, `+00:00` or `+0000`).
    """
    separator, time_part = original[_DATE_ONLY_LENGTH], original[_DATE_ONLY_LENGTH + 1 :]
    if re.match(r"\d{2}:\d{2}:\d{2}", time_part):
        timespec = "seconds"
    else:
        timespec = "minutes" if ":" in time_part else "hours"
    text = moved.replace(tzinfo=None).isoformat(sep=separator, timespec=timespec)
    fraction = re.search(r"\.(\d+)", time_part)
    if fraction:
        width = len(fraction.group(1))
        text += "." + f"{moved.microsecond:06d}".ljust(width, "0")[:width]
    zone = re.search(r"(Z|z|[+-]\d{2}(:?)\d{2})$", time_part)
    if zone and moved.tzinfo is not None:
        offset = moved.utcoffset()
        text += (
            zone.group(1) if zone.group(1) in ("Z", "z") or offset is None else _offset(offset, zone.group(2))
        )
    return text


def _offset(offset: timedelta, colon: str) -> str:
    """Write a UTC offset as `+HH:MM` or `+HHMM`, whichever the cursor used."""
    minutes = int(offset.total_seconds()) // 60
    sign = "+" if minutes >= 0 else "-"
    hours, minutes = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}{colon}{minutes:02d}"


def cursor_key(source: str, scope_id: str, lane: Lane) -> str:
    """The key a cursor is saved under. A JSON array, so no character in a name can make two keys equal.

    Cursors saved before this key existed (under the bare source name) are not read: a source's first run after
    the change syncs its history again, once, rather than inheriting another scope's position.
    """
    return json.dumps([source, scope_id, str(lane)])


@dataclass(frozen=True, slots=True)
class Batch:
    """One fetch batch: the source and the cursor to fetch from.

    `fetch_from` is already moved back by the overlap.
    """

    source: str
    scope_id: str
    fetch_from: str | None
    key: str  # where the cursor is saved: one cursor per source, scope and lane
    saved: str | None = None  # the cursor as saved, before the overlap: a new cursor may not move it back


class CursorManager:
    """Tracks how far each source has been synced and decides when the cursor may move forward."""

    def __init__(
        self,
        store: CursorStorePort,
        *,
        overlap_seconds: int = DEFAULT_OVERLAP_SECONDS,
        tenant_id: UUID | None = None,
        dead_letters: DeadLetterPort | None = None,
        work_items: WorkItemPort | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        """Build the manager.

        Args:
            store: Where cursors are saved.
            overlap_seconds: How far before the saved cursor the next fetch starts.
            tenant_id: The tenant whose dead letters are written. Needed only with `dead_letters`.
            dead_letters: Where permanently refused objects are recorded before the cursor moves past them.
            work_items: Counts the failed runs of each blocking object across runs.
            max_attempts: Failed runs after which a blocking object is dead-lettered and the cursor moves on.
        """
        self._store = store
        self._tenant_id = tenant_id
        self._dead_letters = dead_letters
        self._work_items = work_items
        self._max_attempts = max_attempts
        self._overlap_seconds = overlap_seconds

    async def start_batch(self, source: str, scope_id: str, lane: Lane = Lane.LIVE) -> Batch:
        """Start a batch for one source, scope and lane.

        Each has its own cursor, so a batch for one scope cannot move another scope's cursor past objects it has
        not synced.

        Args:
            source: Source system name.
            scope_id: The project, space or repository the batch fetches.
            lane: Live updates or historical backfill.

        Returns:
            A batch whose `fetch_from` is the saved cursor minus the overlap, or `None` for a full sync.
        """
        key = cursor_key(source, scope_id, lane)
        cursor_value = await self._store.get_cursor(key)
        return Batch(
            source=source,
            scope_id=scope_id,
            fetch_from=effective_cursor(cursor_value, self._overlap_seconds),
            key=key,
            saved=cursor_value,
        )

    async def _count_failed_runs(
        self, batch: Batch, pending: list[Refusal], *, healthy: bool
    ) -> tuple[list[Refusal], int]:
        """Count one failed run for each blocking object.

        Returns the objects that reached the limit, and how many are still under it. A run where nothing resolved may
        be an outage, so its limit is higher. Past the limit an object is already dead-lettered and no longer blocks.
        """
        work_items, tenant_id = self._work_items, self._tenant_id
        if work_items is None or tenant_id is None:
            raise ValueError("cannot advance cursor: pending objects need a work-item store and a tenant")
        limit = self._max_attempts if healthy else self._max_attempts * _OUTAGE_ATTEMPT_FACTOR
        escalated: list[Refusal] = []
        still_blocking = 0
        for item in pending:
            attempts = await work_items.bump(
                tenant_id, batch.source, batch.scope_id, item.object_type, item.object_id, reason=item.reason
            )
            if attempts >= limit:  # `>=`: a dead letter that failed to write is retried next run
                escalated.append(item)
            else:
                still_blocking += 1
        return escalated, still_blocking

    async def _dead_letter_all(self, batch: Batch, items: list[Refusal]) -> None:
        """Write each refused or escalated object to the dead-letter store, before the cursor moves.

        The store must be idempotent: an object escalated on a run that did not move the cursor is written again.
        """
        if not items:
            return
        dead_letters, tenant_id = self._dead_letters, self._tenant_id
        if dead_letters is None or tenant_id is None:
            raise ValueError("cannot advance cursor: refusals need a dead-letter store and a tenant")
        for item in items:
            await dead_letters.dead_letter(
                tenant_id, batch.source, batch.scope_id, item.object_type, item.object_id, item.reason
            )

    async def advance(
        self,
        batch: Batch,
        new_cursor: str,
        outcomes: Iterable[Outcome],
        *,
        allow_empty: bool = False,
        refusals: Iterable[Refusal] = (),
        pending: Iterable[Refusal] = (),
    ) -> bool:
        """Move the cursor forward if every object in the batch is resolved. Returns whether the cursor was written.

        Resolved outcomes are written, skipped as unchanged, quarantined, and refused for good. A refused object
        (`REJECTED`) needs a `Refusal`, written to the dead-letter store before the cursor moves.

        A blocking outcome (`FAILED`, `DEFERRED`, `DEAD_LETTER`, or an object still pending) needs a `pending` record
        for each one. Its failed run is counted in the work-item store. Until the count reaches `max_attempts` the
        cursor stays put and the call returns False. At the limit the object is dead-lettered like a refusal, so the
        scope moves on; a dead-lettered object that is fetched again no longer blocks.

        An empty `outcomes` is refused unless `allow_empty=True`: a fetch that failed before yielding
        objects looks the same, and the cursor must not pass data that was never fetched.

        `set_cursor` is unconditional, so two overlapping runs for one source can move the cursor
        backwards. Run one writer per source at a time.
        """
        outcomes = list(outcomes)
        refusals = list(refusals)
        pending = list(pending)
        if not outcomes and not allow_empty:
            # No outcomes can mean the fetch failed before yielding anything; moving on would skip it.
            raise ValueError(
                "cannot advance cursor: no outcomes (pass allow_empty=True for a real empty batch)"
            )
        if Outcome.OK in outcomes:
            # OK is the result of an HTTP call, not an object landing: passing it is a caller bug.
            raise ValueError("cannot advance cursor: OK is an HTTP result, not an object outcome")
        unresolved = [o for o in outcomes if o not in _RESOLVED_OUTCOMES]
        permanent = [o for o in outcomes if o in _PERMANENT_OUTCOMES]
        if len(permanent) != len(refusals):
            raise ValueError(
                f"cannot advance cursor: {len(permanent)} refused outcome(s) but {len(refusals)} refusal record(s)"
            )
        if unresolved and not pending:
            # Each blocking outcome names an object, or it can never be counted or escalated: a caller bug, not a wait.
            raise ValueError(
                f"cannot advance cursor: {len(unresolved)} blocking outcome(s) need a pending record each"
            )
        if len(pending) != len(unresolved):
            raise ValueError(
                f"cannot advance cursor: {len(unresolved)} blocking outcome(s) but {len(pending)} pending record(s)"
            )
        if (refusals or pending) and (self._dead_letters is None or self._tenant_id is None):
            raise ValueError("cannot advance cursor: refusals need a dead-letter store and a tenant")
        if pending and self._work_items is None:
            raise ValueError("cannot advance cursor: pending objects need a work-item store")

        # Count this run's failure for each blocking object; at the limit it is escalated to a dead letter. A run where
        # nothing resolved may be an outage (a token, a redirect), so its limit is higher; see _count_failed_runs.
        healthy = any(o in _RESOLVED_OUTCOMES for o in outcomes)
        if Outcome.FAILED in unresolved:
            # A write or code failure (an unexpected exception, a storage error) is retried once fixed, never dead-lettered:
            # dead-lettering it would drop data a deploy or a recovered store would have kept.
            logger.error(
                "cursor not advanced: a failed write is retried, not dead-lettered; fix the code or the store"
            )
            return False
        escalated, still_blocking = (
            await self._count_failed_runs(batch, pending, healthy=healthy) if pending else ([], 0)
        )
        await self._dead_letter_all(batch, [*refusals, *escalated])
        if self._work_items is not None and self._tenant_id is not None:
            # Counts are of consecutive failures: only the objects still blocking the scope keep theirs.
            keep = {(item.object_type, item.object_id) for item in pending}
            await self._work_items.retain(self._tenant_id, batch.source, batch.scope_id, keep)
        if still_blocking:
            logger.warning(
                "cursor not advanced: objects still retrying",
                extra={"source": batch.source, "scope_id": batch.scope_id, "still_blocking": still_blocking},
            )
            return False
        if batch.saved is not None and _moves_back(new_cursor, batch.saved):
            # Never move the cursor back. An overlap-only batch, or a quiet scope whose connector returns its fetch start,
            # is resolved with the saved cursor kept: nothing newer exists to save. Checked after the counting above, so
            # a blocking object on this path still escalates.
            return False
        await self._store.set_cursor(batch.key, new_cursor)
        return True
