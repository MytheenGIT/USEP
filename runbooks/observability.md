# Observability runbooks

Every alert in `observability/prometheus/` links to one heading below (`runbook_url`).
Each entry: what fired, first checks, how to stop the damage, who to escalate to.
Sev 1 and 2 page the on-call; sev 3 and 4 open a ticket (see `observability/alertmanager.yaml`).

## Context API availability fast burn
- **Fired:** error ratio over 1h and 5m is above 14.4x the 0.1% budget (sev1).
- **Check:** `usep:context_api_error_ratio:5m` in Prometheus; the trace of a failed request in Tempo (filter on `usep.tier`); the log lines for the same `trace_id` in Loki.
- **Stop the damage:** roll back the last context-engine deploy from Argo CD; if it is a dependency, fail fast on it.
- **Escalate:** platform on-call; open a Sev 1 review within five business days.

## Context API availability slow burn
- **Fired:** 6x budget over 6h and 30m (sev2).
- **Check:** errors by `outcome` label (`error_5xx`, `timeout`, `contract_broken`). A contract break is a source or client change.
- **Stop the damage:** pin the previous version if one outcome dominates.

## Context API availability slow leak
- **Fired:** 1x budget over 3d (sev4, ticket).
- **Action:** review the error-budget policy (OB-08). At 50% spent in 7 days, freeze non-critical releases.

## Assembly latency fast burn
- **Fired:** more than 5% of assemblies over 1.5 s, at 14.4x over 1h and 5m (sev1).
- **Check:** `usep_context_assembly_seconds` by `cache_hit` and `template`; a cache miss spike points to the cache or the vector engine.

## Assembly latency slow burn
- **Fired:** 6x over 6h and 30m (sev2). Same checks as the fast burn.

## Assembly latency slow leak
- **Fired:** 1x over 3d (sev4, ticket). Review the graph degree class for supernodes (`usep_graph_degree_class`).

## Harness runtime fast burn
- **Fired:** platform-failed runs (`state="FAILED_PLATFORM"`) above 14.4x the 0.5% budget (sev1).
- **Check:** the harness trace; the state of the policy decision point and the bus (DLQ depth).

## Harness runtime slow burn
- **Fired:** 6x over 6h and 30m (sev2).

## Harness runtime slow leak
- **Fired:** 1x over 3d (sev4, ticket).

## Audit write failure
- **Fired:** an audit write failed, or one of the two audit locations is unavailable (sev1).
- **Meaning:** commit-class actions do not run while audit is down (OB-10). Advisory answers continue.
- **Check:** the audit store (Postgres) and the WORM bucket; the audit writer's logs for the error type.
- **Escalate:** governance lead at once.

## Audit chain mismatch
- **Fired:** the verify job found a chain break or a checkpoint mismatch (sev1).
- **Action:** freeze writes for the tenant, keep the evidence, and escalate to governance. Do not repair records in place (they are append-only).

## Evidence store unavailable
- **Fired:** the evidence store is down; commit-class actions stop (sev2). Advisory answers continue.
- **Check:** the S3 Object Lock bucket and its IAM role.

## Secret detected
- **Fired:** a payload was quarantined as `Q-SECRET` (sev3).
- **Action:** the object is redacted and the owner is alerted. Only the owner confirms redaction (LLD 4.5). Never copy the payload into a ticket.

## Restricted value in telemetry
- **Fired:** the telemetry scanner or the redaction test found a restricted value (sev1).
- **Action:** stop the emitting service's telemetry export, purge the affected stored signal, and find the call site that added the field. Check the allow-list in the logging module and the Collector's `attributes/drop-restricted` rules.

## Projection lag
- **Fired:** projection lag above 10 minutes for 5 minutes (sev3).
- **Check:** `usep_projection_lag_seconds` by `store`; the projector's consumer lag.

## Policy decision point down
- **Fired:** no policy decisions while harness runs are active (sev1). Requests are denied.
- **Check:** the PDP pod and its health endpoint; restart it if it is stuck.

## Queue or DLQ growth
- **Fired:** the oldest message is older than 15 minutes (sev3), or messages sit in a dead-letter queue (sev2).
- **Check:** the consumer's error logs by `reason_code`; redrive only after the cause is fixed.

## Run budget stop
- **Fired:** a run ended `ESCALATED` on a budget breach (sev3). This is working as designed.
- **Action:** check the run's token and tool-call counts against the 150,000-token, 40-call and 20-minute budgets.

## Telemetry gap
- **Fired:** the OpenTelemetry Collector is down for five minutes (sev2).
- **Meaning:** services keep working and buffer. Traces and logs since the outage may be missing.
- **Action:** restart the Collector; check its memory limiter and the exporter queues.

## Tenant spend
- **Fired:** a tenant's model spend over the last 30 days reached 50% (sev4), 80% (sev3) or 100% (sev2) of its monthly budget.
- **Check:** `usep:tenant_spend_ratio:30d` by tenant; the models and purposes in `usep_model_tokens_total` and `usep_model_cost_usd_total`.
- **At 100% (HLD 13):** advisory answers continue on the small model, and new commit-class runs need approval. Confirm the gateway applied this before closing the alert.
- **Budget source:** the monthly budget is `usep_tenant_budget_usd`, set per tenant from configuration. The alerts stay silent until a budget is set.
