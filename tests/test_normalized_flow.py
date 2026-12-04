"""Stages A-D over the local flow, in-process under moto: normalize objects go through SQS, the pipeline, and into a
snapshot of the ontology in S3. Uses scripts/ontology_local.py (normalize, announce, work, graph)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ol(monkeypatch, tmp_path):
    monkeypatch.setenv("USEP_LOCAL_S3_ENDPOINT", "")
    monkeypatch.setenv("USEP_LOCAL_SQS_ENDPOINT", "")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "services" / "connectors")]
    spec = importlib.util.spec_from_file_location("ontology_local", ROOT / "scripts" / "ontology_local.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from usep.adapters.aws_lambda import pipeline_handler as ph

    ph._state.clear()
    ph._injected.clear()
    from moto import mock_aws

    with mock_aws():
        module.setup()
        yield module
    os.environ.pop("AWS_ENDPOINT_URL", None)


def _keys(module, prefix: str) -> list[str]:
    s3 = module.s3_client()
    return sorted(o["Key"] for p in s3.get_paginator("list_objects_v2").paginate(Bucket=module.BUCKET, Prefix=prefix)
                  for o in p.get("Contents", []))


def _body(module, key: str) -> bytes:
    return module.s3_client().get_object(Bucket=module.BUCKET, Key=key)["Body"].read()


def _strip_times(obj):
    """Drop `recorded_at` everywhere: it is the run time, the only field that differs between two runs over one input."""
    if isinstance(obj, dict):
        return {k: _strip_times(v) for k, v in obj.items() if k != "recorded_at"}
    if isinstance(obj, list):
        return [_strip_times(v) for v in obj]
    return obj


def test_normalize_objects_give_the_same_entities_and_edges_as_the_raw_path(ol) -> None:
    ol.normalize()
    ol.announce()
    out = ol.work()
    # The same dummy data as the raw path (test_local_sqs_flow.py): these are its numbers.
    assert out["entities"] == 12
    assert out["edges"] == 1
    assert out["links"] == 6
    assert out["quarantined"] == 4


def test_a_normalize_object_that_is_not_a_source_document_is_quarantined_not_retried(ol) -> None:
    s3 = ol.s3_client()
    s3.put_object(Bucket=ol.BUCKET, Key=f"normalize_id/{ol.TENANT}/{ol.NORMALIZE_ID}/bad.json",
                  Body=b'{"nope": 1}', ContentType="application/json")
    ol.announce()
    out = ol.work()
    assert out["quarantined"] == 1
    assert out["failed"] == 0


def test_a_snapshot_is_written_per_batch_and_its_manifest_matches_the_files(ol, tmp_path) -> None:
    ol.normalize()
    ol.announce()
    ol.work()
    ol.graph(str(tmp_path))
    prefix = f"ontology/{ol.TENANT}/"
    keys = _keys(ol, prefix)
    folders = {k.rsplit("/", 1)[0] for k in keys}
    assert len(folders) == 1, keys
    folder = folders.pop()
    assert {k.rsplit("/", 1)[1] for k in keys} == {"entities.jsonl", "edges.jsonl", "manifest.json"}

    manifest = json.loads(_body(ol, f"{folder}/manifest.json"))
    assert manifest["batches"] == [ol.NORMALIZE_ID]
    assert manifest["counts"]["entities"] == len(_body(ol, f"{folder}/entities.jsonl").splitlines()) > 0
    for name, meta in manifest["files"].items():
        body = _body(ol, f"{folder}/{name}")
        assert hashlib.sha256(body).hexdigest() == meta["sha256"]
        assert len(body) == meta["bytes"]


def test_a_second_graph_run_gives_the_same_entities_and_edges_in_a_new_folder(ol, tmp_path) -> None:
    ol.normalize()
    ol.announce()
    ol.work()
    ol.graph(str(tmp_path))
    ol.graph(str(tmp_path))
    folders = sorted({k.rsplit("/", 1)[0] for k in _keys(ol, f"ontology/{ol.TENANT}/")})
    assert len(folders) == 2
    for name in ("entities.jsonl", "edges.jsonl"):
        first = [_strip_times(json.loads(line)) for line in _body(ol, f"{folders[0]}/{name}").splitlines()]
        second = [_strip_times(json.loads(line)) for line in _body(ol, f"{folders[1]}/{name}").splitlines()]
        assert first == second
