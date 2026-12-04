# USEP: Universal Semantic Engineering Platform

USEP is the Engineering Context Layer. It reads engineering work from source systems (Jira, Confluence, GitLab, GitHub, ServiceNow, Figma, and Azure DevOps once enabled), stores the raw content encrypted with provenance, normalizes it, and builds an ontology and knowledge graph from it. Later phases add retrieval over chunks and answers with cited sources.

Current content: the repository setup (`.gitignore`, `.gitattributes`, `.editorconfig`, `.env.example`, `CODEOWNERS`, `requirements-dev.txt`), the ontology in `ontology/` (see `ontology/README.md`), a draft golden set with its checker in `evals/` (see `evals/README.md`), and the first ingestion slice: source connectors as Lambdas (`services/connectors/`), the acquisition pipeline and ontology run-time (`src/usep/`), and a deployment template (`platform-iac/lambda/`). See "Ingestion flow" below. Empty folders carry a `.gitkeep`. Everything else is an empty skeleton until its sprint starts.

Status: the ingestion slice (connectors, S3 event bus, acquisition pipeline, ontology run-time) works end to end on dummy data and is not deployed or run against real systems. Nothing after the entity candidates exists yet (resolver, fabric writer, stores, projectors). The proposals (ontology attributes, golden set entities, freshness and fetch design) are pending ARB or SME review (OI-49 and the open ADRs in `../knowledge/08-conflicts-and-open-items.md`). Nothing here is signed or published.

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

- Default branch `main`. Protect it; merge by pull request only, with CODEOWNERS review (HLD 6.2 change path for `ontology/`).
- Line endings are LF (`.gitattributes`), so signed packs and canonical hashes are stable across machines.
- Never commit: `.env` files, keys, certificates, `*.tfstate`, database dumps, event-bus objects, graph data, evidence or sealed-package exports, model weights, Office or PDF files. Use Vault references.
- `CODEOWNERS` lists roles, not people. Replace each role with a team handle when the owners are named.
- Run the checks before every push (see "Run and test" below).
- Before sharing the folder with the team, check `git status --ignored` so no local, secret or runtime file goes out. Share through Git, not a zip copy.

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
| GitLab | `gitlab/` | project ids or paths, or all member projects | Sign in with a token or SSH key |
| GitHub | `github/` | repositories, or all member repositories | Token or SSH key; GitHub Enterprise via base URL |
| ServiceNow | `servicenow/` | tables (for example `incident`, `change_request`), optional encoded query | One scope per table |
| Figma | `figma/` | file keys | Off until the DPIA is approved (`INGESTION_FIGMA_DPIA_APPROVED=true`, ADR-025, O-05) |
| Azure DevOps | `ado/` | project names | Registered when enabled in configuration; there is no dedicated `POST /sync/ado` route |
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
   - stores it under `raw_data/<tenant>/<connector>/<activity>/<run>/<id>.json` (encrypted), with an index marker under `raw_data/<tenant>/_index/` so an unchanged object is skipped, on disk or in S3;
   - publishes a reference-only event that carries the source version, extraction time and access attributes.
   `acl_ref` is `owners-only` until a permission mapping exists (LLD 4.4).
4. The cursor moves only after the writes succeed. It never moves past an object whose write failed, so that object is fetched again on the next run.
5. After a successful run, the **normalize** step (`normalize_job.py`) decrypts each object, masks secrets and identifiers, applies a sensitivity label, and writes the result under `normalized/<normalize_id>/` with the same encryption. It records one `normalize` row whose hash covers the sorted file hashes.
6. Each run is audited in a hash-chained trail, and the console's runs are also written to the Postgres data model.

### Data model

`services/connectors/db/init/` defines the platform schema, taken from the "Connector" sheet: `tenant`, `groups`, `status`, `connector_type`, `trace_type`, `schedule_type`, `config_type`, `avatar`, `users`, `connector`, `connector_activity` (and its details), `normalize`, `configuration`, `schedule` and `audit_log`. Every script runs at each start through the `db-init` service, so each statement must be safe to repeat. `000_legacy_renames.sql` migrates older databases.

`db/connector_registry.py` bridges the console's sources to these tables. It writes nothing unless the database is Postgres. Connector tokens are stored encrypted with the tenant key.

### Storage and audit

- **Raw store**: `INGESTION_RAW_STORE=file` (default, under `output/`) or `s3`. Both use the same keys and the same encrypted bytes.
- **Database**: Postgres, through `db/` (`INGESTION_DATABASE_URL`). The service will not start if the database or the raw store cannot be used.
- **Audit**: `INGESTION_AUDIT_STORE` is `file` (default, JSON lines, hash-chained), `postgres` (the `audit_event` table, with UPDATE and DELETE blocked by a trigger) or `s3` (one object per event).
- **Readable output**: with `INGESTION_JSON_SINK_ENABLED=true`, each run writes `output/<source>/<run>.json` and a summary. These files are not encrypted; turn them off before real data.
- `tools/read_raw.py` lists raw objects and decrypts one with the key in `.env`.

### Schedulers

Two schedulers run in the same process:

`scheduler.py` (APScheduler) runs one interval job per source and scope. The default interval is 60 minutes, set per source (`*_interval_minutes`) or per scope. Set `INGESTION_SCHEDULER_ENABLED=false` to run only on demand.

### HTTP API

Every route except `/health` needs `Authorization: Bearer <INGESTION_API_TOKEN>`.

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

- Private or internal source hosts are refused unless `INGESTION_ALLOW_PRIVATE_SOURCE_HOSTS=true` (`console_api/netguard.py`).
- SSH access to GitLab or GitHub needs known host keys (`INGESTION_SSH_KNOWN_HOSTS` or a file). Public github.com and gitlab.com keys are built in.
- Secret values are kept out of run snapshots, logs and responses.

### Configuration

All settings are environment variables with the `INGESTION_` prefix. `services/connectors/.env.example` lists every one with its meaning. The main groups are:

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
curl -X POST "http://localhost:8000/sync/jira" -H "Authorization: Bearer $env:INGESTION_API_TOKEN"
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
- Connections are config keys plus Vault references. Configuration keys use lower_snake_case with a service prefix (for example `INGESTION_`) and come from the shared catalogue `config/defaults.yaml`, which sits outside this repository, next to it. Connection definitions are in `config/connections.yaml` in the same sibling folder.

Architecture rules (from `docs/claude-project/` and the HLD):

- Tenant ID is in every token, query and event. Authorization happens inside retrieval, not after it.
- Only the fabric writer inserts into fact tables. Only action adapters write to sources (ADR-05). Nothing writes directly to a projection store.
- Every read, write, external call and model call emits an audit event. If an audit cannot be written, the action does not proceed (fail closed).
- Generated IDs are UUID v7. Timestamps are UTC ISO 8601 with milliseconds. Watermarks are event times.
- No secrets in code, images, prompts, logs or Git. Use Vault references.
- Every story cites component, source section, ADR and test (`../templates/story.md`). Every piece of delivered work gets a build record.
- Technology choices follow the reference profile (HLD 16, Table 34), and each one is swappable only by ADR. Python 3.12 and FastAPI are the default for every service. Any other language for a service (for example Go or Java 21 for a connector) needs its own ADR. Do not add a vendor (for example LangGraph, Graphify or JEV) until its ADR is accepted.

---

# Ingestion flow (C-01, C-03, C-02)

S3 holds the events and SQS delivers them (ADR-19, proposed). No Kafka. One stack per environment (`dev`, `staging`, `prod`).

```
EventBridge schedule {"source": "jira"}
   v
[1] Connector Lambda  usep-<env>-connectors   (services/connectors/lambda_handler.py)
    read cursor -> fetch from the source API (incremental)
    per object: raw snapshot -> S3 raw/...   then event -> S3 bus/raw.<source>/...
    cursor moves only after every event is written
   v   S3 notification on bus/raw.*  ->  SQS standard queue usep-<env>-raw-events  (5 receives -> dead-letter queue)
[2] Pipeline Lambda   usep-<env>-pipeline     (src/usep/adapters/aws_lambda/pipeline_handler.py)
    parse+normalize -> redact -> label -> map to ontology -> gate G1 -> write evidence -> publish
   v
    bus/entity.<domain>/...   node and edge candidates        bus/quarantine/...   records that failed
    bus/evidence.<family>/... one pointer per evidence object: the handoff to chunking and the LLM team
```

Seven sources: Jira, GitLab, GitHub, Confluence, Figma, ServiceNow, Azure DevOps. The pipeline stops at entity candidates. The entity resolver, steward review, fabric writer, PostgreSQL commit and projectors come next and are not built.

**Per snapshot** (`src/usep/pipeline/`, module map in its README): normalize (one parser per source) -> redact secrets and personal data -> label (sensitivity 0 to 3, ACL state, owners-only) -> map through the application pack -> translate states through the project pack -> gate G1 -> write redacted evidence -> publish. Link rules then add `references` and `documents` edges with method, rule and confidence; their targets are published pending resolution.

**Delivery is at-least-once and unordered** (standard SQS). Snapshots, evidence and quarantine objects are keyed by checksum and written once; entity events carry an `idempotency_key`; consumers pick by `source_version`, not arrival order.

## S3 layout (one bucket per environment, `usep-<env>-data`)

| Prefix | Holds |
|---|---|
| `raw/<source>/<id>/<sha256>.json` | immutable source snapshots (unredacted; encryption by KMS) |
| `bus/<topic>/p<NNN>/<uuid7>.json` | events, partition = crc32(tenant:key) mod 16; `bus/_offsets/` holds consumer positions |
| `state/connectors/<source>.json` | sync cursor |
| `evidence/<system>/<object>/<id>/<sha256>.<labelhash>.json` | normalized, redacted text with provenance, labels, ACL, egress decision and the keys and URLs it cites. A changed ACL writes a new object |
| `quarantine/<system>/<id>/<sha256>.json` | reason code and field names, never content |

## Topics

`raw.<family>` (jira, gitlab, github, confluence, figma, servicenow, ado), `entity.<domain>` (business, architecture, product, security, operations, platform, testing), `evidence.<family>` (same families as raw), `tombstone.<family>` (written by the connector when reconciliation finds a deletion), `retraction` (the pipeline's re-announcement of it, for every consumer), `quarantine`, `ontology.release`. Events carry references, not payloads, and a `tenant_id`. Schemas are in `src/usep/pipeline/topics.py`.

## Configuration files (`config/`)

| File | Holds | Read by |
|---|---|---|
| `config/sources.yaml` | which sources are on, interval, scopes, first-backfill start, owner-stated ACL mappings (restrictive only). No secrets | connectors (Lambda and service), pipeline (ACL mappings) |
| `config/runtime/classification.yaml` | sensitivity rules | pipeline |
| `config/runtime/egress.yaml` | what may leave for an external model (decision D8) | pipeline, model gateway |
| `config/runtime/redaction.yaml` | extra redaction patterns; built-in ones cannot be switched off | pipeline |
| `config/runtime/resolution.yaml` | resolver thresholds (auto-link 0.92, review 0.75) | the resolver, when built |

Shipped values equal the built-in defaults, so nothing changes until an owner edits a file. A bad file stops the service (fail closed); `tests/test_template_matches_config.py` keeps the SAM schedules in step with `sources.yaml`. Secrets stay in the secrets manager.

## Quarantine reason codes

| Code | Meaning | Usual fix |
|---|---|---|
| `Q-UNMAPPED` | no mapping for this source object or type | add a mapping in the application pack |
| `Q-STATE` | a source state or code has no rule | add a row to the project pack's table |
| `Q-SCHEMA` | gate G1 failed (required attribute, vocabulary value, endpoint type) | read the reason, fix the mapping or source data |
| `Q-PARSE` | the snapshot is not the shape the parser expects (source schema drift) | fix the parser |

**Handoff to chunking and LLM teams:** read `evidence.<family>` events and the evidence objects they point at. Contract, labels, ACL handling and the egress rule: `docs/contracts/evidence.md`.

# Run and test

Use the project's virtual environment; the system Python has none of the packages.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -r services/connectors/requirements.txt

python -m pytest tests ontology/tests evals/tests -q      # run-time package, pipeline, ontology, evals
(cd services/connectors && python -m pytest -q)           # connectors (bare imports: run from this folder)
python ontology/tools/check_ontology.py
python evals/tools/check_golden.py

python scripts/demo_local.py --show     # whole flow on dummy data, no AWS (see scripts/sample_data/dummy.json)
python scripts/demo_local.py --only jira --out demo_out
```

The demo runs the real connector and pipeline code over an in-memory S3, with 18 made-up records across all seven sources. Each record states what it should do, including deliberate failures.

# Deploy (not yet validated)

```bash
scripts/build_lambda.sh        # builds build/connectors and build/pipeline
sam validate --lint --template platform-iac/lambda/template.yaml
sam deploy --template platform-iac/lambda/template.yaml --config-env dev \
  --parameter-overrides TenantId=<uuid> KmsKeyArn=<arn> OntologyPins=<pins> RepoHosts=<hosts>
```

`platform-iac/lambda/samconfig.toml` defines the stacks `usep-dev`, `usep-staging`, `usep-prod`. Names: bucket `usep-<env>-data` (global namespace; a taken name fails the deploy), functions `usep-<env>-connectors` and `usep-<env>-pipeline`, queues `usep-<env>-raw-events` and `usep-<env>-pipeline-dlq`. The template was written without `sam` or `cfn-lint` available. IAM is not least-privilege and the KMS key policy, Object Lock and retention are undecided.

# Configuration

Connectors (Lambda environment; list values are JSON, for example `["acme/pay"]`). Tokens come from the Secrets Manager secret named by `USEP_INGESTION_SECRETS_ARN` (JSON of `USEP_INGESTION_*` keys); an explicit environment variable wins.

| Variable | Meaning |
|---|---|
| `USEP_INGESTION_S3_BUCKET`, `USEP_INGESTION_TENANT_ID` | required in Lambda |
| `USEP_INGESTION_S3_REGION`, `_ENDPOINT_URL`, `_RAW_PREFIX`, `_CURSOR_PREFIX`, `_BUS_PREFIX`, `_BUS_PARTITIONS` | S3 settings (defaults `raw`, `state/connectors`, `bus`, 16) |
| `USEP_INGESTION_JIRA_` + `BASE_URL`, `EMAIL`, `API_TOKEN`, `JQL`, `PAGE_SIZE` | Jira |
| `USEP_INGESTION_GITLAB_` + `BASE_URL`, `PRIVATE_TOKEN`, `PROJECT_IDS`, `PAGE_SIZE` | GitLab |
| `USEP_INGESTION_GITHUB_` + `BASE_URL`, `WEB_URL`, `TOKEN`, `REPOS`, `PAGE_SIZE` | GitHub (Enterprise: `BASE_URL=https://<host>/api/v3`) |
| `USEP_INGESTION_CONFLUENCE_` + `BASE_URL`, `EMAIL`, `API_TOKEN`, `SPACE_KEYS`, `PAGE_SIZE` | Confluence |
| `USEP_INGESTION_FIGMA_` + `BASE_URL`, `ACCESS_TOKEN`, `FILE_KEYS` | Figma |
| `USEP_INGESTION_SERVICENOW_` + `INSTANCE_URL`, `USERNAME`, `PASSWORD`, `TABLES`, `PAGE_SIZE` | ServiceNow |
| `USEP_INGESTION_ADO_` + `ORGANIZATION_URL`, `PAT`, `PROJECTS`, `PAGE_SIZE` | Azure DevOps |

Pipeline Lambda:

| Variable | Meaning |
|---|---|
| `USEP_BUS_BUCKET` (required), `USEP_BUS_PREFIX`, `USEP_BUS_PARTITIONS`, `USEP_STORE_BUCKET` | bus and object store (store defaults to the bus bucket) |
| `USEP_ONTOLOGY_DIR`, `USEP_ONTOLOGY_PINS` | packaged ontology folder and comma separated `pack@version` pins |
| `USEP_ONTOLOGY_ALLOW_REFERENCE` | `true` to load `reference_only` packs. Needed today, because every pack is a placeholder |
| `USEP_ENTITY_ID_NAMESPACE` | UUID namespace for entity and edge ids (UUID v5). One value per deployment: changing it changes every entity id. Unset uses a development namespace |
| `USEP_TENANT_ID`, `USEP_ONTOLOGY_REFRESH_SECONDS` | enables switching on `ontology.release` events (checked at most every 60 s) |
| `USEP_CONSUMER_GROUP` | offset group for poll mode (default `c02-acquisition`) |
| `USEP_REPO_HOSTS` | hosts whose URLs count as repositories for `documents` edges (empty: rule off) |
| `USEP_JIRA_PROJECT_KEYS` | only these prefixes count as Jira keys (empty: a stoplist drops UTF-8, SHA-256 and similar) |

# Operations

- **Failed messages:** a message that fails five times lands in `usep-<env>-pipeline-dlq`. Nothing replays it yet; fix the cause, then redrive the queue by hand.
- **Quarantined records:** list `quarantine/` in the bucket or read the `quarantine` topic. Nothing consumes them yet (no steward review).
- **Replay:** invoke the pipeline Lambda with `{"poll": true}` after resetting a consumer's offsets (`S3EventBus.reset`). Handling is idempotent. Use either notifications or polling for normal operation, not both.
- **New ontology version:** ship the pack in the package, change `USEP_ONTOLOGY_PINS`, and publish an `ontology.release` event. A release naming a pack that is not in the package is refused and the current ontology stays (`ontology_error` in the result).
- **Adding a source:** see `src/usep/pipeline/README.md`.
