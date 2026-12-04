# USEP: Universal Semantic Engineering Platform

USEP is the Engineering Context Layer. It reads engineering work from source systems (Jira, Confluence, GitLab, GitHub, ServiceNow, Figma, and Azure DevOps when enabled), stores the raw content encrypted with provenance, and builds an ontology and knowledge graph from it. Later phases add retrieval over chunks and answers with cited sources.

This README is the reference for the repository: what is here, how it fits together, how to run and test each part, and the rules every change must follow. The detailed docs it links to remain the source for their own topics.

## Status

| Area | State |
|---|---|
| Phase 1 ingestion (connectors, scheduler, encrypted raw store, cursors, audit, admin console API) | Built and runnable in development |
| Admin console UI (`ui/`) | Built; runs against the real API or an in-browser mock |
| Knowledge graph view | Built on the console's graph endpoint |
| "Ask the agent" | Mock only. It answers a few fixed question types from the graph on screen. It is not a language model |
| Ontology (`ontology/`) and its loader and gate (`src/usep/ontology/`) | Built; checks run locally and in CI |
| Golden set (`evals/`) | Engineering draft, synthetic data (182 items, OI-49). Not pilot evidence |
| Observability (`src/usep/observability/`, `observability/`) | Built and tested locally; the production collector config has not been run against a real bucket |
| Infrastructure (`platform-iac/`), policies (`policies/`), harnesses, most services | Empty skeleton, planned for later sprints |

Phase 1 is ingestion only. There are no embeddings, chunking, vector storage, retrieval, LLM calls or RAG answering yet. The PoC is read-only: no action adapter is enabled, so nothing writes back to a source system.

Proposals in the ontology, the golden set and the freshness and fetch design are pending ARB or SME review (OI-49 and the open ADRs in `docs/claude-project/knowledge/`). Nothing in this repository is signed or published yet.

### Architecture components and sprints

The platform is planned as components C-01 to C-17 (HLD sections 4.4, 12.1 and 16). Only some are built. The mapping below is from the original plan.

| Component | Planned folder | Sprint | Language default (HLD 16) | Status in this repo |
|---|---|---|---|---|
| C-01 Source connectors | `services/connectors/` (one folder per source was planned: `git`, `jira`, `confluence`) | 3 | Python; Go or Java 21 allowed | Built as one service with a folder per source. Jira, Confluence, GitLab, GitHub, ServiceNow and Figma are built; Azure DevOps is built but has no sync route |
| C-02 Pipeline | `pipeline/` | 3 | Python | Empty |
| C-03 Event bus | provisioned from `platform-iac/` | 1 | | Logging publisher only; Kafka adapter pending (O-19) |
| C-04 Fabric writer and projectors | `fabric-writer/`, `projectors/` | 3 | Python | Empty |
| C-05 Stores | provisioned from `platform-iac/` | 1 | | Postgres in the connectors compose file; the observability stack is separate |
| C-08 Context engine | `context-engine/` | 4 | Python | Empty |
| C-09 Model gateway config | `model-gateway-config/` | 4 | Configuration for an open-source LLM gateway | Empty |
| C-10 Harness runtime | `harness-runtime/` | 5 | Python; Temporal workers | Empty |
| C-11 Action adapters | `action-adapters/` | 5 | Python | Empty (no action adapter enabled in the PoC) |
| C-12 API gateway and MCP | `gateway/`, `mcp-server/` | 5 | Python 3.12, FastAPI | Empty; the connectors service has no gateway in front of it yet |
| C-14 Identity | provisioned from `platform-iac/` | 1 | | Not built; the admin console uses one configured admin account |
| C-15 Evaluation | `evaluation/` | 6 | Python | Empty; the golden-set checker is in `evals/` |
| C-16 Audit | `audit/` | 6 | Python | Audit events are written by the connectors service (file, Postgres or S3 store) |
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

### Where other project material lives

Plans, status and evidence are kept in a `phases/` folder next to this repository, and reference material in a `knowledge/` folder. Neither is in this repository. The decisions register and the open items are copied into `docs/claude-project/knowledge/`.

## Repository layout

```
services/connectors/   FastAPI ingestion service: connectors, scheduler, sync, raw store, admin console API
src/usep/              Shared Python package: ingestion domain and ports, adapters, ontology loader and gate,
                       observability, core helpers
ui/                    Admin console (React 18, TypeScript, Vite, Cytoscape.js)
ontology/              World model as YAML and SHACL: core, packs, templates, checks and tests
evals/                 Golden set (draft), checker and tests; regression and red-team suites (later)
observability/         Collector configs, storage config, telemetry tools
platform-iac/          Local observability stack (and, later, Terraform, Argo CD and runbooks)
tests/                 Shared unit tests for src/usep (core, ingestion, observability) and their fakes
docs/                  ADR folder, integration plans, open decisions, observability doc, Claude project knowledge pack
policies/, harnesses/, services/* (others)   Placeholders for later sprints
```

Key documents:

- `services/connectors/README.md`: ingestion path, run instructions, development-only items.
- `ontology/README.md`: ontology structure, rules the checks enforce, how the code loads it.
- `ui/README.md`: console flow, showcase mode, UI commands.
- `evals/README.md`: golden set rules.
- `docs/observability-telemetry.md`: telemetry layout, local run, tests.
- `docs/ingestion-integration-plan.html`, `docs/ingestion-open-decisions.html`, `docs/ingestion-backend-demo.html`: plan, open decisions and demo for the ingestion layer.
- `docs/claude-project/`: project instructions, decisions register, architecture reference, development standards and open items.

## Ingestion service (`services/connectors/`)

### Sources

| Source | Module | How it is selected | Notes |
|---|---|---|---|
| Jira | `jira/` | project keys, and/or JQL queries | Descriptions converted from Atlassian Document Format (`adf.py`) |
| Confluence | `confluence/` | space keys | |
| GitLab | `gitlab/` | project ids or paths, or all member projects | Sign in with a token or SSH key |
| GitHub | `github/` | repositories, or all member repositories | Token or SSH key; GitHub Enterprise via base URL |
| ServiceNow | `servicenow/` | tables (for example `incident`, `change_request`), optional encoded query | One scope per table |
| Figma | `figma/` | file keys | Off until the DPIA is approved (`INGESTION_FIGMA_DPIA_APPROVED=true`, ADR-025, O-05) |
| Azure DevOps | `ado/` | project names | Registered when enabled in configuration; there is no dedicated `POST /sync/ado` route |
| Local git repository | `gitrepo/` | local path | Connector code exists; it is not registered in `container.py` |

Every connector follows the same contract (`common/connector_base.py`). A failure on one object is reported and does not fail the whole run. An exception from the scope listing fails only that scope.

### Ingestion path

`SyncService` runs each scope through the shared code in `src/usep`:

1. `CursorManager.start_batch` gives the resume point: the stored cursor minus an overlap window.
2. The connector fetches the scope from that point. Each HTTP call waits for a rate-limit token and retries on 429 and 5xx, honouring `Retry-After` (`common/client_base.py`, `src/usep/ingestion/runtime/`).
3. Each document is written by `RawPayloadWriter` with an envelope (`_usep`): object type, scope, checkpoint, source version, extraction time and access attributes. The writer:
   - scans for secrets and personal data, and quarantines a document on a hit;
   - skips content that has not changed;
   - encrypts each object with AES-256-GCM, using one data key per object;
   - stores it under `raw_data/<tenant>/<connector>/<activity>/<run>/<id>.json` (encrypted), with an index marker under `raw_data/<tenant>/_index/` so an unchanged object is skipped, on disk or in S3;
   - publishes a reference-only event that carries the source version, extraction time and access attributes.
   `acl_ref` is `owners-only` until a permission mapping exists (LLD 4.4).
4. The cursor moves only after the writes succeed. It never moves past an object whose write failed, so that object is fetched again next run.
5. Each run writes a hash-chained audit trail and one `run_snapshot` row with the configuration in effect, secrets left out.

### Storage and audit

- **Raw store**: `INGESTION_RAW_STORE=file` (default, under `output/`) or `s3`. Both use the same keys and the same encrypted bytes.
- **Database**: Postgres, through `db/` (`INGESTION_DATABASE_URL`). The service will not start if the database or the raw store cannot be used.
- **Audit**: `INGESTION_AUDIT_STORE` is `file` (default, JSON lines, hash-chained), `postgres` (the `audit_event` table, with UPDATE and DELETE blocked by a trigger) or `s3` (one object per event).
- **Readable output**: with `INGESTION_JSON_SINK_ENABLED=true`, each run writes `output/<source>/<run>.json` and a summary. These files are not encrypted; turn them off before real data.
- `tools/read_raw.py` lists raw objects and decrypts one with the key in `.env`.

### Scheduler

`scheduler.py` (APScheduler) runs one interval job per source and scope. The default interval is 60 minutes, set per source (`*_interval_minutes`) or per scope. Set `INGESTION_SCHEDULER_ENABLED=false` to run only on demand.

### HTTP API

Every route except `/health` needs `Authorization: Bearer <INGESTION_API_TOKEN>`.

| Method and path | Purpose |
|---|---|
| `GET /health` | Liveness |
| `GET /sources` | List sources and their state |
| `POST /sources/{source}/check` | Check one source's connection and scopes |
| `GET /sync/{source}/scopes` | List the scopes of a source |
| `POST /sync/{jira,confluence,gitlab,github,servicenow,figma}` | Run a sync for that source |
| `POST /sync/all` | Run a sync for every registered source |
| `GET /results/{source}` and `GET /results/{source}/{run_id}` | Run results |

### Admin console API

Mounted under the same app, for the UI (`console_api/`). Every path below is under `/api`. It has sessions with a TTL and a login throttle, and it uses the admin account set in `.env`.

| Method and path | Purpose |
|---|---|
| `POST /auth/login`, `POST /auth/logout` | Sign in and out |
| `GET /connector-defaults` | Defaults for each connector form |
| `POST /connectors/{source}/test` | Check a connection; only problems are shown |
| `POST /connectors/{source}/repositories` | List repositories the token can reach |
| `GET /configurations`, `POST /configurations` | List and create configurations |
| `GET /configurations/{id}` | One configuration |
| `POST /configurations/{id}/connectors` | Add connectors to an existing configuration |
| `GET /configurations/{id}/graph` | The knowledge graph for a configuration |

Security controls in the console and ingestion code:

- Private or internal source hosts are refused unless `INGESTION_ALLOW_PRIVATE_SOURCE_HOSTS=true` (`console_api/netguard.py`).
- SSH access to GitLab or GitHub needs known host keys (`INGESTION_SSH_KNOWN_HOSTS` or a file). Public github.com and gitlab.com keys are built in.
- Secret values are kept out of run snapshots, logs and responses.

### Configuration

All settings are environment variables with the `INGESTION_` prefix. `services/connectors/.env.example` lists every one with its meaning. The main groups are:

- **Required**: tenant id, development key-encryption key, API token, admin username and password.
- **Storage**: raw store (`file` or `s3`), S3 bucket and region, database URL, audit store.
- **Sources**: one `<SOURCE>_ENABLED` switch per source, plus that source's base URL, credentials and scopes. A selected source must be complete, or the service will not start.
- **Behaviour**: scheduler, readable JSON output, private host policy, SSH known hosts.

### Run it

```powershell
cd services\connectors
copy .env.example .env      # fill in the tenant id, key, API token and source values
docker compose up --build   # Postgres and the service on http://localhost:8000
```

```powershell
curl -X POST "http://localhost:8000/sync/jira" -H "Authorization: Bearer $env:INGESTION_API_TOKEN"
```

Development-only items, to replace before real data (decisions pending in `docs/ingestion-open-decisions.html`):

- Write-once protection depends on the bucket's own settings (versioning and Object Lock). The service only warns when they are missing.
- Key wrapping uses one local key (`src/usep/adapters/local_kek`). The HLD asks for Vault or KMS (O-04).
- Tokens are kept in `.env` for now. Vault references are open item O-18.
- `LogEventPublisher` only logs. The `raw.<family>` topic on Kafka needs its adapter and ADR-037 (O-19).

## Admin console (`ui/`)

React 18, TypeScript, Vite and Cytoscape.js. There is no UI framework or router dependency.

- **Configurations**: the admin signs in, then sets up one configuration with up to six connector tabs (Jira, Confluence, GitLab, GitHub, ServiceNow, Figma). No connector is mandatory; each has a "Use <connector>" switch, and at least one must be on. GitLab and GitHub let you pick repositories from a list the token can reach.
- **Connect and create**: checks each connection, creates the configuration and opens a processing page.
- **Add a connector** to a ready configuration: only the new connectors are read, and the graph is rebuilt.
- **Knowledge graph**: opens when processing is done. The graph grows with the connectors on.
- **Ask the agent**: a preview mock with a fixed set of question types. It cites the nodes it used.
- **Profile and sign-out** in the left panel.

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
| `ingestion/domain/` | Cursor, connector state, raw object, events, reconciliation, sensitive-data types |
| `ingestion/ports/` | Interfaces for audit, cursor store, event bus, key store, object store, quarantine, raw index, secrets |
| `ingestion/raw/` | Raw payload writer and AES-256-GCM crypto |
| `ingestion/cursor/` | Cursor manager and reconciliation |
| `ingestion/runtime/` | Backoff, HTTP, pagination, rate limiter, redaction, retry, observer |
| `ingestion/sensitive/` | Detector, patterns, settings guard |
| `ingestion/audit_chain.py` | Hash-chained audit events |
| `adapters/` | Vendor code behind ports: `local_files`, `local_kek`, `s3`, `vault` |
| `ontology/` | Bundle loader (fails closed) and gate G1 |
| `observability/` | Telemetry setup, logging, metrics, context, propagation, serverless flush |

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

Local run and checks are in `docs/observability-telemetry.md`. Open point: the production collector config hard-codes the bucket and region, and the production config is not yet tested against a real bucket.

## Checks

Run these before every push:

```powershell
python ontology\tools\check_ontology.py
python -m pytest ontology\tests -q
python evals\tools\check_golden.py
python -m pytest evals\tests -q
python -m pytest tests -q
cd services\connectors; python -m pytest -q
cd ..\..\ui; npm test; npm run build
```

Python 3.12 is required (`requires-python` in `pyproject.toml`). Install dev dependencies with `pip install -r requirements-dev.txt`; the connectors service also has `services/connectors/requirements.txt` and `requirements-dev.txt`.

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
- Never request, store, process or display SSN, Aadhaar, PAN, passport numbers, driver's license numbers, credit card numbers or patient records.
- Prompts and completions are stored in the evidence store and referenced by ID, never in general logs.
- Vendors sit behind ports. Do not add LangGraph, Graphify, JEV, a new database, a new bus or a new model vendor until its ADR is accepted.
- Technology follows the reference profile (HLD 16, Table 34). Python 3.12 and FastAPI are the default for services. Other languages need an ADR.
- Every story cites its component, source section, ADR and test. Every delivered piece gets a build record (`docs/claude-project/templates/`).

## Open items to watch

| Item | What it is |
|---|---|
| O-04 | Vault or KMS for key wrapping (today: one local development key) |
| O-05 | DPIA sign-off before Figma can be enabled |
| O-14 | Whether the HLD and LLD are binding |
| O-18 | Vault references for source tokens (today: `.env`) |
| O-19 | Kafka adapter and ADR-037 for the `raw.<family>` topic |
| O-49 | ARB or SME review of the ontology and golden-set proposals |
| OI-63 | Scope values in `systems.yml` are not read at run time yet |
| OI-95 | Serverless telemetry (`serverless.py`) has no caller yet |

Full list: `docs/claude-project/knowledge/07-open-items.md`.

## Known gaps

- The "Ask the agent" page is a mock.
- Azure DevOps has no dedicated sync route, and the local git connector is not registered in the container.
- The production observability config is not run against a real bucket, and the bucket and region are hard-coded there.
- Raw-object write-once protection depends on bucket settings the service cannot enforce.
- The on-disk JSON output is unencrypted and must be disabled before real data.
