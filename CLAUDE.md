# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Python 3.12 is required. Set up once from the repo root (Windows paths shown; use `.venv/bin` on POSIX):

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev,crypto,s3]"
.venv\Scripts\pip install -r services\connectors\requirements-dev.txt   # connector service deps and tests
.venv\Scripts\pip install -r requirements-dev.txt                       # ontology checks
```

The `usep` package (`src/usep`) must be installed (editable is fine). The connector service also imports `usep.ingestion` from its own folder (see Architecture), so run its commands from `services/connectors`. The Dockerfile copies `src` and `services/connectors` from the repo root.

**Tests**

```powershell
python -m pytest tests -q                                             # root tests: src/usep core and observability (pythonpath includes "." and "services/connectors")
python -m pytest tests/unit/core/test_config.py::<name> -q            # one root test
cd services\connectors; python -m pytest -q                           # connector service, incl. the ingestion unit tests
cd services\connectors; python -m pytest tests\unit\ingestion\test_raw_writer.py::<name> -q   # one ingestion test
cd services\connectors; python -m pytest tests\test_sync_service.py::<name> -q                 # one service test
```

Integration tests need a real Postgres and are skipped without `USEP_TEST_DATABASE_URL`:

```bash
cd services/connectors
USEP_TEST_DATABASE_URL=postgresql+asyncpg://usep:usep@localhost:55432/usep_check pytest tests/integration
```

**Lint, types, layering**

```powershell
ruff check src tests                 # rules: E, F, I, UP, B, SIM, ASYNC; line length 110; src/usep/ontology excluded
mypy                                 # strict overrides: usep.core, usep.sensitive, and usep.ingestion.{domain,ports,runtime}, which now live in services/connectors (see Known stale config)
lint-imports                         # contracts: usep.ingestion.* modules are stale, same caveat
```

**Ontology and golden set** (separate checks, run before a push)

```powershell
python ontology\tools\check_ontology.py
python -m pytest ontology\tests -q
python evals\tools\check_golden.py
python -m pytest evals\tests -q
```

**Run the ingestion service**

```powershell
cd services\connectors
copy .env.example .env                                    # tenant id, DEV KEK, API token, admin login, source values
uvicorn main:app --port 8000 --env-file .env              # --env-file is required: plain uvicorn does not read .env
docker compose up --build                                 # Postgres (db-init runs db/init/*.sql) and the service on :8000
docker compose -f docker-compose.yml -f docker-compose.s3.yml up --build   # adds a local S3 mock (Adobe S3Mock) for the s3 raw store
```

Telemetry is off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set. The local observability stack is `docker compose -f platform-iac/profiles/observability-local/docker-compose.yml up -d`.

**Admin console UI** (`ui/`, React + Vite)

```powershell
cd ui
npm install
npm run dev      # real API via proxy to http://localhost:8000
npm run demo     # in-browser mock with synthetic data, login admin / admin
npm test
npm run build    # tsc --noEmit, then vite build
```

Vitest tests are `*.test.ts(x)` beside their sources.

## Architecture

### Where the code lives

- `src/usep/` is the shared, vendor-free core: `core` (config, errors, ids, models), `adapters` (`local_files`, `local_kek`, `s3`, `vault`), `ontology` (bundle loader and gate G1), `observability` (telemetry, redaction, metrics) and `sensitive` (the detector and patterns used by the ingestion writer, the normalize step and telemetry redaction). It has no `ingestion` package any more.
- `services/connectors/usep/ingestion/` is the ingestion package (domain, ports, runtime, raw, cursor, sensitive, normalize, audit chain). It moved here with the Postgres data-model work (PR #10). Its tests are in `services/connectors/tests/unit/ingestion/`.
- `services/connectors/` is the FastAPI service. Its folders (`api`, `common`, `console_api`, `db`, `jira`, `github`, `usep`, ...) are top-level packages, imported without a `services.connectors.` prefix, so commands run from inside `services/connectors`.

### Startup wiring

`main.py:create_app()` loads secrets from Infisical if configured (`common/infisical.py` fills `USEP_INGESTION_*` from the vault), reads `Settings` (`config.py`), configures logging, starts telemetry when `OTEL_EXPORTER_OTLP_ENDPOINT` is set, and builds `Container(settings)` (`container.py`). The container picks adapters from settings: raw store `file`, `postgres` or `s3`; audit store `file`, `postgres` or `s3`; the KEK; the database. It builds one connector per enabled source, the `SyncService` factory and the scheduler. The lifespan hook sets `app.state`, starts the schedulers and shuts them down.

Settings: `Settings` uses prefix `USEP_INGESTION_`. Each source has its own `_Source` subclass with prefix `USEP_INGESTION_<SOURCE>_`, and `SchedulerSettings` uses `USEP_INGESTION_SCHEDULER_`. A selected source must be complete or the service will not start.

Routers:

- `api/routes`, token-protected with `Authorization: Bearer`: `GET /health` (open), `POST /sync/all`, `GET /sync/{source}/scopes`, `POST /sync/{source}`, `GET /results/{source}` and `/results/{source}/{run_id}`, `GET /sources`, `POST /sources/{source}/check`.
- `api/routes/webhooks.py`: `POST /webhooks/gitlab`, authorised by the `X-Gitlab-Token` secret, not the bearer token. With no secret configured it answers 503.
- `console_api/routes.py`, session-protected, under `/api`: auth, configurations (create, get, add connectors, Refetch per connector), connector test and repository listing, graph, `GET`/`PUT /settings/scheduler`, and read-only `GET /data/connectors`, `/data/activities`, `/data/audit`.

### The sync path

`SyncService.sync_source` (`sync_service.py`) runs each scope through `_sync_scope` and `_land_raw`:

1. `CursorManager.start_batch` gives the resume point: the stored cursor minus an overlap window. Cursors are per scope (`<source>:<scope>:live`), and per configuration in the console.
2. The connector's `fetch_scope` returns a `ScopeFetch` with `SourceDocument`s and per-object `ObjectError`s. A bad object is reported; only an unreadable scope raises (`common/connector_base.py`).
3. `RawPayloadWriter` (`usep/ingestion/raw/writer.py`) handles each document. It scans for secrets and personal data:
   - a **secret** hit is stored encrypted, not quarantined, and audited as `object.secret_detected`; the normalize step masks it later;
   - **restricted personal data** (card numbers, Aadhaar, PAN, SSN) is quarantined.
   Unchanged content is skipped. The rest is encrypted with AES-256-GCM, with one data key per object, written through the object store and recorded in the raw index. A reference-only event is emitted.
4. The cursor advances only after the writes succeed, and never past an object whose write failed.
5. After a successful run, the **normalize** step (`normalize_job.py`) decrypts each object, masks secrets and identifiers, applies a sensitivity label, writes the result under `normalized/<normalize_id>/` with the same encryption, and records one `normalize` row whose hash covers the sorted file hashes.
6. Each run is audited, and the console also writes its rows to the Postgres data model (see below).

Each source folder follows one shape: `client.py` (HTTP through the shared `ClientRuntime`, with rate limiting, retry and `Retry-After`), `connector.py` (scope listing and fetch, normalising into a `SourceDocument` subclass in `common/source_document.py`), and `models.py`. Sources are Jira, Confluence, GitLab, GitHub, ServiceNow and Figma, plus Azure DevOps (`ado/`) and a local git connector (`gitrepo/`).

### Data model and raw storage

- `db/init/*.sql` defines the platform schema (connector, connector_activity, configuration, schedule, audit_log, normalize, users, groups, and lookup tables). `db-init` runs every script at each start, so each statement must be safe to repeat. `000_legacy_renames.sql` migrates older databases.
- `db/connector_registry.py` maps the console's sources to those tables: a connector row, a configuration row, an activity row per sync, a schedule row (full or delta) and an audit row. It does nothing unless the database is Postgres.
- Raw objects are stored under `raw_data/<connector_id>/<activity_id>/` as the same ciphertext. The raw store is `file`, `postgres` (the `raw_blob` table) or `s3`.

### Admin console

`console_api/` backs the UI.

- `processor.py` runs a configuration's connectors through `SyncService.sync_source`.
- `secrets_store.py` holds typed credentials in memory by default. With Infisical configured they are stored there, one secret per configuration and source.
- `scheduling.py` (`ConsoleScheduler`) runs the Settings page's cron schedule. Each job is a Refetch of one connector for every ready configuration that uses it. `scheduler_store.py` keeps those choices in Postgres.
- `scheduler.py` (`IngestionScheduler`) runs the sources in `.env` on the static `SchedulerSettings`.
- `netguard.py` refuses private hosts unless allowed. `graph.py` builds the knowledge graph from stored documents. `auth.py` has sessions and a login throttle.

The UI's API layer is `ui/src/shared/api/`; `mock.ts` is the in-browser stand-in for `npm run demo`. The sidebar has Configurations, Knowledge graphs, Ask the agent, Activity (the data-model tables) and Settings (the scheduler).

### Ontology and evals

`ontology/` is data read at run time. `usep.ontology.bundle` loads the core and pinned packs and fails closed on any inconsistency. `ontology/tools/check_ontology.py` is the pack CI that enforces additive-only packs and policies that only tighten. `evals/` holds the draft golden set and its checker; nothing in the runtime reads it yet.

## Conventions that are not obvious from the code

- The ontology is out of scope for code changes in this phase: `src/usep/ontology` is excluded from ruff, and `ontology/` should not be edited as part of ingestion work.
- Domain and port code must not import vendor SDKs or `usep.adapters`. The contract that enforces this still names `usep.ingestion.*` modules that now live in `services/connectors/usep`, so it does not check that code until it is updated.
- Keep sensitive data out of logs, run snapshots and responses. Secrets are stored encrypted and masked, not quarantined; restricted personal data is quarantined. The telemetry redaction filter is the last line of defence.
- Figma stays disabled until `USEP_INGESTION_FIGMA_DPIA_APPROVED=true` (ADR-025, O-05).
- Development-only pieces to replace before real data: the local key-encryption key (`usep.adapters.local_kek`, O-04), tokens in `.env` (O-18), the Kafka publisher (O-19, log-only), the unencrypted JSON output under `output/`, and Jira attachments saved under `output/binaries` without scanning. The Postgres tables have no migration tool beyond the init scripts.
- The console schedulers run in-process: run one service instance, or every job fires once per instance.
- The `gitlab/` folder shadows the `python-gitlab` package. Do not add `python-gitlab` or `GitPython` to the connector service.
- Infisical is in use without an ADR in `docs/adr/` yet. The rule for new vendors (below) applies to any further vendor.
- Do not add a database, bus, model vendor or framework (for example LangGraph) without an accepted ADR (`docs/adr/`, `docs/claude-project/knowledge/02-decisions-register.md`).
- Files use LF line endings (`.gitattributes`).

## Known stale config

These do not match the code after PR #10 and PR #11 and should be fixed in one change. Root `pyproject.toml` still names `usep.ingestion.domain`, `runtime`, `cursor`, `raw`, `ports` and `pipeline` in the coverage source (`fail_under = 85`), the mypy strict overrides and the import-linter contracts. The `sensitive` entries already point at `usep.sensitive`. `services/connectors/README.md` still says webhooks and normalization are not built, and it describes the old `src/usep` layout.

Commit and branch rules, the open items and the component plan are in `README.md`.
