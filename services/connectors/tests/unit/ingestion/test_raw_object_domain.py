from __future__ import annotations

from uuid import uuid4

from usep.ingestion.domain.raw_object import canonicalize, content_hash, index_key, raw_data_key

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


def test_index_key_is_stable_and_changes_with_the_content_hash() -> None:
    key = index_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "deadbeef")
    assert key == index_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "deadbeef")
    assert key == f"raw_data/{TENANT}/_index/jira/PROJ/issue/PROJ-1/deadbeef.json"
    assert index_key(TENANT, "jira", "PROJ", "issue", "PROJ-1", "hash2") != key


def test_index_key_keeps_a_scope_or_id_with_slashes_in_one_segment() -> None:
    assert index_key(TENANT, "gitlab", "acme/checkout", "mr", "7", "h").count("/") == 7  # no extra folders
    assert "acme%2Fcheckout" in index_key(TENANT, "gitlab", "acme/checkout", "mr", "7", "h")


def test_raw_data_key_is_one_folder_per_connector_activity_and_run() -> None:
    key = raw_data_key(TENANT, "c1", "a1", "18f3a2b4c10", "PROJ-1")
    assert key == f"raw_data/{TENANT}/c1/a1/18f3a2b4c10/PROJ-1.json"
    assert raw_data_key(TENANT, "c1", "a1", "18f3a2b4c10", "a/b") == f"raw_data/{TENANT}/c1/a1/18f3a2b4c10/a%2Fb.json"
