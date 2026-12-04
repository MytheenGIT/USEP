from __future__ import annotations

import base64
import json
import re
import uuid

import pytest
from normalize_job import NormalizeJob

from usep.ingestion.domain.raw_object import canonicalize, content_hash
from usep.ingestion.raw.crypto import decrypt, encrypt, generate_data_key, pack, unpack

TENANT = uuid.uuid4()
TOKEN = "glpat-" + "y" * 20


class FakeKeys:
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
        if key not in self.objects:
            raise FileNotFoundError(key)
        return self.objects[key]

    def add_raw(self, object_key: str, payload: dict) -> None:
        """A raw object as the writer stores it: a JSON header with the wrapped key, then the ciphertext."""
        dek = generate_data_key()
        aad = object_key.encode() + str(TENANT).encode()
        header = json.dumps({"kek_id": "kek-1", "wrapped_dek": base64.b64encode(dek).decode()}).encode()
        self.objects[object_key] = header + b"\n" + pack(encrypt(canonicalize(payload), dek, aad=aad))


class FakeRegistry:
    def __init__(self) -> None:
        self.started: list[int] = []
        self.finished: list[dict] = []

    async def start_normalize(self, activity_row_id):
        self.started.append(activity_row_id)
        return 7

    async def finish_normalize(self, normalize_id, **fields):
        self.finished.append({"id": normalize_id, **fields})


def _unseal(blob: bytes, key: str) -> dict:
    header, body = blob.split(b"\n", 1)
    wrapped = base64.b64decode(json.loads(header)["wrapped_dek"])
    return json.loads(decrypt(unpack(body), wrapped, aad=key.encode() + str(TENANT).encode()))


def _job(store: FakeStore, registry: FakeRegistry) -> NormalizeJob:
    return NormalizeJob(registry, store, FakeKeys(), TENANT)


@pytest.mark.asyncio
async def test_run_writes_masked_labelled_files_and_one_hash_for_the_run() -> None:
    store, registry = FakeStore(), FakeRegistry()
    store.add_raw("raw_data/t/c/a/000000000001/ENG-1.json", {"summary": f"deploy with {TOKEN}", "assignee": "Ana Rao"})
    await _job(store, registry).run(3, "jira", [("raw_data/t/c/a/000000000001/ENG-1.json", {"visibility": "private"})])

    (out_key,) = [k for k in store.objects if k.startswith("normalized_data/7/")]
    assert re.fullmatch(r"normalized_data/7/[0-9a-f]{12}/ENG-1\.json", out_key)  # run folder = hex epoch ms
    doc = json.loads(store.objects[out_key])  # plain JSON, readable without the key
    assert doc["label"] == "RESTRICTED"
    assert doc["masked"] == {"GITLAB_PAT": 1}
    assert doc["payload"] == {"summary": "deploy with [REDACTED:GITLAB_PAT]", "assignee": "Ana Rao"}

    (finished,) = registry.finished
    assert (finished["id"], finished["status"], finished["details"]) == (7, "SUCCESS", None)
    assert finished["size"] == len(canonicalize(doc))
    assert finished["hash_key"] == content_hash(canonicalize(sorted([content_hash(canonicalize(doc))])))


@pytest.mark.asyncio
async def test_one_missing_object_is_reported_and_the_rest_still_normalize() -> None:
    store, registry = FakeStore(), FakeRegistry()
    store.add_raw("raw_data/t/c/a/000000000001/1.json", {"title": "ok"})
    await _job(store, registry).run(3, "jira", [("raw_data/t/c/a/000000000001/gone.json", {}), ("raw_data/t/c/a/000000000001/1.json", {})])

    (finished,) = registry.finished
    assert finished["status"] == "SUCCESS"
    assert "raw_data/t/c/a/000000000001/gone.json: LookupError" in finished["details"]
    (written,) = [k for k in store.objects if k.startswith("normalized_data/")]  # only the good object was written
    assert json.loads(store.objects[written])["payload"] == {"title": "ok"}


@pytest.mark.asyncio
async def test_every_object_failing_marks_the_run_failed() -> None:
    registry = FakeRegistry()
    await _job(FakeStore(), registry).run(3, "jira", [("raw_data/t/c/a/000000000001/gone.json", {})])
    assert registry.finished[0]["status"] == "FAILED"


@pytest.mark.asyncio
async def test_empty_run_writes_no_normalize_row() -> None:
    registry = FakeRegistry()
    await _job(FakeStore(), registry).run(3, "jira", [])
    assert registry.started == [] and registry.finished == []


@pytest.mark.asyncio
async def test_the_same_content_under_two_scopes_keeps_two_normalized_files() -> None:
    store, registry = FakeStore(), FakeRegistry()
    store.add_raw("raw_data/t/c/a/000000000001/7.json", {"title": "same"})
    store.add_raw("raw_data/t/c/a/000000000001/7-2.json", {"title": "same"})
    await _job(store, registry).run(3, "gitlab", [("raw_data/t/c/a/000000000001/7.json", {}), ("raw_data/t/c/a/000000000001/7-2.json", {})])

    normalized = [k for k in store.objects if k.startswith("normalized_data/")]
    assert len(normalized) == 2
