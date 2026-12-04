from __future__ import annotations


from usep.ingestion.domain.reconciliation import diff


def test_diff_computes_missing_extra_and_stale() -> None:
    source_ids = frozenset({"a", "b", "c"})
    source_versions = {"a": "v1", "b": "v2", "c": "v1"}
    stored_ids = frozenset({"b", "c", "d"})
    stored_versions = {"b": "v1", "c": "v1", "d": "v1"}  # b is stale (v1 != v2)

    result = diff(source_ids, source_versions, stored_ids, stored_versions)
    assert result.missing == frozenset({"a"})
    assert result.extra == frozenset({"d"})
    assert result.stale == frozenset({"b"})


