"""Observability: logs, metrics, traces and the audit chain (USEP_Observability).

Telemetry (logs, metrics, traces) can be sampled and expires. Audit is never sampled and is kept
for seven years. The two paths do not share code paths beyond `context`.
"""
