"""The ontology flow over S3 and SQS, in-process under moto (no Docker, no local servers).

Covers scripts/ontology_local.py: setup, land, announce and work, against the existing pipeline handler in SQS mode.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ol(monkeypatch):
    """Load the script with the AWS default endpoints, so moto intercepts every call."""
    monkeypatch.setenv("USEP_LOCAL_S3_ENDPOINT", "")
    monkeypatch.setenv("USEP_LOCAL_SQS_ENDPOINT", "")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    for name in ("AWS_ENDPOINT_URL",):
        monkeypatch.delenv(name, raising=False)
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
        module.land()
        yield module
    os.environ.pop("AWS_ENDPOINT_URL", None)


def _counts(module) -> dict[str, int]:
    s3 = module.s3_client()
    out: dict[str, int] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=module.BUCKET, Prefix="bus/"):
        for obj in page.get("Contents", []):
            topic = obj["Key"].split("/")[1]
            out[topic] = out.get(topic, 0) + 1
    return out


def test_setup_creates_the_bucket_and_a_queue_with_a_dead_letter_queue(ol) -> None:
    sqs = ol.sqs_client()
    url = sqs.get_queue_url(QueueName=ol.QUEUE)["QueueUrl"]
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["RedrivePolicy"])["Attributes"]
    assert int(json.loads(attrs["RedrivePolicy"])["maxReceiveCount"]) == 5


def test_one_pass_over_the_dummy_data_matches_the_demo(ol) -> None:
    ol.announce()
    result = ol.work()

    assert result["handled"] == 18
    assert result["entities"] == 12
    assert result["links"] == 6
    assert result["quarantined"] == 4
    assert result["evidence_only"] == 2
    assert result["failed"] == 0
    counts = _counts(ol)
    assert sum(v for k, v in counts.items() if k.startswith("entity.")) == 19
    assert sum(v for k, v in counts.items() if k.startswith("evidence.")) == 14
    assert sum(v for k, v in counts.items() if k == "quarantine") == 4


def test_the_queue_drains_and_the_dead_letter_queue_stays_empty(ol) -> None:
    ol.announce()
    ol.work()
    sqs = ol.sqs_client()
    for name in (ol.QUEUE, ol.DLQ):
        url = sqs.get_queue_url(QueueName=name)["QueueUrl"]
        a = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages",
                                                                    "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
        assert a["ApproximateNumberOfMessages"] == "0" and a["ApproximateNumberOfMessagesNotVisible"] == "0"


def test_re_announcing_unchanged_data_adds_no_new_outputs(ol) -> None:
    ol.announce()
    ol.work()
    before = _counts(ol)
    ol.announce()
    ol.work()
    assert _counts(ol) == before


def test_the_graph_is_built_from_the_entity_events_in_s3(ol, tmp_path) -> None:
    ol.announce()
    ol.work()
    counts = ol.graph(str(tmp_path))
    assert counts["entity_events"] == 19
    assert counts["nodes"] == 12
    assert counts["edges"] == 6
    doc = json.loads((tmp_path / "graphify-out" / "graph.json").read_text())
    assert len(doc["nodes"]) == 12 and len(doc["links"]) == 6
