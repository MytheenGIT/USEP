"""The graph Lambda: SQS messages naming entity events -> graph/<tenant>/ in S3, in process, under moto."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("USEP_LOCAL_S3_ENDPOINT", "")
    monkeypatch.setenv("USEP_LOCAL_SQS_ENDPOINT", "")
    for k, v in (
        ("AWS_ACCESS_KEY_ID", "test"),
        ("AWS_SECRET_ACCESS_KEY", "test"),
        ("AWS_DEFAULT_REGION", "ap-south-1"),
    ):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "services" / "connectors")]
    spec = importlib.util.spec_from_file_location("ontology_local", ROOT / "scripts" / "ontology_local.py")
    ol = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ol)
    from usep.adapters.aws_lambda import pipeline_handler as ph

    ph._state.clear()
    ph._injected.clear()
    from moto import mock_aws

    with mock_aws():
        ol.setup()
        ol.land()
        ol.announce()
        ol.work()
        ol._env_for_pipeline()
        yield ol


def _sqs_records(keys: list[str], bucket: str) -> dict:
    return {
        "Records": [
            {
                "messageId": f"m{i}",
                "body": json.dumps({"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": k}}}]}),
            }
            for i, k in enumerate(keys)
        ]
    }


def _entity_keys(ol) -> list[str]:
    s3 = ol.s3_client()
    return [
        o["Key"]
        for p in s3.get_paginator("list_objects_v2").paginate(Bucket=ol.BUCKET, Prefix="bus/entity.")
        for o in p.get("Contents", [])
    ]


def test_the_graph_lambda_writes_the_graph_and_its_input_to_a_new_run_folder(env) -> None:
    from usep.adapters.aws_lambda import graph_handler as gh

    ol = env
    s3 = ol.s3_client()
    keys = _entity_keys(ol)
    out = gh.handler(_sqs_records(keys[:3], ol.BUCKET), _s3=s3)

    assert out["batchItemFailures"] == []
    assert out["nodes"] == 12 and out["edges"] == 6 and out["unresolved"] == 1
    base = f"graph/{ol.TENANT}"
    graph = json.loads(s3.get_object(Bucket=ol.BUCKET, Key=f"{base}/latest/graph.json")["Body"].read())
    assert len(graph["nodes"]) == 12 and len(graph["links"]) == 6
    run = out["run"]
    lines = (
        s3.get_object(Bucket=ol.BUCKET, Key=f"{base}/runs/{run}/input.jsonl")["Body"]
        .read()
        .decode()
        .splitlines()
    )
    assert len(lines) == 19  # every entity event in the bucket, not only the 3 triggers
    manifest = json.loads(
        s3.get_object(Bucket=ol.BUCKET, Key=f"{base}/runs/{run}/manifest.json")["Body"].read()
    )
    assert manifest["entity_events"] == 19 and len(manifest["trigger_keys"]) == 3


def test_a_second_run_gives_the_same_graph_in_a_new_folder(env) -> None:
    from usep.adapters.aws_lambda import graph_handler as gh

    ol = env
    s3 = ol.s3_client()
    keys = _entity_keys(ol)
    first = gh.handler(_sqs_records(keys, ol.BUCKET), _s3=s3)
    second = gh.handler(_sqs_records(keys, ol.BUCKET), _s3=s3)

    assert first["run"] != second["run"]
    base = f"graph/{ol.TENANT}/runs"
    runs = {
        p["Prefix"].split("/")[3]
        for p in s3.get_paginator("list_objects_v2")
        .paginate(Bucket=ol.BUCKET, Prefix=f"{base}/", Delimiter="/")
        .build_full_result()
        .get("CommonPrefixes", [])
    }
    assert {first["run"], second["run"]} <= runs
    g1 = s3.get_object(Bucket=ol.BUCKET, Key=f"{base}/{first['run']}/graph.json")["Body"].read()
    g2 = s3.get_object(Bucket=ol.BUCKET, Key=f"{base}/{second['run']}/graph.json")["Body"].read()
    assert g1 == g2


def test_a_malformed_message_is_reported_not_raised(env) -> None:
    from usep.adapters.aws_lambda import graph_handler as gh

    ol = env
    event = {"Records": [{"messageId": "bad", "body": "not json"}]}
    out = gh.handler(event, _s3=ol.s3_client())

    assert out["batchItemFailures"] == [{"itemIdentifier": "bad"}]
