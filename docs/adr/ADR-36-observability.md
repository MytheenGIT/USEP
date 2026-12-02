# ADR-36: Observability stack, telemetry and audit paths

Status: accepted, 30 Nov 2026 (OI-94). Source: `USEP_Observability.docx`. Decisions and their status are in `docs/observability-decisions.md`. Owner: platform lead.

## Context

Every service must show how it behaves (telemetry) and prove what happened (audit). The two have
different rules: telemetry is sampled and expires; audit is never sampled, is kept seven years and
is written before any commit-class action (HLD 8.3, LLD 8.3, OB-10).

## Decision

- Telemetry uses OpenTelemetry. Services export OTLP to the Collector. The Collector drops
  restricted attributes, adds tenant and component, and samples traces (tail sampling: all
  commit-class traces, all errors, 10% of the rest).
- Backends are the HLD default: Prometheus (metrics and SLO rules), Tempo (traces), Loki (logs),
  Grafana (dashboards), Alertmanager (routing). A vendor APM with OTLP intake is an accepted
  replacement; only Collector exporters change.
- Audit is a separate hash chain per tenant. Each commit-class action writes an intent record,
  runs, then writes a result record. If the intent cannot be written in both locations, the
  action does not run.
- Logs carry an allow-list of fields only. Exceptions are logged as type and frames, never the
  message. Metric labels are declared per metric and never carry identifiers or content.

## Decisions taken for the pilot (owners to confirm)

- OI-90: audit second location is a second bucket with a separate key, in one zone, until a second region is approved. Owner: governance lead, ARB.
- OI-91: one hash chain per tenant. Measure at 200 events per second before splitting it.
- OI-92: Prometheus keeps 30 days. Long-term metrics are an open item.
- OI-93: paging tool is open. Alert receivers are placeholders in `observability/alertmanager.yaml`.
- OI-96: all six quarantine codes are in the enum, each with its retry rule.
- D-2: standard `logging` with a JSON formatter. structlog is not used.

## Consequences

- Burn-rate alerts need SLI metrics that the code must emit. `usep_http_requests_total` and the
  audit failure counter are proposed and must be added where they are emitted.
- Verified on a live PoC stack: one commit-class trace, its log (same `trace_id`) and its metric are
  visible end to end (`observability/tools/e2e_check.py`). Prometheus loads all 35 rules (promtool),
  the burn-rate rules pass their unit tests (`observability/prometheus/tests`), and the collector and
  Alertmanager configs validate with their own tools.
- Audit: the `audit_record` table is append-only (trigger on UPDATE, DELETE and TRUNCATE), and the
  Postgres store is tested against a real database. The verify job, signed checkpoints and WORM batch
  copies are library code with tests. The application role's REVOKE is a deployment step.
- Not yet wired: no commit-class action runs through the audit guard, so OB-10 is not enforced in production.
  The checkpoint and verify jobs are scheduled as CronJobs (see below).
- Decided: one audit chain per tenant (decision 3). `main`'s per-trace chain in `src/usep/ingestion/audit_chain.py`
  is to be retired once its file and S3 adapters write the tenant chain. That migration needs approval.
- Alerts reach people through ServiceNow incidents (decision 1). The bridge is `usep.observability.paging`.
- Scheduled checkpoint and verify jobs run as Kubernetes CronJobs (decision 6), in `platform-iac/jobs/`.
