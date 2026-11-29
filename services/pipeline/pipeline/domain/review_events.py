"""Review-event capture (P-007): the outcomes of review, as append-only facts.

A review event says that something happened to a merge request or a page, and when. It is a fact about the process,
not about its content: no comment text, no names, no user ids, so there is nothing to erase and nothing to redact.

- GitLab merge request: one `comment` per human note (system notes are GitLab's own bookkeeping), numbered by review
  round; one `approved` per approver; one `merged` or `closed` outcome.
- Confluence page: one `revision` per version in the page history (decision records are revised, not replaced).

A review round starts when the author pushes a commit after reviewers have commented. Notes made before any push are
round 1; the first commit after a note opens round 2; and so on.

The event ID is a hash of tenant, source object, kind and the source's own key for the fact (note id, approver id,
version number), so the same fact seen in a later version of the raw object has the same ID and a store that inserts
only IDs it has not seen stays append-only without any update.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

KINDS = ("comment", "approved", "merged", "closed", "revision")


@dataclass(frozen=True)
class ReviewEvent:
    event_id: str
    tenant_id: str
    source: str
    object_type: str
    object_id: str
    kind: str  # one of KINDS
    occurred_at: (
        str | None
    )  # as the source gave it (ISO 8601); None when the source does not say
    detail: dict[str, Any] = field(default_factory=dict)  # numbers and flags only


def _id(tenant: str, source: str, object_id: str, kind: str, key: object) -> str:
    raw = "\x1f".join((tenant, source, object_id, kind, str(key)))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _dicts(value: Any) -> list[dict[str, Any]]:
    return (
        [v for v in value or [] if isinstance(v, dict)]
        if isinstance(value, list)
        else []
    )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _instant(value: Any) -> datetime:
    """The moment a source time names, in UTC. A missing, malformed or zone-less time is the earliest moment possible."""
    earliest = datetime.min.replace(tzinfo=UTC)
    if not isinstance(value, str):
        return earliest
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return earliest
    return parsed.astimezone(UTC) if parsed.tzinfo else earliest


def _gitlab_events(
    tenant: str, object_id: str, payload: dict[str, Any]
) -> list[ReviewEvent]:
    mr = payload.get("merge_request")
    mr = mr if isinstance(mr, dict) else {}

    def make(kind: str, key: object, at: str | None, **detail: Any) -> ReviewEvent:
        return ReviewEvent(
            _id(tenant, "gitlab", object_id, kind, key),
            tenant,
            "gitlab",
            "merge_request",
            object_id,
            kind,
            at,
            detail,
        )

    events: list[ReviewEvent] = []
    timeline: list[
        tuple[datetime, int, str, dict[str, Any]]
    ] = []  # (instant, order, "note" | "commit", item)
    for note in _dicts(payload.get("notes")):
        if not note.get("system") and note.get("id") is not None:
            timeline.append((_instant(note.get("created_at")), 0, "note", note))
    for commit in _dicts(payload.get("commits")):
        when = commit.get("created_at") or commit.get("committed_date")
        timeline.append((_instant(when), 1, "commit", commit))
    # Sorted by the real instant: GitLab writes notes as `...Z` and commits with offsets (`+03:00`), which do not sort
    # as text. Without a time an item sorts first, so no round can be told apart.
    timeline.sort(key=lambda t: (t[0], t[1]))
    review_round, commented = 1, False
    for _, _, what, item in timeline:
        if what == "commit":
            if commented:
                review_round, commented = review_round + 1, False
        else:
            commented = True
            events.append(
                make(
                    "comment",
                    item["id"],
                    _text(item.get("created_at")),
                    round=review_round,
                )
            )

    approvals = payload.get("approvals")
    approvers = (
        _dicts(approvals.get("approved_by")) if isinstance(approvals, dict) else []
    )
    for approver in approvers:
        user = approver.get("user")
        user_id = user.get("id") if isinstance(user, dict) else None
        if user_id is not None:
            events.append(make("approved", user_id, _text(approver.get("approved_at"))))

    state = mr.get("state")
    if state == "merged":
        events.append(make("merged", "merged", _text(mr.get("merged_at"))))
    elif state == "closed":
        events.append(make("closed", "closed", _text(mr.get("closed_at"))))
    return events


def _confluence_events(
    tenant: str, object_id: str, payload: dict[str, Any]
) -> list[ReviewEvent]:
    events: list[ReviewEvent] = []
    for version in _dicts(payload.get("versions")):
        number = version.get("number")
        if not isinstance(number, int):
            continue
        events.append(
            ReviewEvent(
                _id(tenant, "confluence", object_id, "revision", number),
                tenant,
                "confluence",
                "page",
                object_id,
                "revision",
                _text(version.get("when")) or _text(version.get("createdAt")),
                {"version": number, "minor_edit": bool(version.get("minorEdit"))},
            )
        )
    return events


def review_events(
    tenant_id: str,
    source: str,
    object_type: str,
    object_id: str,
    payload: dict[str, Any],
) -> list[ReviewEvent]:
    """The review events in one raw object, in a stable order. A type with none gives an empty list."""
    if source == "gitlab" and object_type == "merge_request":
        return _gitlab_events(tenant_id, object_id, payload)
    if source == "confluence" and object_type == "page":
        return _confluence_events(tenant_id, object_id, payload)
    return []
