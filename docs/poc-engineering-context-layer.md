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
