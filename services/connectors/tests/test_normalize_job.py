from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from normalize_job import NormalizeJob
from usep.ingestion.domain.raw_object import canonicalize, content_hash
from usep.ingestion.raw.crypto import generate_data_key
from usep.ingestion.raw.envelope import open_envelope, parse, seal

TENANT = uuid.uuid4()
ACTIVITY = uuid.uuid4()
NORMALIZATION = uuid.UUID("0196f0a0-0000-7000-8000-00000000000a")
RUN_AT = datetime(2026, 12, 3, 18, 37, 41, tzinfo=UTC)
TOKEN = "glpat-" + "y" * 20


class FakeKeys:
    """Wraps a data key as itself: the test checks the file layout, not the key store."""

    async def wrap(self, tenant_id, data_key):
        return data_key, "kek-1"

    async def unwrap(self, tenant_id, wrapped, kek_id):
        return wrapped


class FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key, data):
        self.objects[key] = data

    async def get(self, key):
        return self.objects[key]


class FakeRegistry:
    def __init__(self) -> None:
        self.started: list = []
        self.finished: list[dict] = []

    async def start_normalize(self, activity_id):
        self.started.append(activity_id)
        return NORMALIZATION

    async def finish_normalize(self, normalize_id, **fields):
        self.finished.append({"id": normalize_id, **fields})


def _put_raw(store: FakeStore, key: str, payload: dict) -> None:
    data_key = generate_data_key()
    store.objects[key] = seal(canonicalize(payload), data_key, data_key, "kek-1", aad=key.encode())


def _read_normalized(store: FakeStore, key: str) -> dict:
    envelope = parse(store.objects[key])
    return json.loads(open_envelope(envelope, envelope.wrapped_key, aad=key.encode()))


def _job(store: FakeStore, registry: FakeRegistry) -> NormalizeJob:
    return NormalizeJob(registry, store, FakeKeys(), TENANT)


@pytest.mark.asyncio
async def test_run_writes_masked_labelled_json_under_normalized_data_and_one_hash_for_the_run() -> None:
    store, registry = FakeStore(), FakeRegistry()
    raw_key = f"raw_data/{uuid.uuid4()}/{ACTIVITY}/2026-12-03T18-37-41Z/issue-ab12-cd34.json"
    _put_raw(store, raw_key, {"summary": f"deploy with {TOKEN}", "assignee": "Ana Rao"})
    await _job(store, registry).run(ACTIVITY, "jira", [(raw_key, {"visibility": "private"})], RUN_AT)

    out_keys = [k for k in store.objects if k.startswith("normalized_data/")]
    assert out_keys == [f"normalized_data/{NORMALIZATION}/2026-12-03T18-37-41Z/issue-ab12-cd34.json"]
    doc = _read_normalized(store, out_keys[0])
    assert doc["label"] == "RESTRICTED"
    assert doc["masked"] == {"GITLAB_PAT": 1}
    assert doc["payload"] == {"summary": "deploy with [REDACTED:GITLAB_PAT]", "assignee": "Ana Rao"}

    (finished,) = registry.finished
    assert (finished["id"], finished["status"], finished["details"]) == (NORMALIZATION, "PASSED", None)
    assert finished["hash_key"] == content_hash(canonicalize(sorted([content_hash(canonicalize(doc))])))


@pytest.mark.asyncio
async def test_one_missing_object_is_reported_and_the_rest_still_normalize() -> None:
    store, registry = FakeStore(), FakeRegistry()
    ok_key = f"raw_data/c/{ACTIVITY}/2026-12-03T18-37-41Z/ok.json"
    _put_raw(store, ok_key, {"title": "ok"})
    await _job(store, registry).run(
        ACTIVITY, "jira", [(f"raw_data/c/{ACTIVITY}/2026-12-03T18-37-41Z/gone.json", {}), (ok_key, {})], RUN_AT,
    )
    (finished,) = registry.finished
    assert finished["status"] == "PASSED"
    assert "gone.json: KeyError" in finished["details"]
    assert [k for k in store.objects if k.startswith("normalized_data/")] == [
        f"normalized_data/{NORMALIZATION}/2026-12-03T18-37-41Z/ok.json"
    ]


@pytest.mark.asyncio
async def test_every_object_failing_marks_the_run_failed() -> None:
    registry = FakeRegistry()
    await _job(FakeStore(), registry).run(ACTIVITY, "jira", [("raw_data/c/a/d/gone.json", {})], RUN_AT)
    assert registry.finished[0]["status"] == "FAILED"


@pytest.mark.asyncio
async def test_empty_run_writes_no_normalization_row() -> None:
    registry = FakeRegistry()
    await _job(FakeStore(), registry).run(ACTIVITY, "jira", [], RUN_AT)
    assert registry.started == [] and registry.finished == []
