"""Cursor manager: the overlap window and the batch-advance rule.

Generic — no source-specific cursor encoding here. Uses the exact `CursorStorePort`
(`get_cursor`/`set_cursor`, no version parameter — see ports/cursor_store.py).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from usep.ingestion.domain.outcome import Outcome
from usep.ingestion.ports.cursor_store import CursorStorePort

DEFAULT_OVERLAP_SECONDS = 300
_DATE_ONLY_LENGTH = len("2026-01-01")
# The time of day that `_format_like` can write back: HH[:MM[:SS[.fraction]]] and an optional zone.
_TIME_FORM = re.compile(r"\d{2}(:\d{2}(:\d{2}(\.\d+)?)?)?(Z|z|[+-]\d{2}:?\d{2})?")
_RESOLVED_OUTCOMES = frozenset({Outcome.WRITTEN, Outcome.SKIPPED_UNCHANGED, Outcome.QUARANTINED})


def effective_cursor(cursor_value: str | None, overlap_seconds: int) -> str | None:
    """Return the cursor moved back by the overlap, when it is a timestamp.

    The cursor's encoding is opaque in general: a value that is not an ISO-8601 timestamp, such as a
    commit SHA, is returned unchanged.
    """
    if cursor_value is None or overlap_seconds <= 0:
        return cursor_value
    if "-" not in cursor_value:
        return cursor_value  # fromisoformat also accepts an opaque ID such as "20260101" as a date
    if len(cursor_value) <= _DATE_ONLY_LENGTH:
        return cursor_value  # a date has no time of day to move back
    if not _TIME_FORM.fullmatch(cursor_value[_DATE_ONLY_LENGTH + 1 :]):
        return cursor_value  # a form we cannot write back exactly, such as basic format `T100000`
    try:
        moved = datetime.fromisoformat(cursor_value) - timedelta(seconds=overlap_seconds)
    except (ValueError, OverflowError):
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


@dataclass(frozen=True, slots=True)
class Batch:
    """One fetch batch: the source and the cursor to fetch from.

    `fetch_from` is already moved back by the overlap.
    """

    source: str
    fetch_from: str | None


class CursorManager:
    """Tracks how far each source has been synced and decides when the cursor may move forward."""

    def __init__(self, store: CursorStorePort, *, overlap_seconds: int = DEFAULT_OVERLAP_SECONDS) -> None:
        """Build the manager.

        Args:
            store: Where cursors are saved.
            overlap_seconds: How far before the saved cursor the next fetch starts.
        """
        self._store = store
        self._overlap_seconds = overlap_seconds

    async def start_batch(self, source: str) -> Batch:
        """Start a batch for a source.

        Args:
            source: Source system name.

        Returns:
            A batch whose `fetch_from` is the saved cursor minus the overlap, or `None` for a full sync.
        """
        cursor_value = await self._store.get_cursor(source)
        return Batch(source=source, fetch_from=effective_cursor(cursor_value, self._overlap_seconds))

    async def advance(
        self, batch: Batch, new_cursor: str, outcomes: Iterable[Outcome], *, allow_empty: bool = False
    ) -> None:
        """Move the cursor forward only if every object in the batch is resolved.

        Resolved outcomes are written, skipped as unchanged and quarantined. Anything else blocks
        the cursor, deliberately:

        - `FAILED` and a pending object are retried, so the cursor must not pass them.
        - `OK` is the result of an HTTP call, not of an object landing; the object still has to be
          written, so it is not a final outcome.
        - `DEFERRED`, `REJECTED` and `DEAD_LETTER` block until the pipeline durably records the
          object and, for a deferral, when to retry it. Nothing records them yet, so letting the
          cursor pass would lose the object. Moving past them is a decision for the connector
          owners, who must also say what stores them first.

        An empty `outcomes` is refused unless `allow_empty=True`: a fetch that failed before yielding
        objects looks the same, and the cursor must not pass data that was never fetched.

        `set_cursor` is unconditional, so two overlapping runs for one source can move the cursor
        backwards. Run one writer per source at a time.
        """
        outcomes = list(outcomes)
        if not outcomes and not allow_empty:
            # No outcomes can mean the fetch failed before yielding anything; moving on would skip it.
            raise ValueError(
                "cannot advance cursor: no outcomes (pass allow_empty=True for a real empty batch)"
            )
        unresolved = [o for o in outcomes if o not in _RESOLVED_OUTCOMES]
        if unresolved:
            accepted = sorted(str(o) for o in _RESOLVED_OUTCOMES)
            raise ValueError(
                f"cannot advance cursor: unresolved outcomes {[str(o) for o in unresolved]}; "
                f"only {accepted} are final"
            )
        await self._store.set_cursor(batch.source, new_cursor)
