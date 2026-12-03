# Telemetry: traces, logs and metrics to S3

Traces, logs and metrics are sent with OpenTelemetry to an OTLP collector. The collector writes them to S3 as gzip-compressed OTLP JSON, in hourly folders.

## Layout

```
s3://<bucket>/observability/otel/traces/year=YYYY/month=MM/day=DD/hour=HH/traces_*.json.gz
s3://<bucket>/observability/otel/logs/year=YYYY/month=MM/day=DD/hour=HH/logs_*.json.gz
s3://<bucket>/observability/otel/metrics/year=YYYY/month=MM/day=DD/hour=HH/metrics_*.json.gz
```

The bucket, region, prefixes and 90-day retention are in `observability/config/telemetry-storage.yaml`. `observability/tools/apply_s3_lifecycle.py` applies the retention as S3 lifecycle rules. Telemetry has no database tables.

## Code

- `src/usep/observability/telemetry.py`: `setup(service, version, component, environment)` installs the tracer, meter and logger providers and returns a shutdown function. Exports go to `OTEL_EXPORTER_OTLP_ENDPOINT`. A second call in the same process installs nothing.
- `log.py`: the JSON log formatter and the redacting OTLP log handler. Only allow-listed fields leave the process, and sensitive values are withheld.
- `metrics.py`: the metric catalogue. Each metric has a fixed label set and rejects identifier labels.
- `context.py`, `propagation.py`, `serverless.py`: request context, trace propagation and flushing on return.
- `src/usep/sensitive/`: the sensitive-data detector that the redaction uses.
- `observability/otel-collector.yaml`: the collector pipelines. Traces use tail sampling. The S3 exporters write each signal to its prefix.
- `services/connectors/logging_setup.py`: every log line goes to stdout as JSON and to the standard logger, so the telemetry handler sees the service's own lines.
- `services/connectors/common/observer.py`: the source-call observer. `MetricsObserver` counts and times each source call, then passes it to the structured log. A metric that cannot be written is logged and dropped.

## What ingestion sends

**Ids.** Every line and span of a sync carries `tenant_id` and `connector_activity_id`. The second one is the `connector_activity.id` row in the database, the same number the Activity page and `audit_log.trace_id` use. The UUID of a run is called `run_id` in logs and audit details; the API still returns it as `connector_activity_id`, as before. Use the database id to join telemetry to the database.

**Logs.** `sync.completed`, `sync.saved_json`, `raw_object.published`, the source-call lines and the normalize lines. Only allow-listed fields are exported (`connector_activity_id`, `tenant_id`, `source`, `status`, `endpoint`, `latency_ms`, `retry_count`, `error_type`, `reason`, and so on).

**Metrics** (from the catalogue):
- `usep_source_attempts_total`, `usep_source_latency_seconds`, `usep_source_rate_wait_seconds`, `usep_source_retries_total`, `usep_source_deferred_total`, `usep_source_dead_letters_total`: from every source call.
- `usep_quarantine_total`: each document quarantined, by source family and reason code.

Not emitted yet: `usep_ingest_freshness_seconds`, `usep_http_requests_total`, `usep_evidence_store_up`, `usep_queue_oldest_message_age_seconds`, `usep_dlq_messages`, `usep_tenant_budget_usd`. The alerts that read them stay unfired until their emitters exist.

**Spans.** One `sync` span per run and one `sync_scope` span per scope, carrying the same ids. The collector's tail sampling keeps only errors, traces tagged `usep.tier=commit`, and 10% of the rest, so most sync spans are not exported.

**Audit trail.** The audit record is `audit_log` in the database, not telemetry. Telemetry is for operations; `audit_log.trace_id` holds the same `connector_activity_id` as the telemetry.

## Run it locally

1. Start the collector and the local bucket stand-in:

```bash
docker compose -f platform-iac/profiles/observability-local/docker-compose.yml up -d usep-local-s3 otel-collector
```

The S3 stand-in is `observability/tools/local_s3.py`, an in-memory S3 with the bucket created. It installs its packages with pip when it starts, so it needs access to PyPI. The collector writes to it with `observability/config/otel-collector.local.yaml`. Prometheus (`http://127.0.0.1:9090`) uses port 9090, which the connectors' local S3 mock also uses, so start one or the other.

2. Start a service with telemetry on. Telemetry is on only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14317 DEPLOY_ENV=poc ../../.venv/bin/uvicorn main:app --port 8000   # from services/connectors
```

3. Send test telemetry, wait about a minute for the batches to flush, then check what reached S3:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14317 DEPLOY_ENV=poc python observability/tools/send_test_telemetry.py
docker exec -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test usep-local-s3 python /app/tools/check_s3_telemetry.py --endpoint http://127.0.0.1:4566
```

Against AWS, omit `--endpoint` and use AWS credentials from the environment. The collector's production config is `observability/otel-collector.yaml`; it is not yet tested against a real bucket.

## Tests

```bash
python -m pytest tests/unit/observability -q            # shared telemetry code, from the repository root
cd services/connectors && pytest tests/test_observability_wiring.py   # ingestion's side
```
