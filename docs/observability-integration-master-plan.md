# Observability integration: master plan

Status as of 2 Dec 2026. Nothing is committed.

This is the single plan for observability in USEP. It covers the three telemetry signals (traces, logs and metrics), the S3 layout and fields, the metric rollup, the connector and ingestion data that remains, the open decisions, and how to verify each part. The audit trail has been removed from observability. The ingestion audit trail (`audit_event`, file and S3 audit backends) is outside this plan. The field-by-field mapping of the ingestion model is in [ingestion-observability-mapping.xlsx](ingestion-observability-mapping.xlsx).

---

## 1. Goal

- **Traces, logs and metrics** go through OpenTelemetry to **S3**. Vendor tools (Datadog, Dynatrace) can read from S3 later.
- **Metrics** also go to **Prometheus**, for the Grafana panels and alerts.
- **Daily metric rollup** keeps 13 months of metric totals in **Postgres**, in `usep_observability`.
- The **independently hosted module** is `services/connectors`.

---

## 2. Where data is stored

| Data | Store | Location |
|---|---|---|
| Traces | S3 | `s3://usep-observability-telemetry/observability/otel/traces/` |
| Logs | S3 | `s3://usep-observability-telemetry/observability/otel/logs/` |
| Metrics (for S3) | S3 | `s3://usep-observability-telemetry/observability/otel/metrics/` |
| Metrics (for Grafana panels and alerts) | Prometheus | `prometheus:9090`, remote-written by the collector |
| Daily metric rollup (13 months) | Postgres | `usep_observability.metric_daily` |
| Ingestion runs, objects, cursors, quarantine | Postgres | The ingestion database |
| Connector and admin configuration | JSON files today | Postgres after Phase 3 |
| Connector tokens | Secret store | Referenced from the connector record (decision D4) |
| Object content (raw) | Raw store | S3 or encrypted files |

Retention: S3 telemetry keeps 90 days, set in `observability/config/telemetry-storage.yaml`. The metric rollup keeps 396 days. Traces, logs and the other classes have their own periods in `src/usep/observability/retention.py`, read from `USEP_RETENTION_*` variables.

---

## 3. Architecture

```
services/connectors (FastAPI, own container)
   |  OTLP gRPC :4317  (only when OTEL_EXPORTER_OTLP_ENDPOINT is set)
   v
OpenTelemetry collector (observability/otel-collector.yaml)
   |-- traces  -> tail sampling -> awss3/traces  -> S3 observability/otel/traces/
   |-- logs    -> awss3/logs                     -> S3 observability/otel/logs/
   |-- metrics -> awss3/metrics                  -> S3 observability/otel/metrics/
   |          -> prometheusremotewrite           -> Prometheus (Grafana panels, alerts)

Prometheus -> rollup job -> Postgres usep_observability.metric_daily (nightly, 00:30 UTC)
services/connectors -> Postgres (ingestion database)
```

---

## 4. Status

| # | Step | State |
|---|---|---|
| 1 | Telemetry setup in `services/connectors/main.py`, only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set | Done |
| 2 | Compose passes the endpoint and `DEPLOY_ENV` to the connectors container (off by default) | Done |
| 3 | Connectors unit tests (234, including 2 telemetry tests) | Pass |
| 4 | Collector to S3: three `awss3` exporters, OTLP JSON, gzip, hourly partitions | Config done. Fixed: `marshaler` was inside `s3uploader`; now at exporter level |
| 5 | Local S3 for development | Done. `local_s3.py` runs in container `usep-local-s3`, bucket and 90-day lifecycle applied |
| 6 | Collector to local S3 (end-to-end): traces, logs and metrics stored and checked | Done. S3 and the collector run on a private Docker network with no host exposure; see section 8 |
| 7 | Postgres `usep_observability` with `metric_daily` | Done. Audit table removed |
| 8 | Real AWS: create the bucket, set the keys, apply the lifecycle | Not started. Needs your AWS access |
| 9 | Audit removal from observability | Done (code, tests, jobs, alerts, runbook, local database table). Ingestion audit kept |
| 10 | Ingestion model changes (section 6) | Waiting on decisions |
| 11 | Vendor (Datadog or Dynatrace) | Later, when licensed. Add an exporter; keep S3 |

---

## 5. S3 layout and fields

Each telemetry file is OTLP JSON (`otlp_json`), gzip-compressed, in a folder `year=YYYY/month=MM/day=DD/hour=HH/`.

### `observability/otel/logs/`
`resourceLogs[]` > `scopeLogs[]` > `logRecords[]`

- `timeUnixNano`, `observedTimeUnixNano`, `severityNumber`, `severityText`
- `body`: the message. Sensitive matches are replaced by `message withheld`.
- `attributes`: allow-listed fields only: `tenant_id`, `run_id`, `trace_id`, `source`, `scope_id`, `object_id`, `outcome`, `status`, `reason_code`, `counts`, `attempts`, `action`, `exception_type`, `frames`
- `traceId`, `spanId`
- `resource`: `service.name`, `service.version`, `deployment.environment`, `usep.component`

### `observability/otel/traces/`
`resourceSpans[]` > `scopeSpans[]` > `spans[]`

- `traceId`, `spanId`, `parentSpanId`, `name`, `startTimeUnixNano`, `endTimeUnixNano`
- `attributes`: `usep.tenant_id`, `usep.source`, `usep.outcome`, and the other span attributes. `authorization`, `prompt`, `completion`, and `source_content` are removed.
- `status`: `code`, `message`
- `resource`: same as logs

Tail sampling keeps every error trace and 10% of the rest. The commit-tier rule that keeps all `usep.tier = commit` traces is inert until the code sets that attribute (see the field review).

### `observability/otel/metrics/`
`resourceMetrics[]` > `scopeMetrics[]` > `metrics[]`

- `name`, `description`, `unit`
- `sum`, `gauge`, or `histogram` data points: `timeUnixNano`, `asDouble` or bucket counts, `attributes`
- `resource`: same as logs

---

## 6. Fields to keep

"Keep" means the field stays as designed. "Pending" means it depends on a decision in section 7.

### 6.1 Observability database (`usep_observability`)

**`metric_daily`** (migration `0002_metric_daily.sql`)

| Field | Type | Null | Keep | Meaning |
|---|---|---|---|---|
| `day` | date | no | Keep (in primary key) | Day of the rollup, UTC |
| `metric` | text | no | Keep (in primary key) | Metric name, for example `usep_http_requests_total` |
| `labels` | jsonb | no | Keep (in primary key) | Label set as sorted JSON |
| `value` | double precision | no | Keep | The day's increase for that metric and label set |

Primary key: `(day, metric, labels)`. Index: `(metric, day)`. The rollup upserts on the key and never deletes.

### 6.2 S3

Keep every field in section 5. The log attribute allow-list and the removed span attributes are the privacy rules. Do not widen them without a decision.

### 6.3 Ingestion database (existing tables to keep)

| Table | Keep | Note |
|---|---|---|
| `ingestion_sync_runs` | Keep, add columns (section 6.5) | One row per run |
| `raw_object` | Keep as is | Per object: `content_hash` (the S3 hash), `byte_size`, `object_key`, `run_id` |
| `sync_cursor` | Keep as is | Resume position per tenant, source, scope, lane |
| `quarantine_record` | Keep as is | Counts and reason code only, never the value |
| `run_snapshot` | Keep as is | Configuration in effect for one run |
| `audit_event` | Keep (ingestion audit) | Not part of observability. Its screening rules now live in `usep.ingestion.audit_screen` |

### 6.4 Connector fields from the ingestion model

| Your field | Keep | Where it lands |
|---|---|---|
| `id` | Keep | Connector table, primary key |
| `connector_status_name` | Keep | Status values pending D3 |
| `connector_type_id` | Keep | Foreign key to Connector_Type |
| `connector_password` | **Changed** (D4) | Vault reference only. The token is not stored in the table |
| `connector_url` | Keep | Own column |
| `connector_projectId` | Keep | Scope id |
| `connector_query` | Keep | Stored as a list, not split text |
| `connector_userEmail` | Keep, with care | Personal data. Keep it out of logs |
| `connector_repo_list` | Keep | Array column |
| `connector_tenantId` | Keep | Same as `tenant_id` |

### 6.5 Ingestion changes

**New columns on `ingestion_sync_runs`:** `connector_id` (foreign key), `fetch_from`, `fetch_to`, `documents_bytes`, `message`, `executed_by`.

**New tables** (after the decisions): `connector`, `connector_type` (ado, jira, gitlab, confluence, figma, github, servicenow), `status` (PASSED, FAILED, IN_PROGRESS), `schedule`, `schedule_type`, and `tenant`, `user`, `role`, `avatar`, `configuration`, `config_type` with the admin console.

Connector activity maps to two existing tables: `ingestion_sync_runs` for the run and `raw_object` for each object. The two pairs of times in your list become execution (`started_at`, `finished_at`) and fetch window (`fetch_from`, `fetch_to`).

### 6.6 Fields to remove

| Field | Why |
|---|---|
| `connector_password` as a stored token | Tokens are not stored in tables (D4) |

---

## 7. Decisions

| Id | Question | Recommendation |
|---|---|---|
| D3 | Status vocabulary | PASSED / FAILED / IN_PROGRESS for connector status and run status |
| D4 | Connector token | Never in a table. Store a Vault reference |
| D5 | Connector types | Add ADO. UI name separate from code value (`servicenow`) |
| D6 | Connector activity | Per run in `ingestion_sync_runs`, per object in `raw_object`, with the two time pairs |

Also open: `Schedule_Type` lists FULL DATA INGESTION. The code has delta (the cursor). I did not find a full mode in the schema; check the sync code before adding it.

---

## 8. Local end-to-end setup (done)

The collector and local S3 run in containers on the private network `usep-telemetry`, created with `--internal` (no route to the internet). S3 is not published to the host. The collector publishes its OTLP ports on `127.0.0.1` only.

Commands, in order (run from the repo root):

```bash
# 1. Wheels for the container architecture, downloaded with the Mac's trusted pip
ARCH=$(docker info --format '{{.Architecture}}')   # aarch64 here
~/.usep-local-s3/bin/pip download -d /tmp/s3wheels --only-binary=:all: --python-version 3.12 \
  --platform manylinux2014_aarch64 --platform manylinux_2_17_aarch64 --platform manylinux_2_28_aarch64 \
  --platform any "moto[server]>=5.0" boto3 pyyaml

# 2. Image with those wheels (no network needed at build time)
docker build -t usep-local-s3:dev <folder containing Dockerfile and wheels/>

# 3. Private network, S3, and the collector on it
docker network create --internal usep-telemetry
docker run -d --name usep-local-s3 --network usep-telemetry \
  -v "$PWD/observability:/app/observability:ro" usep-local-s3:dev \
  python /app/observability/tools/local_s3.py --host 0.0.0.0
docker network connect usep-telemetry usep-otel-local   # collector with observability/config/otel-collector.local.yaml
docker restart usep-otel-local

# 4. Send test telemetry from the Mac (connectors' setup), then list the bucket
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14317 DEPLOY_ENV=poc .venv/bin/python <test script>

# 5. Apply the 90-day lifecycle rules to the local bucket
docker exec -e AWS_ENDPOINT_URL=http://127.0.0.1:4566 -e AWS_ACCESS_KEY_ID=test -e AWS_SECRET_ACCESS_KEY=test \
  -e AWS_DEFAULT_REGION=ap-south-1 usep-local-s3 python /app/observability/tools/apply_s3_lifecycle.py
```

Result: 3 objects in `observability/otel/{traces,logs,metrics}/year=2026/month=12/day=02/hour=10/`. Both traces were kept (one commit-tier, one with an error). The log line has the allow-listed fields. The lifecycle rules are 90 days per prefix.

Known gaps from this run:
- The collector also writes metrics to Prometheus, which is not running on this network. Those writes fail. S3 is unaffected.
- The log records also carry `code.file.path`, `code.function.name` and `code.line.number`, added by the OpenTelemetry logging handler. They are not in the allow-list. They contain no secrets, but they go beyond the spec.
- The `usep.tier` commit rule only applies to spans that set it; the connectors code does not set it yet.

Real AWS (step 8 below) still needs your AWS access.

---

## 9. Next steps

1. Decide D3 to D6.
2. Create the real AWS dev bucket and keys, then run `apply_s3_lifecycle.py` against AWS.
3. Ingestion model changes in section 6.5, after the decisions.

---

## 10. How to verify

### Postgres

```bash
psql -d usep_observability -c "\dt"
psql -d usep_observability -c "select day, metric, value from metric_daily order by day desc limit 20"
```

### S3, local (inside the container; S3 is not published to the host)

```bash
docker exec usep-local-s3 python -c "import boto3; s3=boto3.client('s3', endpoint_url='http://127.0.0.1:4566', region_name='ap-south-1', aws_access_key_id='test', aws_secret_access_key='test'); [print(o['Key'], o['Size']) for o in s3.list_objects_v2(Bucket='usep-observability-telemetry').get('Contents', [])]"
```

### S3, AWS (after step 3)

```bash
aws s3 ls s3://usep-observability-telemetry/observability/otel/ --recursive
aws s3 cp s3://usep-observability-telemetry/observability/otel/logs/<file>.json.gz - | gunzip | head -c 2000
```

In the AWS console: S3, then `usep-observability-telemetry`, then `observability/otel/`.

### Tests

```bash
.venv/bin/python -m pytest tests/unit -q -p no:warnings --ignore=tests/unit/ingestion/test_secrets.py
cd services/connectors && ../../.venv/bin/python -m pytest tests -q -p no:warnings --ignore=tests/integration
```

Expected: 220 passed in the root unit suite, 234 passed in connectors.
