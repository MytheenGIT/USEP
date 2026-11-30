# Observability decisions

Status as of 30 Nov 2026, branch `feature/observability-foundation`. Each decision has its source. "Made"
means the project owner accepted the suggestion, or a document already decides it. "Implemented" means the
code or configuration exists in the repo, and "verified" means it was run. Source documents are Word files
outside this repository: `USEP_Observability.docx` (Downloads), and `USEP_HLD_v1.0.docx`, `USEP_LLD_v0.1.docx`,
`USEP_Roadmap_v0.1.docx` in `/Users/304497/Documents/KF/Doc/`. Section numbers were read from their text.

## Decisions made

| # | Decision | Made as | Source | Implemented | Verified |
|---|---|---|---|---|---|
| 1 | Alerts become ServiceNow incidents through a bridge (`usep.observability.paging`). Sev1 pages at any time; sev2 pages in business hours; every alert also opens a ticket. | Owner: "use ServiceNow" | Roadmap and HLD 3 already list ServiceNow as a platform source; OBS 13 OI-93 | Bridge, Alertmanager routes, Compose service | Live demo against a local stand-in: create, duplicate protection, and resolve (see the demo guide) |
| 2 | Second audit location: a second bucket in the same zone with its own KMS key, deviation recorded with the ARB, moved to a second region once one is approved | Suggestion accepted | OBS 13 OI-90; LLD 8.3; HLD 8.3; OI-23 | Fail-closed mirrored store (code). No bucket yet | Unit tests only |
| 3 | One audit chain per tenant (`usep.observability.audit`). Main's per-trace chain is to be retired. | Suggestion accepted | OBS 6.2, OI-91; knowledge digest C-16 | Chain, Postgres store, verify job | Unit tests, 4 Postgres tests, and a Kubernetes run |
| 4 | Metrics for 13 months in the PoC: daily Postgres aggregates. | Suggestion accepted | OBS 13 OI-92; OBS 8 | Rollup module (`usep.observability.rollup`), migration `0002_metric_daily.sql`, nightly CronJob `platform-iac/jobs/30-metric-rollup.yaml`, purge at 396 days | Live rollup against Prometheus; integration tests (idempotent rerun, purge) |
| 5 | ADR-36 (observability) accepted, with the observability doc as its draft | Suggestion accepted | OBS 13 OI-94 | `docs/adr/ADR-36-observability.md` | Document only |
| 6 | Scheduled jobs run on Kubernetes CronJobs. Argo CD syncs them in the pilot. The PoC uses the same manifests on the local cluster. | Suggestion accepted | HLD 10.6 and Roadmap Epic 1.1 (Argo CD); OBS 11 | Manifests in `platform-iac/jobs/` | Applied to the local Rancher cluster; checkpoint and verify jobs ran and passed |
| 7 | Tenant budgets: alerts stay silent until the owner sets an amount per tenant. The 30-day window stays for alerts; a calendar-month view is a dashboard item. | Suggestion accepted in part | HLD 13 (tenant budgets) | Alerts and gauge. Amounts and calendar view not set | promtool tests |
| 8 | Lambda: run a short spike before accepting ADR-30 | Suggestion accepted | OBS 4; OI-95 | Flush helper ready. Spike needs an AWS account | Unit tests only |
| 9 | CI on GitHub Actions: unit tests, config checks, promtool, Postgres tests | Suggestion accepted | Repo is on GitHub; HLD 10.5 pipeline | `.github/workflows/observability.yml` | Workflow parses. Not run on GitHub yet (nothing pushed) |
| 10 | The release owner checks the SLO dashboard before each release; a release check can be added later | Suggestion accepted | OBS 9; HLD 9.1 error-budget policy | Runbook and this document | Process, not code |
| 11 | No change to the ingestion detector. Email, phone and password patterns go to the data protection review. | Owner: "No" | OBS 10; chat, 30 Nov | None | None |
| 12 | PoC audit period is six months, with an exit date before the pilot starts (Sprint 6) | Suggestion accepted | Knowledge register D14, O-12; OBS 8 | `RetentionSettings` allows 0.5 years only in `poc` | Unit tests |
| 13 | Grafana uses the local admin account in the PoC. OIDC comes when the identity provider is chosen. | Suggestion accepted | Roadmap Epic 1.2 | Admin password file (git-ignored) | Admin login works |
| 14 | Support model (HLD 11.3): sev1 24x7; sev2 pages in business hours; sev2 to sev4 always get a ticket | Suggestion accepted | HLD 11.3 Table 25 | Alertmanager `time_intervals` and routes | `amtool` routing check |
| 16 | Image registry: GitHub Container Registry (`ghcr.io/mytheengit/usep-observability`), next to the repository. Release tags are immutable; the publish workflow refuses to overwrite one, and the digest is pinned after the first push. | Suggestion accepted (cheapest option that fits the GitHub repo) | `platform-iac/*/kustomization.yaml`; `.github/workflows/observability.yml` | Kustomize image reference and publish job | Renders; not yet pushed |
| 17 | Bridge authentication: a shared bearer token from Alertmanager (file-based, at least 32 characters), constant-time comparison, and a NetworkPolicy that allows only Alertmanager to reach the bridge | Suggestion accepted | Code review of commit ac92aaa | `paging.py`, Alertmanager `http_config`, `platform-iac/bridge/` | Unit tests; 401 checks; Alertmanager delivery through the token |
| 15 | Provisional role owners from the team note: Mytheen platform lead; Akhil observability; Saurav context; Bibin and Balu evaluation; Prasanth connectors | Suggestion accepted, provisional | `docs/claude-project/knowledge/06` (proposed mapping) | CODEOWNERS unchanged (it names roles, and the handles do not exist yet) | Not applicable |

Earlier decisions, unchanged:
- **Phase 3 instrumentation is in scope** (OBS 12, "ingestion first"). Done for the ingestion writer and the
  ingestion observer. Other modules are not built in this repo.
- **Retention periods are settings** (`USEP_RETENTION_*`). The job never deletes audit records.
- **Logs use the standard library with a JSON formatter** (D-2). Structlog is not used.

## Assumptions to confirm

- Business hours are 09:00 to 18:00, Monday to Friday, in `Asia/Kolkata` (`observability/alertmanager.yaml`).
- The ServiceNow demo uses a local stand-in. A real instance needs the URL, a service account, and the
  password from the secret store. The bridge refuses plain HTTP except to local development hosts.
- The checkpoint key is read from an environment variable (a Kubernetes Secret in the cluster). A KMS signing key
  is the pilot design.

## Still open (blocked, with the input needed)

| Item | Input needed | Owner |
|---|---|---|
| Create the ServiceNow service account and assignment group; supply the instance URL | Instance URL, account, group | Platform lead with the ServiceNow admin |
| Second audit bucket and its KMS key; Object Lock verification (OB-16) | AWS account (OI-85), bucket settings | Governance lead, platform lead |
| Monthly budget amounts per tenant | Amounts | Governance lead with the business owner |
| 13-month metric store | Choice of store (aggregate table first) | Platform engineer |
| Lambda spike (ADR-30) | AWS account | Platform engineer |
| Grafana OIDC | Identity provider choice (Epic 1.2) | Security architect |
| Migrate main's file and S3 audit adapters to the tenant chain | Your approval, since it changes main's ingestion code | You, then governance lead |
| Retire the per-trace chain in `src/usep/ingestion/audit_chain.py` | Same approval as above | You |
| Harness run budget test | The harness runtime in this repo | Harness owner |
