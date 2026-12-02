# USEP: Universal Semantic Engineering Platform

USEP is the Engineering Context Layer. It reads engineering work from source systems (Jira, Confluence, GitLab, GitHub, ServiceNow, Figma, and Azure DevOps once enabled), stores the raw content encrypted with provenance, normalizes it, and builds an ontology and knowledge graph from it. Later phases add retrieval over chunks and answers with cited sources.

This README is the reference for the repository: what is here, how it fits together, how to run and test each part, and the rules every change must follow. The detailed docs it links to remain the source for their own topics.

## Status

| Area | State |
|---|---|
| Phase 1 ingestion service (`services/connectors/`): sources, sync, encrypted raw store, normalize step, cursors, audit, scheduler, GitLab webhook | Built and runnable in development |
| Postgres data model (`services/connectors/db/init/`): connector, activity, configuration, schedule, audit and normalize tables | Built; the init scripts run at every start |
| Admin console (`ui/`): configurations, Activity, Settings (schedule), knowledge graph | Built; runs against the real API or an in-browser mock |
| Vault (Infisical) for bootstrap settings and console credentials | Built as an option; no ADR accepted yet |
| "Ask the agent" | Mock only. It answers a few fixed question types from the graph on screen. It is not a language model |
| Ontology (`ontology/`) and its loader and gate (`src/usep/ontology/`) | Built; checks run locally and in CI |
| Golden set (`evals/`) | Engineering draft, synthetic data (182 items, OI-49). Not pilot evidence |
| Observability (`src/usep/observability/`, `observability/`) | Built and tested locally; the production collector config has not been run against a real bucket |
| Not built | 24-hour reconciliation and tombstones, connector state machine, dead-letter storage, retention clean-up, Kafka publisher, Vault references for source tokens, migrations beyond the init scripts |
| Infrastructure (`platform-iac/`), policies (`policies/`), harnesses, most services | Placeholders for later sprints |

Phase 1 is ingestion only. There are no embeddings, chunking, vector storage, retrieval, LLM calls or RAG answering yet. The PoC is read-only: no action adapter is enabled, so nothing writes back to a source system.

Proposals in the ontology, the golden set and the freshness and fetch design are pending ARB or SME review (OI-49 and the open ADRs in `docs/claude-project/knowledge/`). Nothing in this repository is signed or published yet.

### Architecture components and sprints

The platform is planned as components C-01 to C-17 (HLD sections 4.4, 12.1 and 16). The table shows the plan and what this repo has.

| Component | Planned folder | Sprint | Language default (HLD 16) | Status in this repo |
|---|---|---|---|---|
| C-01 Source connectors | `services/connectors/` (one folder per source was planned) | 3 | Python; Go or Java 21 allowed | One service with a folder per source. Jira, Confluence, GitLab, GitHub, ServiceNow and Figma are built; Azure DevOps is registered when enabled, with no dedicated sync route |
| C-02 Pipeline | `pipeline/` | 3 | Python | Normalization runs inside the connectors service (`normalize_job.py`); `pipeline/` is empty |
| C-03 Event bus | provisioned from `platform-iac/` | 1 | | Logging publisher only; Kafka adapter pending (O-19) |
| C-04 Fabric writer and projectors | `fabric-writer/`, `projectors/` | 3 | Python | Empty |
| C-05 Stores | provisioned from `platform-iac/` | 1 | | Postgres for the data model and optional raw and audit stores; S3 for raw objects when configured |
| C-08 Context engine | `context-engine/` | 4 | Python | Empty |
| C-09 Model gateway config | `model-gateway-config/` | 4 | Configuration for an open-source LLM gateway | Empty |
| C-10 Harness runtime | `harness-runtime/` | 5 | Python; Temporal workers | Empty |
| C-11 Action adapters | `action-adapters/` | 5 | Python | Empty (no action adapter enabled in the PoC) |
| C-12 API gateway and MCP | `gateway/`, `mcp-server/` | 5 | Python 3.12, FastAPI | Empty; the connectors service has no gateway in front of it |
| C-14 Identity | provisioned from `platform-iac/` | 1 | | Not built; the admin console uses one configured admin account |
| C-15 Evaluation | `evaluation/` | 6 | Python | Empty; the golden-set checker is in `evals/` |
| C-16 Audit | `audit/` | 6 | Python | Audit events are written by the connectors service (file, Postgres or S3) |
| C-17 Observability | `observability/`, `platform-iac/` | | | Built locally (see Observability) |

### Folder ownership and sprints

| Folder | Holds | First sprint | Owner role (HLD 4.4, 12.1) |
|---|---|---|---|
| `platform-iac/` | Terraform modules, cluster add-ons, Argo CD apps for dev, test, staging and prod; runbooks. Today: the local observability profile | 1 | Platform lead |
| `services/` | One folder per service | 1 to 6 | Per component |
| `ontology/` | Core, packs, shapes, templates, tests | 2 | Lead ontology engineer |
| `harnesses/` | `architecture-impact/` and `development/`: definition, verifiers, tests | 5 | Harness engineer |
| `policies/` | Rego bundles and policy tests | 1 | Security architect |
| `evals/` | Golden set per domain, its checker and tests; regression and red-team suites | Draft now; suites in 4 | Context engineering lead |
| `docs/adr/` | ADR-19 onward (ADR-01 to ADR-18 are in HLD 18) | any | Semantic architect |
| `config/`, `runbooks/` | Placeholders (`.gitkeep`) | | |

### Where other project material lives

Plans, status and evidence are kept in a `phases/` folder next to this repository, and reference material in a `knowledge/` folder. Neither is in this repository. The decisions register and the open items are copied into `docs/claude-project/knowledge/`. The shared catalogue of configuration keys is `config/defaults.yaml` and the connection definitions are in `config/connections.yaml`, both in the sibling folder outside this repository.

## Repository layout

```
services/connectors/   FastAPI ingestion service: connectors, sync, scheduler, data model, console API,
                       and the ingestion package (services/connectors/usep/ingestion)
src/usep/              Shared Python package: core, adapters, ontology loader and gate, observability, sensitive-data detector
ui/                    Admin console (React 18, TypeScript, Vite, Cytoscape.js)
ontology/              World model as YAML and SHACL: core, packs, templates, checks and tests
evals/                 Golden set (draft), checker and tests; regression and red-team suites (later)
observability/         Collector configs, storage config, telemetry tools
platform-iac/          Local observability stack (and, later, Terraform, Argo CD and runbooks)
tests/                 Root tests for src/usep (core and observability)
docs/                  ADR folder, integration plans, open decisions, observability doc, Claude project knowledge pack
policies/, harnesses/, services/* (others)   Placeholders for later sprints
```

Key documents:

- `CLAUDE.md`: commands and architecture for Claude Code.
- `services/connectors/README.md`: ingestion path, run instructions, development-only items. Part of it is out of date (see Known gaps).
- `ontology/README.md`: ontology structure, rules the checks enforce, how the code loads it.
- `ui/README.md`: console flow, showcase mode, UI commands.
- `evals/README.md`: golden set rules.
- `docs/observability-telemetry.md`: telemetry layout, local run, tests.
- `docs/ingestion-integration-plan.html`, `docs/ingestion-open-decisions.html`, `docs/ingestion-backend-demo.html`: plan, open decisions and demo for the ingestion layer.
- `docs/claude-project/`: project instructions, decisions register, architecture reference, development standards and open items.

## Ingestion service (`services/connectors/`)

### Sources

| Source | Folder | How it is selected | Notes |
|---|---|---|---|
| Jira | `jira/` | project keys, and/or JQL queries | Descriptions converted from Atlassian Document Format (`adf.py`) |
| Confluence | `confluence/` | space keys | |
| GitLab | `gitlab/` | project ids or paths, or all member projects | Token or SSH key. Archived projects are skipped; member projects are re-discovered on the refresh interval |
| GitHub | `github/` | repositories, or all member repositories | Token or SSH key; GitHub Enterprise through the base URL |
| ServiceNow | `servicenow/` | tables (for example `incident`, `change_request`), optional encoded query | One scope per table; read-only integration user |
| Figma | `figma/` | file keys (or URLs with `?node-id=`) | Off until the DPIA is approved (`USEP_INGESTION_FIGMA_DPIA_APPROVED=true`, ADR-025, O-05) |
| Azure DevOps | `ado/` | project names | Registered when enabled; there is no dedicated `POST /sync/ado` route |
| Local git repository | `gitrepo/` | local path | Connector code exists; it is not registered in `container.py` |

Every source is optional. Nothing is read from a source until it is selected with `USEP_INGESTION_<SOURCE>_ENABLED=true`. A selected source must be complete, or the service lists the missing values and refuses to start. Each connector has one or more scopes, and each scope has its own cursor.

Every connector follows the same contract (`common/connector_base.py`). A failure on one object is reported and does not fail the whole run. An exception from the scope listing fails only that scope.

### Ingestion path

`SyncService` runs each scope through the shared ingestion code:

1. `CursorManager.start_batch` gives the resume point: the stored cursor minus an overlap window.
2. The connector fetches the scope from that point. Each HTTP call waits for a rate-limit token and retries on 429 and 5xx, honouring `Retry-After` (`common/client_base.py`, `usep/ingestion/runtime/`).
3. Each document goes to `RawPayloadWriter`, with an envelope (`_usep`): object type, scope, checkpoint, source version, extraction time and access attributes. The writer:
   - scans for secrets and personal data. A **secret** is stored encrypted and audited (`object.secret_detected`), and it is masked later. **Restricted personal data** (card numbers, Aadhaar, PAN, SSN) is quarantined;
   - skips content that has not changed;
   - encrypts each object with AES-256-GCM, using one data key per object;
   - stores it on disk, in Postgres or in S3, under keys such as `raw/<tenant>/<source>/<scope>/<type>/<id>/<hash>.json`, and mirrors the same ciphertext under `raw_data/<connector_id>/<activity_id>/`;
   - publishes a reference-only event with the source version, extraction time and access attributes.
   `acl_ref` is `owners-only` until a permission mapping exists (LLD 4.4).
4. The cursor moves only after the writes succeed. It never moves past an object whose write failed, so that object is fetched again on the next run.
5. After a successful run, the **normalize** step (`normalize_job.py`) decrypts each object, masks secrets and identifiers, applies a sensitivity label, and writes the result under `normalized/<normalize_id>/` with the same encryption. It records one `normalize` row whose hash covers the sorted file hashes.
6. Each run is audited in a hash-chained trail, and the console's runs are also written to the Postgres data model.

### Data model

`services/connectors/db/init/` defines the platform schema, taken from the "Connector" sheet: `tenant`, `groups`, `status`, `connector_type`, `trace_type`, `schedule_type`, `config_type`, `avatar`, `users`, `connector`, `connector_activity` (and its details), `normalize`, `configuration`, `schedule` and `audit_log`. Every script runs at each start through the `db-init` service, so each statement must be safe to repeat. `000_legacy_renames.sql` migrates older databases.

`db/connector_registry.py` bridges the console's sources to these tables. It writes nothing unless the database is Postgres. Connector tokens are stored encrypted with the tenant key.

### Storage and audit

- **Raw store**: `USEP_INGESTION_RAW_STORE` is `file` (default, under `output/`), `postgres` (the `raw_blob` table) or `s3`. All three hold the same encrypted bytes.
- **Audit**: `USEP_INGESTION_AUDIT_STORE` is `file` (default, JSON lines, hash-chained), `postgres` (the `audit_event` table, with UPDATE and DELETE blocked by a trigger) or `s3` (one object per event).
- **Readable output**: with `USEP_INGESTION_JSON_SINK_ENABLED=true` (the default for now), each run writes `output/<source>/<run>.json` and a summary. These files are not encrypted.
- `tools/read_raw.py` lists raw objects and decrypts one with the key in `.env`.

### Schedulers

Two schedulers run in the same process:

- `IngestionScheduler` (`scheduler.py`, APScheduler) runs the sources configured in `.env`, one interval job per source and scope. The default interval is 60 minutes, set per source or per scope. `USEP_INGESTION_SCHEDULER_ENABLED=false` runs only on demand.
- `ConsoleScheduler` (`console_api/scheduling.py`) runs the Settings page's cron schedule. Each job re-reads one connector for every ready configuration that uses it, as the Refetch button does, so only changes since the last cursor are fetched. The choices are stored in Postgres (`scheduler_store.py`).

The console scheduler keeps its jobs in one process, so run a single service instance.

### Webhooks

`POST /webhooks/gitlab` accepts a GitLab push or merge-request event. GitLab sends the secret in `X-Gitlab-Token`, and the route compares it in constant time. Without a configured secret the route answers 503 (fails closed). Matching scopes are synced.

### HTTP API

The `api` routes need `Authorization: Bearer <USEP_INGESTION_API_TOKEN>`, except `GET /health` and the GitLab webhook.

| Method and path | Purpose |
|---|---|
| `GET /health` | Liveness |
| `GET /sources` | List sources and their state |
| `POST /sources/{source}/check` | Check one source's connection and scopes |
| `GET /sync/{source}/scopes` | List the scopes of a source |
| `POST /sync/{source}` | Sync one source (for example `jira`, `github`) |
| `POST /sync/all` | Sync every registered source |
| `GET /results/{source}` and `GET /results/{source}/{run_id}` | Run results |
| `POST /webhooks/gitlab` | GitLab webhook (`X-Gitlab-Token`) |

### Admin console API

Every path is under `/api` and uses the session from `POST /api/auth/login`. The console has a login throttle and uses the admin account from `.env`.

| Method and path | Purpose |
|---|---|
| `POST /api/auth/login`, `POST /api/auth/logout` | Sign in and out |
| `GET /api/connector-defaults` | Defaults for each connector form |
| `POST /api/connectors/{source}/test` | Check a connection; only problems are shown |
| `POST /api/connectors/{source}/repositories` | List repositories the token can reach |
| `GET /api/configurations`, `POST /api/configurations` | List and create configurations |
| `GET /api/configurations/{id}` | One configuration |
| `POST /api/configurations/{id}/connectors` | Add connectors to a configuration |
| `POST /api/configurations/{id}/connectors/{source}/refresh` | Refetch one connector (202) |
| `GET /api/configurations/{id}/graph` | The knowledge graph for a configuration |
| `GET /api/settings/scheduler`, `PUT /api/settings/scheduler` | Read and save the cron schedule |
| `GET /api/data/connectors`, `/api/data/activities`, `/api/data/audit` | Read-only views of the data-model tables (Activity page) |

Security controls in the console and ingestion code:

- Private or internal source hosts are refused unless `USEP_INGESTION_ALLOW_PRIVATE_SOURCE_HOSTS=true` (`console_api/netguard.py`).
- Typed credentials are held in memory until processing finishes. With Infisical configured they are kept there instead (`console_api/secrets_store.py`).
- SSH access to GitLab or GitHub needs known host keys (`USEP_INGESTION_SSH_KNOWN_HOSTS` or a file). The public github.com and gitlab.com keys are built in.
- Secret values are kept out of run snapshots, logs and responses.

### Configuration

Settings are environment variables with the `USEP_INGESTION_` prefix. `services/connectors/.env.example` lists every one with its meaning. Copy it to `.env`; `.env` is git-ignored. The groups are:

- **Required**: tenant id, development key-encryption key, API token, admin username and password.
- **Storage**: raw store, audit store, database URL, S3 bucket and region.
- **Sources**: one `<SOURCE>_ENABLED` switch per source, plus its base URL, credentials and scopes.
- **Scheduling and webhooks**: scheduler switch and intervals, `WEBHOOK_SECRET`.
- **Vault (optional)**: Infisical. Bootstrap credentials come from the environment, and the other settings can come from the vault. This is an option, and it has no ADR yet.
- **Behaviour**: readable JSON output, private host policy, SSH known hosts.

Run the service with `--env-file .env`. Plain `uvicorn` does not read `.env`, and settings set only there are silently ignored.

### Run it

```powershell
cd services\connectors
copy .env.example .env                                    # fill in the required values
docker compose up --build                                 # Postgres, db-init and the service on http://localhost:8000
docker compose -f docker-compose.yml -f docker-compose.s3.yml up --build   # also a local S3 mock for the s3 raw store
uvicorn main:app --port 8000 --env-file .env              # without Docker; needs a running Postgres
```

```powershell
curl -X POST "http://localhost:8000/sync/jira" -H "Authorization: Bearer $env:USEP_INGESTION_API_TOKEN"
```

Development-only items, to replace before real data (decisions pending in `docs/ingestion-open-decisions.html`):

- Write-once protection depends on the bucket's own settings (versioning and Object Lock). The service only warns when they are missing.
- Key wrapping uses one local key (`usep.adapters.local_kek`). The HLD asks for Vault or KMS (O-04). Infisical covers some bootstrap settings but not the key.
- Source tokens are still read from settings. Vault references for them are open item O-18.
- `LogEventPublisher` only logs. The `raw.<family>` topic on Kafka needs its adapter and ADR-037 (O-19).
- The Postgres tables are created by the init scripts. There is no migration tool.
- The readable output in `output/` is unencrypted. Jira attachments, when downloaded, are saved under `output/binaries` without scanning or encryption.
- Console schedules run in one process. Run one instance.

## Admin console (`ui/`)

React 18, TypeScript, Vite and Cytoscape.js. There is no UI framework or router dependency.

- **Configurations**: the admin signs in, then sets up a configuration with up to six connector tabs (Jira, Confluence, GitLab, GitHub, ServiceNow, Figma). No connector is mandatory; each has a "Use <connector>" switch, and at least one must be on. GitLab and GitHub let you pick repositories from a list the token can reach.
- **Connect and create**: checks each connection, creates the configuration and opens a processing page.
- **Add a connector** to a ready configuration, or **Refetch** a connector in it: only the new or changed data is read, and the graph is rebuilt.
- **Knowledge graph**: opens when processing is done. The graph grows with the connectors on.
- **Activity**: the connectors, activities and audit tables from the Postgres data model.
- **Settings**: the cron schedule for automatic refetches. It warns when automatic updates are off.
- **Ask the agent**: a preview mock with a fixed set of question types. It cites the nodes it used.
- **Profile and sign-out** at the bottom of the sidebar.

Commands:

```powershell
cd ui
npm install
npm run dev     # http://localhost:5173, calls the real API (proxy /api -> VITE_API_TARGET, default http://localhost:8000)
npm run demo    # the same UI on an in-browser mock with SYNTHETIC data; no backend or accounts; login admin / admin
npm test
npm run build   # type-check and production build
```

`VITE_USE_MOCK=true` also enables the mock. The mock is development-only.

## Shared package (`src/usep/`)

| Module | Holds |
|---|---|
| `core/` | Config, clock, errors, IDs (UUID v7), base models |
| `adapters/` | Vendor code behind ports: `local_files`, `local_kek`, `s3`, `vault` |
| `ontology/` | Bundle loader (fails closed) and gate G1 |
| `observability/` | Telemetry setup, logging, metrics, context, propagation, serverless flush |
| `sensitive/` | The sensitive-data detector and patterns (`detector.py`, `patterns.py`, `result.py`). The ingestion writer, the normalize step and telemetry redaction all use it |

The ingestion package is no longer here. It is in `services/connectors/usep/ingestion/` (domain, ports, runtime, raw, cursor, normalize, audit chain). Its `sensitive/` folder now holds only the settings guard.

Rule: `domain/` and `ports/` import no vendor SDK. Vendor code lives only in `adapters/`.

## Ontology (`ontology/`)

The world model is plain files in Git: 16 core concepts, 12 relationship types, 7 semantic domains, shapes, policy hooks and baseline policies, plus four pack levels (industry, org, app, project) and 8 query templates. Packs add; they never delete or redefine a core concept, and they can only tighten policies.

- `src/usep/ontology/bundle.py` loads the core and the pinned packs. It fails closed on a missing pack, a pack that needs a different core, a duplicate term, or a mapping to an unknown concept.
- `gate.py` (gate G1) checks each record against the app pack mapping. A failing record is quarantined as `Q-SCHEMA`.
- Every context package carries the ontology version and pack digests, so a different pin never reuses a cached package.

```powershell
python ontology\tools\check_ontology.py
python -m pytest ontology\tests -q
```

## Golden set (`evals/`)

`golden/golden_set_engineering.yaml` is a synthetic draft of 182 items for the engineering domain (OI-49). Targets are at least 150 items per domain at pilot start, growing to 300. Regression and red-team suites come in Sprint 4. PoC results are engineering-graded, not pilot accuracy evidence (ADR-035).

```powershell
python evals\tools\check_golden.py
python -m pytest evals\tests -q
```

## Observability (`src/usep/observability/`, `observability/`)

- **Telemetry**: traces, metrics and logs are sent with OpenTelemetry over OTLP. Telemetry is on only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. Failures never stop the service (HLD 10).
- **Redaction**: only allow-listed log fields leave the process. Sensitive values are withheld, and exception messages are replaced by the type and stack frames.
- **Metrics**: each metric has a fixed label set and rejects identifier labels. Histogram buckets match the SLO rules (1.5 s boundary).
- **Collector**: `observability/otel-collector.yaml` drops restricted attributes (prompts, authorization headers, exception messages), tail-samples traces, and writes logs, traces and metrics to S3 as gzipped OTLP JSON in hourly folders. Metrics also go to Prometheus.
- **Storage**: `observability/config/telemetry-storage.yaml` holds the bucket, region, prefixes and 90-day retention. `observability/tools/apply_s3_lifecycle.py` applies the retention and keeps the bucket's other lifecycle rules.
- **Local stack**: `platform-iac/profiles/observability-local/docker-compose.yml` runs the collector, Prometheus and an in-memory S3 stand-in.

Local run and checks are in `docs/observability-telemetry.md`. Open point: the production collector config hard-codes the bucket and region, and it has not been run against a real bucket.

## Checks

Run these before every push:

```powershell
python ontology\tools\check_ontology.py
python -m pytest ontology\tests -q
python evals\tools\check_golden.py
python -m pytest evals\tests -q
python -m pytest tests -q                       # root: src/usep core and observability
cd services\connectors; python -m pytest -q     # connector service, incl. ingestion unit tests
cd ..\..\ui; npm test; npm run build
```

Python 3.12 is required (`requires-python` in `pyproject.toml`). Install dependencies as described in `CLAUDE.md`. The coverage, mypy and import-linter settings in the root `pyproject.toml` still name `usep.ingestion.domain`, `runtime`, `ports`, `cursor`, `raw` and `pipeline`, which now live in the connectors service, so those checks do not cover that code yet. The `sensitive` entries have been moved to `usep.sensitive`.

## Git and contribution rules

- Default branch `main`. Merge by pull request only, with CODEOWNERS review. Changes to `ontology/` follow the HLD 6.2 change path.
- Line endings are LF (`.gitattributes`).
- Never commit `.env` files, keys, certificates, `*.tfstate`, database dumps, graph data, evidence or sealed-package exports, model weights, or Office or PDF files. Use Vault references.
- `CODEOWNERS` lists roles, not people. Replace each role with a team handle when owners are named.
- Before sharing the folder, check `git status --ignored`. Share through Git, not a zip copy.
- Runtime data (the stores, evidence, events), secrets, keys and run state are never committed. `.gitignore` blocks them. Empty folders carry a `.gitkeep`.
- Connections are config keys plus Vault references. Configuration keys use the `USEP_INGESTION_` prefix, and come from the shared catalogue `config/defaults.yaml` outside this repository.

Architecture rules (from `docs/claude-project/` and the HLD):

- Tenant ID is in every token, query and event. Authorization happens inside retrieval, not after it.
- Only the fabric writer inserts into fact tables. Only action adapters write to sources (ADR-05). Nothing writes directly to a projection store.
- Every read, write, external call and model call emits an audit event. If an audit cannot be written, the action does not proceed (fail closed).
- Generated IDs are UUID v7. Timestamps are UTC ISO 8601 with milliseconds. Watermarks are event times.
- No secrets in code, images, prompts, logs or Git. Use Vault references.
- Never request, store, process or display SSN, Aadhaar, PAN, passport numbers, driver's license numbers, credit card numbers or patient records.
- Prompts and completions are stored in the evidence store and referenced by ID, never in general logs.
- Vendors sit behind ports. Do not add LangGraph, Graphify, JEV, a new database, a new bus or a new model vendor until its ADR is accepted. Infisical is in use without an ADR yet.
- Technology follows the reference profile (HLD 16, Table 34). Python 3.12 and FastAPI are the default for services. Other languages need an ADR.
- Every story cites its component, source section, ADR and test. Every delivered piece gets a build record (`docs/claude-project/templates/`).

## Open items to watch

| Item | What it is |
|---|---|
| O-04 | Vault or KMS for key wrapping (today: one local development key) |
| O-05 | DPIA sign-off before Figma can be enabled |
| O-14 | Whether the HLD and LLD are binding |
| O-18 | Vault references for source tokens (today: settings; Infisical is an option for some values) |
| O-19 | Kafka adapter and ADR-037 for the `raw.<family>` topic |
| O-49 | ARB or SME review of the ontology and golden-set proposals |
| OI-63 | Scope values in `systems.yml` are not read at run time yet |
| OI-95 | Serverless telemetry (`serverless.py`) has no caller yet |
| ADR (open) | An ADR for Infisical, which is in use without one |

Full list: `docs/claude-project/knowledge/07-open-items.md`.

## Known gaps

- The "Ask the agent" page is a mock.
- Azure DevOps has no dedicated sync route, and the local git connector is not registered in the container.
- Not built: 24-hour reconciliation and tombstones, the connector state machine, dead-letter storage, retention clean-up.
- The production observability config is not run against a real bucket, and the bucket and region are hard-coded there.
- Raw-object write-once protection depends on bucket settings the service cannot enforce.
- The readable output in `output/` is unencrypted and must be disabled before real data.
- Stale configuration: the root `pyproject.toml` coverage, mypy and import-linter settings still name `usep.ingestion.domain`, `runtime`, `ports`, `cursor`, `raw` and `pipeline`. `services/connectors/README.md` still says webhooks and normalization are not built, and it describes the old `src/usep` layout.
