"""Review-event capture: facts about review, taken from raw merge requests and page histories."""

from pipeline.domain.review_events import review_events
from pipeline.ports import RawObject
from pipeline.service import PipelineDeps, process_raw_event

from tests.test_raw_event import TENANT_A, TENANT_B, World, event

T = TENANT_A


def mr(**extra):
    payload = {
        "merge_request": {"iid": 1, "state": "opened"},
        "notes": [],
        "commits": [],
        "approvals": {"approved_by": []},
    }
    payload.update(extra)
    return payload


def kinds(payload, tenant=T):
    return [
        (e.kind, e.detail)
        for e in review_events(tenant, "gitlab", "merge_request", "7!1", payload)
    ]


def test_a_comment_after_a_push_opens_the_next_review_round():
    payload = mr(
        notes=[
            {"id": 1, "created_at": "2026-01-01T10:00:00Z", "system": False},
            {"id": 2, "created_at": "2026-01-01T10:05:00Z", "system": False},
            {"id": 3, "created_at": "2026-01-02T09:00:00Z", "system": False},
        ],
        commits=[{"id": "a", "created_at": "2026-01-01T12:00:00Z"}],
    )
    assert [d["round"] for _, d in kinds(payload)] == [1, 1, 2]


def test_commits_before_any_comment_do_not_open_a_round_and_system_notes_are_not_comments():
    payload = mr(
        notes=[
            {"id": 1, "created_at": "2026-01-02T00:00:00Z", "system": True},
            {"id": 2, "created_at": "2026-01-02T00:00:00Z", "system": False},
        ],
        commits=[{"id": "a", "created_at": "2026-01-01T00:00:00Z"}],
    )
    assert kinds(payload) == [("comment", {"round": 1})]


def test_approvals_and_the_outcome_are_events_and_carry_no_people_or_text():
    payload = mr(
        notes=[{"id": 1, "body": "secret text", "author": {"id": 9}, "system": False}],
        approvals={"approved_by": [{"user": {"id": 9, "name": "Ann"}}, {"user": {}}]},
    )
    payload["merge_request"].update(state="merged", merged_at="2026-01-03T00:00:00Z")
    events = review_events(T, "gitlab", "merge_request", "7!1", payload)
    assert [e.kind for e in events] == ["comment", "approved", "merged"]
    assert events[2].occurred_at == "2026-01-03T00:00:00Z"
    assert "secret text" not in repr(events) and "Ann" not in repr(events)


def test_the_same_fact_has_the_same_id_every_time_and_tenants_never_share_ids():
    payload = mr(notes=[{"id": 1, "system": False}])
    first = review_events(T, "gitlab", "merge_request", "7!1", payload)
    again = review_events(T, "gitlab", "merge_request", "7!1", payload)
    other = review_events(TENANT_B, "gitlab", "merge_request", "7!1", payload)
    assert first == again and first[0].event_id != other[0].event_id


def test_every_page_version_is_a_revision_and_a_malformed_entry_is_skipped():
    page = {
        "page": {"id": "10"},
        "versions": [
            {"number": 1, "when": "2026-01-01T00:00:00Z"},
            {"number": 2, "when": "2026-01-02T00:00:00Z", "minorEdit": True},
            {"number": "x"},
            "junk",
        ],
    }
    events = review_events(T, "confluence", "page", "10", page)
    assert [(e.detail["version"], e.detail["minor_edit"]) for e in events] == [
        (1, False),
        (2, True),
    ]


def test_other_object_types_and_malformed_payloads_give_nothing():
    assert review_events(T, "jira", "issue", "PAY-1", {}) == []
    assert kinds({"notes": "x", "commits": [1], "approvals": []}) == []


class MemoryReviewStore:
    def __init__(self):
        self.events, self.commits, self.closed = {}, 0, 0

    def append(self, events):
        new = [e for e in events if e.event_id not in self.events]
        self.events.update({e.event_id: e for e in new})
        return len(new)

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed += 1


def test_the_worker_appends_review_events_once_however_often_the_message_arrives():
    ev = event(object_id="7!1", source="gitlab", object_type="merge_request")
    payload = mr(notes=[{"id": 1, "system": False}])
    payload["merge_request"]["web_url"] = (
        "https://gitlab.example/g/r/-/merge_requests/1"
    )
    world = World({ev.object_key: RawObject(payload, "v1")})
    store = MemoryReviewStore()
    deps = world.deps()
    deps = PipelineDeps(
        **{**deps.__dict__, "review_event_store_factory": lambda t: store}
    )
    process_raw_event(ev, "t", deps)
    process_raw_event(ev, "t", deps)
    assert len(store.events) == 1 and store.closed == 2


def test_without_a_review_store_nothing_is_captured_and_the_chunks_still_come_out():
    ev = event(object_id="7!1", source="gitlab", object_type="merge_request")
    payload = mr(notes=[{"id": 1, "system": False}])
    payload["merge_request"]["web_url"] = (
        "https://gitlab.example/g/r/-/merge_requests/1"
    )
    world = World({ev.object_key: RawObject(payload, "v1")})
    process_raw_event(ev, "t", world.deps())
    assert "gitlab/merge_request/7!1" in world.stores[T].rows


def test_rounds_follow_the_real_time_when_notes_and_commits_use_different_offsets():
    payload = mr(
        notes=[{"id": 1, "created_at": "2026-01-01T10:00:00Z", "system": False}],
        commits=[
            {"id": "a", "created_at": "2026-01-01T12:30:00+03:00"}
        ],  # 09:30 UTC: before the note
    )
    assert [d["round"] for _, d in kinds(payload)] == [1]
    payload["commits"][0]["created_at"] = (
        "2026-01-01T14:00:00+03:00"  # 11:00 UTC: after it
    )
    payload["notes"].append(
        {"id": 2, "created_at": "2026-01-01T12:00:00Z", "system": False}
    )
    assert [d["round"] for _, d in kinds(payload)] == [1, 2]
