"""Telemetry storage: the S3 retention rules and the collector config that writes to S3 (no Loki, no Tempo)."""

from __future__ import annotations

import importlib.util
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _tool():
    spec = importlib.util.spec_from_file_location(
        "apply_s3_lifecycle", ROOT / "observability/tools/apply_s3_lifecycle.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_each_signal_expires_after_the_configured_retention() -> None:
    config = yaml.safe_load((ROOT / "observability/config/telemetry-storage.yaml").read_text())
    rules = _tool().lifecycle_rules(config)["Rules"]

    assert {rule["Filter"]["Prefix"] for rule in rules} == {
        "observability/otel/logs/",
        "observability/otel/traces/",
        "observability/otel/metrics/",
    }
    assert all(rule["Expiration"] == {"Days": 90} and rule["Status"] == "Enabled" for rule in rules)


def test_the_collector_writes_to_s3_and_not_to_loki_or_tempo() -> None:
    collector = yaml.safe_load((ROOT / "observability/otel-collector.yaml").read_text())
    text = (ROOT / "observability/otel-collector.yaml").read_text()

    assert not any(name.startswith(("otlp/tempo", "otlphttp/loki")) for name in collector["exporters"])
    for signal in ("logs", "traces", "metrics"):
        assert collector["exporters"][f"awss3/{signal}"]["s3uploader"]["s3_prefix"] == (
            f"observability/otel/{signal}"
        )
    assert "tempo" not in text.lower() and "loki" not in text.lower()


def test_applying_retention_keeps_the_buckets_other_rules() -> None:
    tool = _tool()
    existing = {"Rules": [
        {"ID": "abort-multipart", "Filter": {"Prefix": ""}, "Status": "Enabled", "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}},
        {"ID": "expire-logs", "Filter": {"Prefix": "old/"}, "Status": "Enabled", "Expiration": {"Days": 30}},
    ]}
    new = {"Rules": [{"ID": "expire-traces", "Filter": {"Prefix": "observability/otel/traces/"}, "Status": "Enabled", "Expiration": {"Days": 90}}]}

    merged = tool.merged_rules(existing, new)["Rules"]

    assert [r["ID"] for r in merged] == ["abort-multipart", "expire-traces"]
