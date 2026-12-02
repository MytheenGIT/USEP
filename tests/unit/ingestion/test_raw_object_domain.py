from __future__ import annotations

import hashlib
from uuid import uuid4

from usep.ingestion.domain.raw_object import canonicalize, content_hash, object_key, raw_data_key

TENANT = uuid4()


def test_canonicalize_is_deterministic_regardless_of_key_order() -> None:
    a = canonicalize({"b": 1, "a": 2})
    b = canonicalize({"a": 2, "b": 1})
    assert a == b
    assert a == b'{"a":2,"b":1}'


def test_content_hash_changes_when_payload_changes() -> None:
    h1 = content_hash(canonicalize({"a": 1}))
    h2 = content_hash(canonicalize({"a": 2}))
    assert h1 != h2
    assert len(h1) == 64  # sha256 hex


def test_object_key_has_no_run_id_and_is_stable_across_runs() -> None:
    """D11: the same (tenant, source, scope, type, id, hash) always resolves to the
    same key, regardless of which run produced it — fixes the PoC's connector_activity_id-in-key bug."""
    key1 = object_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "deadbeef")
    key2 = object_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "deadbeef")
    assert key1 == key2
    assert "connector_activity_id" not in key1
    assert key1 == f"raw/{TENANT}/jira/PROJ/issue/PROJ-1/deadbeef.json"


def test_raw_data_key_is_one_folder_per_connector_and_activity() -> None:
    key = raw_data_key(7, 42, "issue", "PROJ-1", "deadbeef")
    assert key == f"raw_data/7/42/issue-{hashlib.sha256(b'PROJ-1').hexdigest()[:16]}-deadbeef.json"
    assert key.count("/") == 3  # an object id holding "/" must not add folders
    assert raw_data_key(7, 42, "issue", "a/b", "deadbeef").count("/") == 3
    # two objects with the same content, read in one activity, must not overwrite each other
    assert raw_data_key(7, 42, "issue", "PROJ-2", "deadbeef") != key


def test_object_key_changes_when_content_hash_changes() -> None:
    key1 = object_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "hash1")
    key2 = object_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "hash2")
    assert key1 != key2
