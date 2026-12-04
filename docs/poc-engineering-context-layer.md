# Engineering Context Layer PoC: retrieval, prompts, answers, chunking, embeddings, gateway

Scope: only the parts assigned to Saurav in the task sheet. Connectors, scheduling, cursors, raw landing, the storage
schema, the audit writer and credential handling belong to other owners and are not in this branch; the code consumes
them through interfaces (see `docs/poc-handoff-interfaces.md`).

## What is here

| Task sheet row | Where |
|---|---|
| LLM port, embedding port | `src/usep/ports/models.py` |
| Claude adapter; Bedrock adapter (ADR-022) | `services/context-engine/context_engine/adapters/anthropic`, `.../bedrock` |
| Embedding adapter and profile | `src/usep/adapters/openai` (default: `text-embedding-3-small`, 512), `src/usep/adapters/voyage`, `src/usep/embeddings.py` |
| Sensitive-data filter | `src/usep/pii.py` (free-text fields of payloads, and chunk text) |
| Chunker: heading-based text, hunk-based diffs, symbol-based code (one chunk per definition, short neighbours packed, fixed windows when there is no parse) | `services/pipeline/pipeline/domain/chunking.py`, `src/usep/chunk.py` |
| Code parser: tree-sitter definitions with line ranges, constants and imports for 7 languages, plus dependency manifests (`pipeline/domain/manifests.py`) (Python, JavaScript, TypeScript, Java, Go, C#, Kotlin) | `services/pipeline/pipeline/adapters/treesitter`, `src/usep/code_model.py`, `src/usep/code_terms.py` |
| Embedding worker | `services/pipeline/pipeline/service.py` (`embed_pending`) |
| Retrieval (hybrid: semantic, keyword, code lane, with caller-supplied source, repo and story filters), prompt assembly, answer generation, citation validator, claim judge | `services/context-engine/context_engine/` |
| Admin login, Ask page, app shell (partial) | `services/gateway/gateway/` |
| Normalizer and raw-object worker (SQS Lambda) | `services/pipeline/pipeline/domain/normalizer.py`, `.../raw_event.py`, `.../adapters/sqs_lambda` |
| Attachment processor | `services/pipeline/pipeline/domain/attachments.py` |
| Review-event capture | `services/pipeline/pipeline/domain/review_events.py` |
| Link resolver, claim extractor, conformance checker (owner to confirm: the ownership document names Prasanth) | `services/pipeline/pipeline/domain/links.py`, `.../claims.py`, `.../conformance.py` |

Not built (assigned to Saurav, still to do): other model adapters, gateway configuration, LLM and embedding cost
tracking, and the Intake, Metrics, Context explorer and Conflicts tabs. The Runs and Trace sections were removed from the page
because their endpoints belong to the connector and audit owners.

## Agreed flow (team whiteboard)

The team's whiteboard is the reference flow.

Ingest:

1. Sources (ADO, GitLab and GitHub, Jira, Confluence, Figma, ServiceNow) are read by the connectors.
2. The raw object goes to S3 at `/raw-data/<cn>/<date>`.
3. It is normalised, classified and redacted, and written to S3 at `/normalised-data/<cn>/<date>`.
4. SQS hands it to Lambda workers, and the flow splits in two:
   - **Chunking:** one unit per story, doc or code block. Then a vector embedding (OpenAI `text-embedding-3-small`,
     512) and keyword terms. The pgvector row carries the entity IDs, the chunk ID and an evidence pointer to the
     chunk text in S3 at `/chunks/<cn>/<date>/<chunk-id>`.
   - **Ontology:** the core ontology (service, API, requirement, policy) and relationships. These go to Postgres
     (entity, tenant and relation IDs) and Neo4j, which feed the knowledge graph UI.

Ask:

1. A question passes evals and checks.
2. Vector and keyword (BM25) search runs on pgvector.
3. Chunk text is read from S3, and facts from Postgres and Neo4j.
4. The gateway builds a query of context and knowledge.
5. The LLM answers, and the output goes back to the user. The query is logged to S3.

Notes on the board:

- S3 is the data store; data is fetched through Postgres.
- Observability is in each module.

Open items on the board:

- Ontology (AI implementation or S3 storage)
- Evals and guardrails at run time
- Context draft
- Caching
- Audit class

Where the code on this branch differs:

- **Normalise runs inside the Lambda.** `process_raw_event` reads the raw object, then normalises and redacts in memory.
  SQS carries a reference to the raw object, and nothing writes a normalised bucket. If normalising moves before the
  queue, someone must own the writer of that bucket.
- **Raw keys have a tenant and a content hash, not a date.** The built key is
  `raw/{tenant}/{source}/{scope}/{object_type}/{object_id}/{content_hash}.json`. The board's paths have no tenant, and
  a date in the key would store the same object again on each day it is fetched. The chunk text key belongs to the
  text store owner; the test fake uses `evidence/<tenant>/<chunk id>`.
- **One story, doc or code block is split further.** It becomes several chunks: Jira sections and comments, document
  headings, and one chunk per code definition. A long page as one chunk can exceed the embedding model's input limit.
- **Retrieval has four lanes.** Code and entity lanes run beside vector and keyword, merged by reciprocal rank fusion.
  Keyword search is Postgres full text today. BM25 (`pg_textsearch`) is chosen but needs PostgreSQL 17 or newer.
- **Facts are read through the entity lane only.** It uses the entity directory port; there is no direct read of Neo4j
  or Postgres facts at ask time.
- **The answer is checked.** After the LLM, the citation validator and the claim judge drop unsupported claims, and
  the engine refuses when none remain.
- **Evals and checks today** are the 4,000-character limit and the sensitive-data filter on the question.
- **Not built:** the S3 query log (each step writes audit events instead) and a ServiceNow connector.

## Layout

```
src/usep/                          shared package (other teams also keep code here, for example ontology/)
  ids.py pii.py chunk.py code_terms.py embeddings.py          mine
  ports/models.py, ports/audit.py                             interfaces
  adapters/openai/                                            embedding adapter (default)
  adapters/voyage/                                            embedding adapter (alternative)
services/pipeline/pipeline/        processing stages: domain/ (chunking, item), adapters/ (beautifulsoup, treesitter), service.py, ports.py
services/context-engine/context_engine/   domain/ (retrieval, answer, validator), adapters/ (anthropic, bedrock), service.py, ports.py
services/gateway/gateway/          api.py (composition root), settings.py, ports.py, ui/
tests/                             conftest.py sets the import paths; no database is needed
```

`tests/test_architecture.py` enforces: code outside `adapters/` imports no vendor SDK and no adapter; each adapter is its
own package; a service imports only `usep` and itself; `usep` imports no service; only the gateway wires everything.

## Run the tests

From the repository root, in a Python 3.12 or newer virtual environment:

```
pip install -r requirements-poc-dev.txt
python -m pytest tests -q --ignore=tests/unit
```

All tests use fakes. No database, network or API key is needed. `tests/unit` belongs to another team on `main` and
needs packages these requirements do not install, so it is left out.

## Known gaps

- No real service has been called: Anthropic, Bedrock, OpenAI and Voyage are tested only against fakes or botocore's service model.
- `create_app` has no default stores: another owner supplies the user store, the search store and the audit writer.
- The package names inside each service folder (`pipeline`, `context_engine`, `gateway`) are a proposal, because service
  folder names contain hyphens.
- `tests/conftest.py` also exists on the remote branch `ontology-ui-graphify`; the two will need merging.
- Embeddings go to OpenAI (`text-embedding-3-small`, 512 dimensions) over the internet (ADR-024 is proposed); there is no evidence store, Vault reference or key
  catalogue (`config/defaults.yaml` does not exist yet).
