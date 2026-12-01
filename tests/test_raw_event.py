"""The SQS flow: a raw-object message to stored chunks (process_raw_event) and the Lambda handler around it. All fakes."""

import json
import threading

import pytest
from pipeline.adapters.beautifulsoup import Bs4Sections
from pipeline.adapters.sqs_lambda import (
    MIN_REMAINING_MS,
    BadMessage,
    make_handler,
    parse_message,
)
from pipeline.domain.item import Access
from pipeline.domain.raw_event import RawObjectEvent
from pipeline.ports import RawObject, ReplaceResult
from pipeline.service import PipelineDeps, process_raw_event

from tests.test_normalizer import adf, gitlab_raw, jira_raw
from tests.test_pipeline import Audit, MemoryTextStore

TENANT_A = "0192f3a0-0000-7000-8000-00000000000a"
TENANT_B = "0192f3a0-0000-7000-8000-00000000000b"
CARD = "4111 1111 1111 1111"


def event(
    object_id="PAY-1",
    source="jira",
    object_type="issue",
    content_hash="h1",
    tenant=TENANT_A,
    scope="PAY",
    acl_ref="mapped",  # the writer's value once the source permission is mapped; tests of the default set it back
):
    key = f"raw/{tenant}/{source}/{scope}/{object_type}/{object_id}/{content_hash}.json"
    return RawObjectEvent(
        "ev-1",
        tenant,
        source,
        scope,
        object_type,
        object_id,
        key,
        content_hash,
        "run-1",
        acl_ref=acl_ref,
    )


class Reader:
    """Stands in for the S3 + raw index + key management reader. `objects` maps an object key to what reading it gives."""

    def __init__(self, objects):
        self.objects, self.read_keys = objects, []

    def read(self, ev):
        self.read_keys.append(ev.object_key)
        result = self.objects[ev.object_key]
        if isinstance(result, Exception):
            raise result
        return result


class MemoryChunkStore:
    """One tenant's chunk rows, keyed by origin, with the version rule the real store must follow."""

    def __init__(self):
        self.rows, self.commits, self.closed = {}, 0, 0
        self.locks, self.held = (
            {},
            threading.local(),
        )  # one lock per origin, held per thread

    def lock_origin(self, origin):
        lock = self.locks.setdefault(origin, threading.Lock())
        lock.acquire()
        self.held.locks = [*getattr(self.held, "locks", []), lock]

    def replace_object_chunks(self, origin, version, chunks):
        current = self.rows.get(origin)
        if current and current[0] > version:
            live = {c.evidence_ref for c in current[1]}
            return ReplaceResult("stale", sorted({c.evidence_ref for c in chunks} - live))
        old = {c.evidence_ref for c in current[1]} if current else set()
        self.rows[origin] = (version, list(chunks))
        return ReplaceResult("replaced", sorted(old - {c.evidence_ref for c in chunks}))

    def close_object_chunks(self, origin, version):
        current = self.rows.get(origin)
        if current and current[0] > version:
            return "stale"
        chunks = current[1] if current else []
        for chunk in chunks:
            chunk.visible_principals, chunk.external_model_allowed = [], False
        self.rows[origin] = (version, chunks)
        return "closed"

    def live_version(self, origin):
        return self.rows.get(origin, (None, []))[0]

    def delete_object_chunks(self, origin, object_key):
        version, chunks = self.rows.get(origin, (None, []))
        gone = [c for c in chunks if c.source_object_key == object_key]  # only what came from this raw object
        kept = [c for c in chunks if c.source_object_key != object_key]
        if kept:
            self.rows[origin] = (version, kept)
        else:
            self.rows.pop(origin, None)
        return [c.evidence_ref for c in gone]

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed += 1
        for lock in getattr(self.held, "locks", []):
            lock.release()
        self.held.locks = []


class World:
    def __init__(self, objects, resolver=None):
        self.audit, self.reader, self.resolver = Audit(), Reader(objects), resolver
        self.stores, self.texts, self.opened = {}, {}, []

    def deps(self):
        def chunk_store(tenant):
            self.opened.append(tenant)
            return self.stores.setdefault(tenant, MemoryChunkStore())

        return PipelineDeps(
            repo_factory=lambda t: None,
            audit_factory=self.audit.factory,
            html=Bs4Sections(),
            text_store_factory=lambda t: self.texts.setdefault(t, MemoryTextStore(t)),
            raw_reader_factory=lambda t: self.reader,
            chunk_store_factory=chunk_store,
            access_resolver_factory=(lambda t: self.resolver) if self.resolver else None,
        )


def run(world, ev, trace="t-1"):
    return process_raw_event(ev, trace, world.deps())


def ids_by_text(store, origin="jira/issue/PAY-1"):
    return {c.text: c.chunk_id for c in store.rows[origin][1]}


def test_a_raw_object_becomes_chunks_with_text_in_the_text_store_and_rows_in_the_chunk_store():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "2026-11-26T10:00:00.000Z")})
    result = run(world, ev)
    assert (result.status, result.chunks) == ("processed", 3)
    store, texts = world.stores[TENANT_A], world.texts[TENANT_A]
    version, chunks = store.rows["jira/issue/PAY-1"]
    assert version == "2026-11-26T10:00:00.000Z" and [c.origin for c in chunks] == ["jira/issue/PAY-1"] * 3
    assert all(
        c.source_object_key == ev.object_key for c in chunks
    )  # a citation points at the exact raw version
    assert all(texts.objects[c.evidence_ref] == c.text for c in chunks)  # every row points at stored text
    assert all(c.origin == "jira/issue/PAY-1" for c in chunks)
    assert store.commits == 1 and store.closed == 1
    done = [r for r in world.audit.rows if r["action"] == "raw_object_processed"]
    assert (
        len(done) == 1
        and done[0]["chunks"] == 3
        and done[0]["tenant_id"] == TENANT_A
        and "Retry" not in str(done)
    )


def test_the_same_message_twice_changes_nothing():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    run(world, ev)
    first = {c.chunk_id: c.text for c in world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]}
    objects = dict(world.texts[TENANT_A].objects)
    assert run(world, ev).status == "processed"  # SQS delivers at least once
    assert {c.chunk_id: c.text for c in world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]} == first
    assert world.texts[TENANT_A].objects == objects and getattr(world.texts[TENANT_A], "deleted", []) == []


def test_a_new_version_keeps_the_ids_of_unchanged_chunks_so_they_are_not_stored_or_embedded_again():
    v1, v2 = event(content_hash="h1"), event(content_hash="h2")
    changed = jira_raw(comments=("first comment", "second comment", "a third comment"))
    changed["fields"]["description"] = adf(
        "Add retries with backoff."
    )  # the title stays: it is part of every chunk's context
    world = World(
        {
            v1.object_key: RawObject(jira_raw(), "v1"),
            v2.object_key: RawObject(changed, "v2"),
        }
    )
    run(world, v1)
    before = ids_by_text(world.stores[TENANT_A])
    run(world, v2)
    after = ids_by_text(world.stores[TENANT_A])
    assert (
        after["first comment"] == before["first comment"]
        and after["second comment"] == before["second comment"]
    )
    assert "a third comment" in after and len(after) == 4
    head_before = next(i for t, i in before.items() if "Add retries." in t)
    head_after = next(i for t, i in after.items() if "with backoff" in t)
    assert head_before != head_after  # the changed chunk is a new chunk
    assert (
        world.stores[TENANT_A].rows["jira/issue/PAY-1"][1][0].source_object_key == v2.object_key
    )  # evidence is the new version
    assert len(world.texts[TENANT_A].deleted) == 1  # only the replaced head chunk's text was removed


def test_chunks_that_no_longer_exist_lose_their_text_but_a_text_still_in_use_is_never_deleted():
    v1, v2 = event(content_hash="h1"), event(content_hash="h2")
    world = World(
        {
            v1.object_key: RawObject(jira_raw(comments=("keep me", "drop me")), "v1"),
            v2.object_key: RawObject(jira_raw(comments=("keep me",)), "v2"),
        }
    )
    run(world, v1)
    gone = ids_by_text(world.stores[TENANT_A])["drop me"]
    result = run(world, v2)
    texts = world.texts[TENANT_A]
    assert result.removed == 1 and texts.deleted == [f"evidence/{TENANT_A}/{gone}"]
    kept = world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]
    assert all(c.evidence_ref in texts.objects for c in kept)  # nothing the rows point at was deleted


def test_an_older_version_arriving_late_changes_nothing():
    old, new = event(content_hash="h1"), event(content_hash="h2")
    world = World(
        {
            old.object_key: RawObject(jira_raw(comments=("old",)), "2026-11-26T09:00:00.000Z"),
            new.object_key: RawObject(jira_raw(comments=("new",)), "2026-11-26T10:00:00.000Z"),
        }
    )
    run(world, new)
    rows = list(world.stores[TENANT_A].rows["jira/issue/PAY-1"][1])
    assert run(world, old).status == "stale"  # the queue is not ordered
    assert world.stores[TENANT_A].rows["jira/issue/PAY-1"][1] == rows
    assert set(world.texts[TENANT_A].objects) == {
        c.evidence_ref for c in rows
    }  # the texts the late attempt wrote were removed again; the live ones stay
    assert [r["action"] for r in world.audit.rows if r["action"] == "raw_object_stale"] == [
        "raw_object_stale"
    ]


def test_an_erased_object_loses_its_chunks_and_texts():
    ev, erased = event(content_hash="h1"), event(content_hash="h1")
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    run(world, ev)
    refs = {c.evidence_ref for c in world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]}
    world.reader.objects[ev.object_key] = None  # tombstoned: the key is gone, so it cannot be read
    result = run(world, erased)
    assert (result.status, result.removed) == ("erased", 3)
    assert "jira/issue/PAY-1" not in world.stores[TENANT_A].rows and not (
        refs & set(world.texts[TENANT_A].objects)
    )
    assert [r["removed"] for r in world.audit.rows if r["action"] == "raw_object_erased"] == [3]


def test_erasing_an_old_version_leaves_the_chunks_a_newer_readable_version_made():
    v1, v2 = event(content_hash="h1"), event(content_hash="h2")
    world = World(
        {
            v1.object_key: RawObject(jira_raw(comments=("old only",)), "v1"),
            v2.object_key: RawObject(jira_raw(comments=("new only",)), "v2"),
        }
    )
    run(world, v1)
    run(world, v2)
    rows = list(world.stores[TENANT_A].rows["jira/issue/PAY-1"][1])
    assert all(
        c.source_object_key == v2.object_key for c in rows
    )  # every row names the version it now comes from
    world.reader.objects[v1.object_key] = None  # v1 is erased, or a late message for it is delivered again
    result = run(world, v1)
    assert (result.status, result.removed) == ("erased", 0)
    assert (
        world.stores[TENANT_A].rows["jira/issue/PAY-1"][1] == rows
    )  # the live version's chunks are untouched
    assert all(c.evidence_ref in world.texts[TENANT_A].objects for c in rows)  # and so are their texts
    world.reader.objects[v2.object_key] = None  # now the live version is erased too
    assert run(world, v2).removed == len(rows) and "jira/issue/PAY-1" not in world.stores[TENANT_A].rows


def test_an_object_type_nobody_maps_is_skipped_and_audited_and_leaves_stored_chunks_alone():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    run(world, ev)
    other = event(object_id="F-1", source="figma", object_type="file")
    world.reader.objects[other.object_key] = RawObject({"pages": []}, "v1")
    assert run(world, other).status == "skipped"
    assert set(world.stores[TENANT_A].rows) == {"jira/issue/PAY-1"}
    skipped = next(r for r in world.audit.rows if r["action"] == "raw_object_skipped")
    assert skipped["source"] == "figma" and skipped["tenant_id"] == TENANT_A


def test_two_tenants_with_the_same_issue_never_share_a_chunk_id():
    a, b = event(tenant=TENANT_A), event(tenant=TENANT_B)
    world = World(
        {
            a.object_key: RawObject(jira_raw(), "v1"),
            b.object_key: RawObject(jira_raw(), "v1"),
        }
    )
    run(world, a)
    run(world, b)
    ids_a = {c.chunk_id for c in world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]}
    ids_b = {c.chunk_id for c in world.stores[TENANT_B].rows["jira/issue/PAY-1"][1]}
    assert ids_a and ids_b and not (ids_a & ids_b)
    assert world.opened == [TENANT_A, TENANT_B]  # each tenant's own store


def test_sensitive_data_is_redacted_before_anything_is_stored_and_only_counts_are_audited():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(comments=(f"pay with {CARD}",)), "v1")})
    run(world, ev)
    stored = " ".join(world.texts[TENANT_A].objects.values())
    assert CARD not in stored and "[REDACTED:card_number]" in stored
    event_row = next(r for r in world.audit.rows if r["action"] == "pii_filtered")
    assert event_row["counts"] == {"card_number": 1} and CARD not in str(world.audit.rows)


def test_a_raw_object_with_sensitive_data_raises_a_data_protection_alert_with_counts_only():
    calls = []

    class Sink:
        def alert(self, trace_id, where, counts):
            calls.append((where, dict(counts)))

    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(comments=(f"pay with {CARD}",)), "v1")})
    deps = PipelineDeps(**{**world.deps().__dict__, "alert_factory": lambda t: Sink()})
    process_raw_event(ev, "t-1", deps)
    assert calls == [(ev.object_key, {"card_number": 1})]
    clean = event(object_id="PAY-2")
    calls.clear()
    world.reader.objects[clean.object_key] = RawObject(jira_raw(comments=("all fine",)), "v1")
    process_raw_event(clean, "t-2", deps)
    assert calls == []  # nothing redacted, no alert


def test_a_failing_alert_sink_raises_so_the_message_is_retried_and_nothing_is_stored():
    class Down:
        def alert(self, trace_id, where, counts):
            raise ConnectionError("alerts down")

    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(comments=(f"pay with {CARD}",)), "v1")})
    deps = PipelineDeps(**{**world.deps().__dict__, "alert_factory": lambda t: Down()})
    with pytest.raises(ConnectionError):
        process_raw_event(ev, "t-1", deps)
    assert world.stores[TENANT_A].rows == {}
    assert not any(store.objects for store in world.texts.values())  # no chunk text was written either


def test_a_failure_raises_so_the_message_is_retried_and_nothing_half_written_remains():
    ev = event()
    world = World({ev.object_key: ConnectionError("index not ready")})
    with pytest.raises(ConnectionError):
        run(world, ev)
    assert world.stores == {} and world.opened == []
    deps = World({}).deps()
    deps.raw_reader_factory = None
    with pytest.raises(RuntimeError, match="no raw reader"):
        process_raw_event(ev, "t", deps)


# ---------- the queue message and the Lambda handler ----------


def message(ev=None, **changes):
    ev = ev or event()
    body = {
        "event_id": ev.event_id,
        "schema_version": "1.0",
        "tenant_id": ev.tenant_id,
        "source": ev.source,
        "scope_id": ev.scope_id,
        "object_type": ev.object_type,
        "object_id": ev.object_id,
        "object_key": ev.object_key,
        "content_hash": ev.content_hash,
        "run_id": ev.run_id,
        "checkpoint": "c-1",
    }
    return json.dumps({**body, **changes})


def test_a_valid_message_becomes_an_event_and_a_sns_wrapper_is_opened():
    parsed = parse_message(message())
    assert parsed == RawObjectEvent(
        "ev-1",
        TENANT_A,
        "jira",
        "PAY",
        "issue",
        "PAY-1",
        event().object_key,
        "h1",
        "run-1",
        "c-1",
    )
    assert parsed.origin == "jira/issue/PAY-1"
    assert parse_message(json.dumps({"Type": "Notification", "Message": message()})) == parsed
    assert parse_message(message(checkpoint=None)).checkpoint is None


def test_a_message_that_cannot_be_trusted_is_refused_without_guessing():
    s3_notification = json.dumps({"Records": [{"eventSource": "aws:s3", "s3": {"object": {"key": "raw/x"}}}]})
    cases = {
        "not json": "not json at all",
        "a list": "[1]",
        "an S3 notification": s3_notification,
        "another schema": message(schema_version="2.0"),
        "missing field": message(source=""),
        "number as id": message(object_id=5),
        "tenant not uuid v7": message(tenant_id="123"),
        "key of another tenant": message(object_key=event(tenant=TENANT_B).object_key),
        "key of another object": message(object_key=event(object_id="PAY-2").object_key),
        "SNS body not json": json.dumps({"Type": "Notification", "Message": "x"}),
    }
    for name, body in cases.items():
        with pytest.raises(BadMessage):
            parse_message(body)
        assert name


class Context:
    def __init__(self, remaining_ms):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


def records(*bodies):
    return {"Records": [{"messageId": f"m{i}", "body": body} for i, body in enumerate(bodies)]}


def test_the_handler_reports_only_the_failed_messages_so_the_rest_leave_the_queue():
    good, broken = event(object_id="PAY-1"), event(object_id="PAY-2")
    world = World(
        {
            good.object_key: RawObject(jira_raw(), "v1"),
            broken.object_key: ConnectionError("index not ready"),
        }
    )
    handler = make_handler(world.deps())
    response = handler(
        records(message(good), "garbage", message(broken), message(good)),
        Context(300_000),
    )
    assert response == {"batchItemFailures": [{"itemIdentifier": "m1"}, {"itemIdentifier": "m2"}]}
    assert (
        "jira/issue/PAY-1" in world.stores[TENANT_A].rows
    )  # the good ones were processed, the second one twice
    failed = [r for r in world.audit.rows if r["action"] == "raw_object_failed"]
    assert len(failed) == 1 and failed[0]["error"] == "ConnectionError" and failed[0]["tenant_id"] == TENANT_A
    assert "index not ready" not in str(world.audit.rows)  # the type only, never the message


def test_the_handler_hands_back_what_it_did_not_start_when_time_is_nearly_up_but_always_does_the_first_message():
    first, second = event(object_id="PAY-1"), event(object_id="PAY-2")
    world = World(
        {
            first.object_key: RawObject(jira_raw(), "v1"),
            second.object_key: RawObject(jira_raw(), "v1"),
        }
    )
    handler = make_handler(world.deps())
    response = handler(records(message(first), message(second)), Context(MIN_REMAINING_MS - 1))
    assert response == {
        "batchItemFailures": [{"itemIdentifier": "m1"}]
    }  # the second was not started: back to the queue
    assert (
        world.reader.read_keys == [first.object_key] * 2  # read, then re-checked under the lock
        and "jira/issue/PAY-1" in world.stores[TENANT_A].rows
    )
    assert handler({"Records": []}) == {"batchItemFailures": []}  # an empty batch, and no context, are fine
    assert handler(records(message(first))) == {"batchItemFailures": []}


def test_a_function_timeout_shorter_than_the_safety_margin_still_makes_progress():
    events = [event(object_id=f"PAY-{i}") for i in range(3)]
    world = World({e.object_key: RawObject(jira_raw(), "v1") for e in events})
    handler = make_handler(world.deps())
    pending = [message(e) for e in events]
    for _ in range(
        3
    ):  # each delivery of the batch gets 15 seconds in all: one message per delivery, none is lost
        response = handler(records(*pending), Context(15_000))
        failed = {f["itemIdentifier"] for f in response["batchItemFailures"]}
        pending = [body for i, body in enumerate(pending) if f"m{i}" in failed]
    assert (
        pending == [] and len(world.reader.read_keys) == 2 * 3
    )  # every message was processed, once, despite the short timeout


class Resolver:
    """Stands in for the access resolver that will be built from the source's real permissions."""

    def __init__(self, access):
        self.access, self.items = access, []

    def resolve(self, item, redactions):
        self.items.append((item.object_type, item.object_id))
        return self.access


def test_chunks_are_closed_until_an_access_resolver_opens_them():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    run(world, ev)
    chunks = world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]
    assert chunks and all(
        c.visible_principals == [] and c.sensitivity == 3 and not c.external_model_allowed for c in chunks
    )
    done = next(r for r in world.audit.rows if r["action"] == "raw_object_processed")
    assert done["no_reader"] == len(chunks) and done["external_blocked"] == len(
        chunks
    )  # visible to the operators


def test_an_access_resolver_sets_readers_sensitivity_and_the_egress_flag_on_every_chunk_of_every_item():
    ev = event(object_id="123!45", source="gitlab", object_type="merge_request")
    access = Access(
        principals=("group:leads", "visibility:private"),
        scopes=("project:PAY",),
        acl_known=True,
        sensitivity=1,
        external_model_allowed=True,
    )
    resolver = Resolver(access)
    world = World({ev.object_key: RawObject(gitlab_raw(), "v1")}, resolver=resolver)
    run(world, ev)
    chunks = world.stores[TENANT_A].rows["gitlab/merge_request/123!45"][1]
    assert len({c.parent_entity_id for c in chunks}) == 3  # the request and its two commits
    assert all(
        c.visible_principals == ["group:leads", "visibility:private"]
        and c.scopes == ["project:PAY"]
        and c.sensitivity == 1
        and c.external_model_allowed
        for c in chunks
    )
    assert [kind for kind, _ in resolver.items] == [
        "merge_request",
        "commit",
        "commit",
    ]  # asked once per item


def test_principals_without_a_known_access_list_are_dropped_so_a_scope_alone_opens_nothing():
    ev = event()
    resolver = Resolver(
        Access(
            principals=("group:x",),
            scopes=("project:PAY",),
            acl_known=False,
            external_model_allowed=True,
        )
    )
    world = World({ev.object_key: RawObject(jira_raw(), "v1")}, resolver=resolver)
    run(world, ev)
    chunks = world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]
    assert all(
        c.visible_principals == [] and c.scopes == ["project:PAY"] for c in chunks
    )  # nobody may read them yet


def test_the_harvested_acl_on_a_message_is_kept_without_anything_that_is_not_text():
    acl = {"visibility": "internal", "groups": ["a", "b"], "id": 7, "x": {"y": 1}}
    assert parse_message(message(source_acl=acl)).source_acl == {
        "visibility": "internal",
        "groups": ["a", "b"],
    }
    assert parse_message(message(acl={"space_key": "ENG"})).source_acl == {"space_key": "ENG"}
    assert parse_message(message()).source_acl == {}
    assert parse_message(message(source_acl="x")).source_acl == {}


def test_a_message_without_a_mapped_permission_is_owners_only_and_any_other_value_is_kept():
    assert parse_message(message()).acl_ref == "owners-only"
    assert parse_message(message(acl_ref="")).acl_ref == "owners-only"
    assert parse_message(message(acl_ref=5)).acl_ref == "owners-only"
    assert parse_message(message(acl_ref="mapped")).acl_ref == "mapped"


def test_an_erasure_that_fails_on_the_texts_does_not_commit_so_the_retry_finds_the_rows():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    run(world, ev)
    world.reader.objects[ev.object_key] = None
    texts = world.texts[TENANT_A]
    commits = world.stores[TENANT_A].commits

    def throttled(refs):
        raise RuntimeError("slow down")

    texts.delete = throttled
    with pytest.raises(RuntimeError):
        run(world, ev)
    assert world.stores[TENANT_A].commits == commits  # the row delete was not committed


def test_two_versions_at_once_never_delete_a_text_the_other_made_live():
    v1, v2, v3 = (event(content_hash=h) for h in ("h1", "h2", "h3"))
    world = World(
        {
            v1.object_key: RawObject(jira_raw(comments=("shared",)), "v1"),
            v2.object_key: RawObject(jira_raw(comments=("other",)), "v2"),
            v3.object_key: RawObject(jira_raw(comments=("shared",)), "v3"),
        }
    )
    run(world, v1)
    texts = world.texts[TENANT_A]
    paused, resume = threading.Event(), threading.Event()
    delete = texts.delete

    def slow_delete(refs):  # v2 stops after replacing, before deleting the old texts
        if threading.current_thread().name == "v2" and refs:
            paused.set()
            resume.wait(5)
        delete(refs)

    texts.delete = slow_delete
    first = threading.Thread(target=run, args=(world, v2), name="v2")
    first.start()
    assert paused.wait(5)
    second = threading.Thread(target=run, args=(world, v3), name="v3")
    second.start()
    second.join(0.5)  # v3 waits for v2's lock on the origin
    assert second.is_alive()
    resume.set()
    first.join(5)
    second.join(5)
    rows = world.stores[TENANT_A].rows["jira/issue/PAY-1"]
    assert rows[0] == "v3" and all(c.evidence_ref in texts.objects for c in rows[1])


def test_an_ingest_whose_object_is_erased_while_it_works_stores_nothing():
    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    read, inside, go = world.reader.read, threading.Event(), threading.Event()
    results = []

    def slow_read(e):
        result = read(e)
        if threading.current_thread().name == "ingest" and not go.is_set():
            inside.set()
            go.wait(5)
        return result

    world.reader.read = slow_read
    ingest = threading.Thread(target=lambda: results.append(run(world, ev).status), name="ingest")
    ingest.start()
    assert inside.wait(5)  # the ingest has read the object and is working on it
    world.reader.objects[ev.object_key] = None
    assert run(world, ev).status == "erased"  # the erasure doesn't wait: nothing is locked yet
    go.set()
    ingest.join(5)
    assert results == ["erased"]  # the re-read under the lock saw the erasure
    assert "jira/issue/PAY-1" not in world.stores[TENANT_A].rows
    assert world.texts[TENANT_A].objects == {}  # nothing of the erased object is left


def _claims_world(*versions):
    from tests.test_claims import MemoryClaimStore

    events = [event(content_hash=f"h{i}") for i, _ in enumerate(versions)]
    world = World(
        {
            e.object_key: RawObject(jira_raw(comments=(comment,)), f"v{i}")
            for i, (e, comment) in enumerate(zip(events, versions, strict=True))
        }
    )
    return events, world, MemoryClaimStore()


def test_claims_of_an_older_version_or_an_erased_one_never_overwrite_the_live_state():
    from dataclasses import replace as with_

    from tests.test_claims import claim, reply

    (old, new), world, store = _claims_world("old comment", "new comment")
    started, gate = threading.Event(), threading.Event()

    class ByVersion:
        external, model = False, "m"

        def complete(self, prompt, purpose):
            if "new comment" in prompt:
                return reply(claim(quote="Add retries.", statement="new"))
            started.set()
            gate.wait(5)
            return reply(claim(quote="Add retries.", statement="old"))

    deps = with_(world.deps(), llm=ByVersion(), claim_store_factory=lambda t: store)
    slow = threading.Thread(target=process_raw_event, args=(old, "t1", deps))
    slow.start()
    assert started.wait(5)
    process_raw_event(new, "t2", deps)
    gate.set()
    slow.join(5)
    assert [c.statement for c in store.by_origin["jira/issue/PAY-1"]] == ["new"]

    started.clear()
    gate.clear()
    slow = threading.Thread(target=process_raw_event, args=(old, "t3", deps))
    world.stores[TENANT_A].rows.clear()  # the old version is live again for this part
    slow.start()
    assert started.wait(5)
    world.reader.objects[old.object_key] = None
    process_raw_event(old, "t4", deps)  # erased while its claims are extracted
    gate.set()
    slow.join(5)
    assert store.by_origin["jira/issue/PAY-1"] == []  # cleared, and not written back


def test_a_failed_duplicate_extraction_keeps_the_claims_the_other_delivery_stored():
    from dataclasses import replace as with_

    from pipeline.domain.claims import document_digest

    from tests.test_claims import claim

    (ev,), world, store = _claims_world("a comment")

    class StoredMeanwhileThenFails:  # the other delivery stores good claims while this call runs
        external, model = False, "m"

        def complete(self, prompt, purpose):
            rows = world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]
            digest = document_digest([c.text for c in rows])
            store.replace_object_claims("jira/issue/PAY-1", [claim()], digest)
            raise TimeoutError("busy")

    deps = with_(
        world.deps(),
        llm=StoredMeanwhileThenFails(),
        claim_store_factory=lambda t: store,
    )
    assert process_raw_event(ev, "t", deps).status == "processed"
    assert len(store.by_origin["jira/issue/PAY-1"]) == 1  # the good claims stay


def test_a_new_version_that_can_never_be_processed_closes_the_object():
    from pipeline.adapters.beautifulsoup import MAX_HTML_CHARS

    v1 = event(object_id="10", source="confluence", object_type="page", scope="ENG")
    v2 = event(
        object_id="10",
        source="confluence",
        object_type="page",
        scope="ENG",
        content_hash="h2",
    )

    def page(body):
        return {"page": {"id": "10", "body": {"storage": {"value": body}}}}

    class Open:
        def resolve(self, item, redactions):
            return Access(("space:ENG:group:all",), ("space:ENG",), True, 1, True)

    world = World(
        {
            v1.object_key: RawObject(page("<p>Design notes.</p>"), "v1"),
            v2.object_key: RawObject(page("x" * (MAX_HTML_CHARS + 1)), "v2"),
        },
        resolver=Open(),
    )
    run(world, v1)
    rows = world.stores[TENANT_A].rows["confluence/page/10"][1]
    texts = dict(world.texts[TENANT_A].objects)
    assert rows and all(c.visible_principals and c.external_model_allowed for c in rows)
    with pytest.raises(ValueError):
        run(world, v2)  # fails the same way on every retry
    version, rows = world.stores[TENANT_A].rows["confluence/page/10"]
    assert version == "v2" and rows  # kept, not deleted ...
    assert all(
        not c.visible_principals and not c.external_model_allowed for c in rows
    )  # ... but nobody can read v1 any more
    assert world.texts[TENANT_A].objects == texts  # texts and vectors stay for the next version
    assert any(r["action"] == "raw_object_closed" for r in world.audit.rows)


def test_an_erasure_whose_claim_store_fails_keeps_the_texts_for_the_retry():
    from dataclasses import replace as with_

    from tests.test_claims import MemoryClaimStore

    class Down(MemoryClaimStore):
        def commit(self):
            raise RuntimeError("claim store down")

    ev = event()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    run(world, ev)
    texts = dict(world.texts[TENANT_A].objects)
    world.reader.objects[ev.object_key] = None
    deps = with_(world.deps(), claim_store_factory=lambda t: Down())
    with pytest.raises(RuntimeError):
        process_raw_event(ev, "t", deps)
    assert world.texts[TENANT_A].objects == texts  # claims go first, so no text was deleted yet
