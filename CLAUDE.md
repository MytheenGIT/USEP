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

The `usep` package (`src/usep`) must be installed (editable is fine) for the connector service to import it. The Dockerfile does the same from the repo root.

**Tests**

```powershell
python -m pytest tests -q                                    # shared package (root pyproject: testpaths, pythonpath ".")
python -m pytest tests/unit/ingestion/test_raw_writer.py::<name> -q   # one test
cd services\connectors; python -m pytest -q                  # connector service (its own pytest config)
cd services\connectors; python -m pytest tests\test_sync_service.py::<name> -q
python -m pytest tests --cov                                 # coverage; fail_under = 85 for usep.ingestion.{domain,runtime,sensitive,cursor,raw}
```

Integration tests need a real Postgres and are skipped without it:

```bash
cd services/connectors
USEP_TEST_DATABASE_URL=postgresql+asyncpg://usep:usep@localhost:55432/usep_check pytest tests/integration
```

**Lint, types, layering**

```powershell
ruff check src tests                 # rules: E, F, I, UP, B, SIM, ASYNC; line length 110; src/usep/ontology excluded
mypy                                 # strict for usep.core, usep.ingestion.{domain,ports,runtime,sensitive}; configured in pyproject
lint-imports                         # import-linter contract: domain/ports/runtime/sensitive/cursor/raw must not import usep.adapters or vendor SDKs
```

**Ontology and golden set** (separate checks, run in CI-style before a push)

```powershell
python ontology\tools\check_ontology.py
python -m pytest ontology\tests -q
python evals\tools\check_golden.py
python -m pytest evals\tests -q
```

**Run the ingestion service**

```powershell
cd services\connectors
copy .env.example .env               # fill in tenant id, DEV KEK, API token, admin login, source values
uvicorn main:app --port 8000
docker compose up --build            # Postgres + service on :8000 (services/connectors/docker-compose.yml)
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

The repo has two Python packages that depend on each other one way:

- `src/usep/` is the shared, vendor-free core. Ports (`usep.ingestion.ports`) define interfaces; domain and runtime code depend only on those. Vendor code lives in `usep.adapters.{local_files,s3,local_kek,vault}`. `usep.ontology` loads the ontology folder and runs gate G1. `usep.observability` holds telemetry setup, redaction and metrics.
- `services/connectors/` is the FastAPI service. Its modules (`api`, `common`, `console_api`, `db`, `jira`, `github`, ...) are top-level packages imported without a `services.connectors.` prefix, so every command runs from inside `services/connectors`.

### Startup wiring

`main.py:create_app()` reads `Settings` (`config.py`), configures logging, optionally starts telemetry, and builds `Container(settings)` (`container.py`). The container chooses adapters from settings (raw store `file` or `s3`, audit store `file`/`postgres`/`s3`, KEK, database), builds one connector per enabled source, and creates the `SyncService` factory. The lifespan hook puts the services on `app.state`, starts the scheduler, and cleans up on shutdown. Two routers are mounted: `api/routes` (token-protected sync, results and sources endpoints) and `console_api/routes.py` (session-protected, under `/api`).

### The sync path

`SyncService.sync_source` (`sync_service.py`) runs each scope through `_sync_scope`:

1. `CursorManager.start_batch` gives the resume point (stored cursor minus an overlap window).
2. The connector's `fetch_scope` returns a `ScopeFetch` of `SourceDocument`s and per-object `ObjectError`s. Connectors (`common/connector_base.py`) report one bad object as an error and raise only when the scope itself cannot be read.
3. `_land_raw` hands each document to `RawPayloadWriter` (`usep/ingestion/raw/writer.py`). The writer scans for secrets and personal data (quarantine on a hit), skips unchanged content, encrypts with AES-256-GCM, writes through the object store, records the key in the raw index, and emits a reference-only event.
4. The cursor advances only after the writes succeed, and never past an object whose write failed. Every run writes audit events and one run record with the configuration in effect (secrets removed).

Each source folder follows the same shape: `client.py` (HTTP with the shared `ClientRuntime`: rate limiting, retry with back-off and `Retry-After`), `connector.py` (scope listing and fetch, normalising into a `SourceDocument` subclass in `common/source_document.py`), and `models.py` (typed API payloads). The scheduler (`scheduler.py`, APScheduler) runs one interval job per source and scope and calls `SyncService.sync_source`.

### Admin console

`console_api/` backs the UI. `store.py` and `repositories.py` hold configurations, `processor.py` runs a configuration's connectors through the same sync path, `secrets_store.py` keeps tokens out of responses, `netguard.py` refuses private hosts unless allowed, `graph.py` builds the knowledge graph from the stored documents, and `auth.py` has sessions and the login throttle. The UI's API layer is `ui/src/shared/api/`; `mock.ts` is the in-browser stand-in used by `npm run demo`.

### Ontology and evals

`ontology/` is data read at run time. `usep.ontology.bundle` loads the core and pinned packs and fails closed on any inconsistency. `ontology/tools/check_ontology.py` is the pack CI that enforces additive-only packs and policies that only tighten. `evals/` holds the draft golden set and its checker; nothing in the runtime reads it yet.

## Conventions that are not obvious from the code

- The ontology is out of scope for code changes in this phase: `src/usep/ontology` is excluded from ruff, and `ontology/` should not be edited as part of ingestion work.
- Domain and port code must not import vendor SDKs or `usep.adapters`. `lint-imports` enforces this.
- Keep sensitive data out of logs, run snapshots and responses. The telemetry redaction filter is the last line of defence, not the first.
- Figma stays disabled until `USEP_INGESTION_FIGMA_DPIA_APPROVED=true` (ADR-025, O-05).
- Development-only pieces that must be replaced before real data: the local key-encryption key (`usep.adapters.local_kek`, O-04), tokens in `.env` (O-18), the Kafka publisher (O-19, currently log-only), and the JSON output under `output/` (unencrypted).
- Do not add a database, bus, model vendor or framework (for example LangGraph) without an accepted ADR (`docs/adr/`, `docs/claude-project/knowledge/02-decisions-register.md`).
- Files use LF line endings (`.gitattributes`).
- Commit and branch rules, the full list of open items and the component plan are in `README.md`.
