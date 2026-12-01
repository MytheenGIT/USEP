# Handoff: what the context-engine, pipeline and gateway code needs from other owners

This branch holds only the parts assigned to Saurav in the task sheet. Everything below is owned by someone else and is
represented here as an interface (a Python `Protocol`), a fake in the tests, and, for retrieval, reference text.
Nothing here implements another owner's component.

## 1. Interfaces my code consumes

| Interface (file) | Methods | Owner (task sheet) | Used by |
|---|---|---|---|
| `AuditWriter` (`src/usep/ports/audit.py`) | `record(trace_id, actor, action, object_type, object_id, **fields)` | Akhil (audit logs, logging) | all three services |
| `DataProtectionAlerts` (`src/usep/ports/alerts.py`), optional, one per tenant (`alert_factory(tenant_id)`) | `alert(trace_id, where, counts)`: called when the filter redacted something in a raw object (`where` is its object key) or in a question (`where` is `"question"`). `counts` is by kind and never holds a value; `card_number`, `ssn`, `pan` and `aadhaar` are personal data, any other kind is a secret. Raising fails the call: the raw-object message is retried, the question is refused. | Akhil (audit logs, logging); who receives the alert is open | pipeline (`process_raw_event`), context engine (`_answer`) |
| `SearchStore` (`services/context-engine/context_engine/ports.py`) | `semantic_ids`, `keyword_ids`, `code_ids`, `chunks_by_id`, `store_prompt`, `log_query`, `commit`, `close` | Mytheen (PostgreSQL schema, vector index) | context engine |
| `EmbeddingStore` (`services/pipeline/pipeline/ports.py`) | `pending_chunks` (returns `chunk_id, context, evidence_ref`), `store_embeddings`, `commit`, `close` | Mytheen (PostgreSQL schema, vector index) | embedding worker |
| `EntityDirectory` (`src/usep/ports/entities.py`) | `version`, `entities_for(source_type, parent_entity_id)`, `resolve(text)`, `neighbours(entity_ids, hops)` | Entity and link resolver and ontology registry (owner disputed; see section 5) | pipeline (`tag_entities`), context engine (entity lane) |
| `ChunkTextStore` (`src/usep/ports/evidence.py`) | `write(chunks) -> {chunk_id: evidence_ref}`, `read(refs) -> {ref: text}` | Storage owner (S3 evidence store); format open, see section 5 | pipeline (write, embedding worker), context engine (read) |
| `UserStore` (`services/gateway/gateway/ports.py`) | `user_by_username`, `close` | Mytheen (PostgreSQL schema) | gateway login |

How the owners plug in: pass their implementation to `create_app(...)` (gateway), `EngineDeps(...)` and `PipelineDeps(...)`.
Each instance is bound to one tenant; tenant IDs are UUID v7 and are checked at login.

**Audit events.** Each event must carry trace ID, actor, action, component, tenant ID, timestamp and version (standards,
section 5). My code passes trace ID, actor, action, object type and ID, and the component and tenant through the factory
`audit_factory(component, tenant_id)`; the writer adds timestamp (UTC, milliseconds, ending in `Z`) and version.
Events emitted: `login`, `login_failed` (a wrong password for a known user; an unknown user name has no tenant, so none),
`logout`, `question_asked`, `pii_filtered`, `model_called` (embedding query, embedding batch, answer,
judge), `retrieved`, `prompt_built`, `validated`, `refused`.

**What the storage owner must know (changed after the audit of this branch).**
- **Connections:** the context engine opens a search store only for short pieces of work (the final chunk lookup, the stored
  prompt, the query log) and closes it each time; it never holds one across a model call. The three or four search lanes
  each open their own. Expect up to 5 short-lived connections per question, so the factory should hand out pooled
  connections, and `close()` must return a connection to the pool.
- **`store_prompt(trace_id, prompt_hash, prompt_text, readers)`:** `readers` are the principals who may see every chunk in the
  prompt (the intersection of the chunks' access lists). Only they, and audit administrators, may read the stored prompt back;
  an empty list means audit administrators only. The prompt holds chunk text, so it needs the same protection.
- **`pending_chunks(profile, limit, exclude)`:** `exclude` is a list of chunk IDs to leave out (see the query in section 4).
- **Embedding errors:** an adapter raises `EmbeddingInputError` only when the service rejects the input itself (HTTP 400, 413
  or 422 for OpenAI and Voyage). The worker then sets that chunk aside, audits `embedding_skipped` (with its length, never its text)
  and carries on. A busy or unreachable service raises its own error and the run stops, so no good chunk is skipped.
- **Failures in a question:** a failing search, embedding, model or text-store call ends the question with a `refused` audit
  event (`reason: service error`, `error: <exception type>`) and the gateway answers HTTP 503.

## 2. Input to the processing stages

`process_item(item, source, object_key, deps)` takes a `SourceItem(source, object_type, object_id, payload)` and returns
chunks plus redaction counts. It does not fetch, land or store anything. The payload shapes it expects:

| Source | `payload` fields used |
|---|---|
| jira (`issue`) | `key`, `fields.summary`, `fields.description` (Atlassian document format), `fields.comment.comments[].body`; for the facts line, if present: `fields.issuetype.name`, `.status.name`, `.priority.name`, `.labels`, `.components[].name`, `.fixVersions[].name` (the connector must request these fields) |
| confluence (`page`) | `id`, `title`, `version.number`, `body.storage.value` (HTML) |
| gitlab (`merge_request`, `commit`) | `iid` or `id`, `title`, `description` or `message`, `short_id`, `changes[].new_path` and `.diff`, optional `files{path: full text}` |
| gitlab (`file`) | `web_url`, `path`, `ref`, `text` |
| figma (`file`) | `pages[].children[]` frames with text layers |

The connectors service has its own `SourceDocument` model (different field names, no tenant). A thin adapter between the
two is needed; it is not written here because it sits between two owners.

**Chunk text is in S3, not in Postgres** (architecture flow, section D). After `process_item`, call
`write_chunk_text(chunks, tenant_id, trace_id, deps)`: it writes the redacted text through `ChunkTextStore`, sets each
chunk's `evidence_ref` and audits `evidence_written`; it fails closed (no store, or a missing reference, raises). Then store
the chunk's **metadata row** (everything except `text`) with the `evidence_ref`. Order matters: text first, row second, so a row
never points at missing text. The embedding worker and the context engine read the text back through the same port.

**Writing chunks.** Whoever stores the chunks (`usep.chunk.Chunk`) should replace an item's older chunks when it changes
(same tenant, config and `parent_entity_id`, new chunk IDs); embeddings are deleted with their source entity
(standards, section 5), which a foreign key with `on delete cascade` from the embedding table to the chunk table gives.
Chunk IDs are deterministic (a UUID v5 of object key, position and content hash), so re-inserting the same chunk is a no-op.

**Jira and Confluence chunk rules (chunker 2.5.1).** Jira: one chunk for summary, a facts line (type, status, priority,
labels, components, fix versions; no people) and the description before the criteria; one for the acceptance-criteria
block, which starts at the first block that mentions "acceptance criteria" and, when that block is a heading, runs to the
next heading of the same or a higher level (so scenario sub-headings stay with it), or, when it is a paragraph, to the
next heading of any level; one for what follows it;
one per comment. The description text keeps code blocks, line breaks, table rows (one line per row, cells joined by
" | ") and links to other issues or pages (as URLs, which the link resolver can use) and leaves out @mentions (they hold
names). A description that is plain text, not ADF, is split the same way, with `h1.` to `h6.` lines as headings (`#` is
a numbered list item there, not a heading). A Confluence page body over 5,000,000 characters is refused with a
`ValueError` (so the caller can set the item aside) rather than cut.
Confluence: one chunk per heading section, carrying the page title and version; the section heading is the path of
headings above it (`Setup > Install`). Sections shorter than 600 characters are packed with the section before them (up
to 4,000 characters) with their headings kept. Nested lists and table cells are read once, a table row stays on one line
(cells joined by " | ", a merged cell repeated in every row and column it covers, spans capped at 50) and code macros keep
their code. Any part over 4,000 characters (about 1,000 tokens) is cut at
line breaks into several chunks, and a Confluence piece repeats its heading. Not done: the 600 and 4,000 limits are
guesses, not tuned on real pages; a criteria block with no heading after it runs to the end of the description.

## 2c. The raw-object queue flow (S3 to SQS to Lambda)

**Flow.** Connectors write a raw object to S3 and the raw payload writer publishes a reference-only `RawObjectPublished`
event after its index row exists. The queue carries that event. `pipeline.adapters.sqs_lambda.make_handler(deps)` is the
Lambda handler: for each message it calls `process_raw_event`, which reads the object, normalizes it, redacts, chunks, tags
entities, writes the texts to the chunk text store, then replaces the object's chunk rows. Embedding is a separate step
(`embed_pending`), on a schedule or from its own queue, so Lambda concurrency does not hit the embedding rate limit.

**Message.** The writer's event as JSON (fields `event_id, schema_version "1.0", tenant_id, source, scope_id, object_type,
object_id, object_key, content_hash, run_id, checkpoint`); an SNS wrapper is opened. Refused (the message goes to the
dead-letter queue, no guessing): not JSON, another schema version, a missing field, a tenant that is not a UUID v7, an
`object_key` that does not equal `raw/{tenant}/{source}/{scope}/{type}/{id}/{hash}.json` for the event's own fields, and a bare
S3 notification (it can arrive before the index row exists, and then the object cannot be decrypted).

**Queue settings the deployment must make.** Event source mapping with `ReportBatchItemFailures` (the handler returns the
failed messages and only those return to the queue); a dead-letter queue; a visibility timeout of at least six times the
function timeout; a reserved concurrency that keeps the Lambda from exceeding the database connection limit and the embedding
service's rate limit; the function in the VPC that reaches PostgreSQL, with a pooler (PgBouncer) in front of it, in session mode for the chunk store's connections, because `lock_origin` holds a session advisory lock across commits and transaction pooling would hand that connection to another worker at the first commit; tree-sitter
built for Linux (a container image, not wheels from a Windows machine). A batch that is running out of time hands the
messages it has not started back to the queue, but always processes the first one, so a function whose timeout is shorter
than the 30-second safety margin still makes progress (it does one message per delivery instead of none).

**Ports (mine; the implementations are not).**

| Port | Contract | Owner |
|---|---|---|
| `RawObjectReader.read(event)` in `pipeline/ports.py` | Read the object from S3, look up its wrapped key in the raw index, unwrap it with the key service, decrypt (AES-256-GCM), return `RawObject(payload, version)`; `version` is the index's import time (UTC ISO 8601, milliseconds). Return `None` only when the object was erased (key cleared). Anything else, including an index row that is not there yet, raises so the message is retried. | Prasanth's pieces (object store, raw index, key store) |
| `ChunkStore` in `pipeline/ports.py` | `lock_origin(origin)`: wait until no other instance holds the origin, then hold it until `close()`, across commits (a Postgres session advisory lock on the origin's hash, released in `close`); the worker takes it before it writes (the slow parsing and OCR run before it, and the raw object is read again under it to catch an erasure), so texts, rows, links and claims of one origin change for one version at a time. It needs the same server connection for the store's whole life: a direct connection or a session-mode pooler, never transaction pooling. `live_version(origin)`: the stored version, or None when nothing is stored (never processed, or its last rows erased); claims are written only while it equals the version that extracted them. `close_object_chunks(origin, version)`: unless `version` is older than the stored one, give every row of the origin no readers and `external_model_allowed` false, keep rows, texts and vectors, and store `version`; used when a version can never be processed. `replace_object_chunks(origin, version, chunks, acl_hints)`: in one transaction, if `version` is not older than the stored one, make `chunks` the origin's chunks (insert new IDs, delete the rest; a row with an unchanged ID keeps its vector but takes the new chunk's metadata, above all `source_object_key`) and return the evidence refs no longer used; otherwise return `stale` with the refs of the offered chunks that no live row uses, and change nothing. The check and the replace must be atomic per origin (lock the origin's row, or compare and set in SQL), or two versions processed at once can leave the older one in place. `delete_object_chunks(origin, object_key)` for erasure: it removes only the rows whose `source_object_key` is that raw object, so erasing an old version never removes what a newer readable version made. New column `origin` (source/type/id, the same for every version) and a stored version per origin. | Mytheen |
| `ChunkTextStore.delete(refs)` in `usep/ports/evidence.py` | Delete these texts; a missing one is not an error. | Storage owner (S3) |

**Behaviour.** Safe to run twice (SQS delivers at least once). Chunk IDs are built from `tenant/source/type/id`, the position
and a hash of the redacted title plus text (redaction runs before the ID is made, so no ID or hash comes from a secret),
not from the raw key: a new version keeps the ID, row and vector of every chunk whose title and text did not change. The title is part of every chunk's context, so a changed title re-chunks the whole object.
An older version that arrives after a newer one is `stale` and changes nothing. An erased object loses its rows, texts and
vectors. An object type nobody maps is skipped with an audit event (`raw_object_skipped`), and what is stored stays.
Audit events: `raw_object_processed`, `raw_object_stale`, `raw_object_erased`, `raw_object_skipped`, `raw_object_failed` (the
error type only), `pii_filtered`, `evidence_written`.

**After a change to the sensitive-data filter, replay once.** A stored chunk changes only when its object is processed
again. After a filter change (for example PANs in any letter case), replay the raw-object events for the objects already
stored; the worker is safe to run twice and accepts the same version again. A chunk the filter now changes gets a new
ID, so its old row, text and vector (built from the unredacted text) are replaced; every other chunk keeps its ID and
vector. An object that is not replayed keeps what it had until it changes. Nothing replays events today: the owner of
the raw payload writer or the queue has to run it.

**Normalizer (P-001).** What the connectors write today, and how it is mapped (`pipeline/domain/normalizer.py`):

| Source and type | Raw shape | Becomes |
|---|---|---|
| jira `issue` | the issue, plus `comments_all` (complete; `fields.comment.comments` can be cut short) | one issue item, comments from `comments_all` |
| confluence `page` | everything under `page` | one page item |
| gitlab `merge_request` | `merge_request{iid,title,description,web_url}`, `diffs[]`, `commits[]`, `notes[]`, `approvals` | a merge request item (`diffs` as `changes`) and one commit item per commit (message only) |

Not chunked: Jira changelog and attachments, Confluence children and version history, GitLab notes and approvals. Each item
carries `acl_hints` (Jira project and security level, Confluence space and read-restricted groups, the GitLab project URL).

**Gaps found in what the connectors write.** (1) The writer requires an envelope `raw_payload["_usep"]` with `object_type`,
`scope_id` and `checkpoint`, and the connectors do not add it, so the writer would reject every object (the integration plan
already lists this); my worker takes `object_type` from the event. (2) GitLab file contents are not fetched, so
whole-file code chunking and per-file symbols have no input; merge request hunks are chunked, with symbols from the added and
context lines. (3) Nothing turns `acl_hints` into the access list on the chunk rows (`visible_principals`), and retrieval
filters on that list: someone has to own it. (4) A crash between writing the texts and replacing the rows can leave an unused
text; a clean-up job is needed. (5) Nothing has run against a real S3, SQS, key service or database.

## 2d. Access and egress (who may read a chunk, and whether its text may go to an external model)

Two things are decided per source object, upstream, and carried on every chunk: **who may read it** (`visible_principals`,
plus `scopes` and `sensitivity`) and **whether its text may be sent to an external model** (`external_model_allowed`). The
source of both is the evidence object that Akhil's pipeline writes (its ACL, sensitivity and `egress` decision); an
`AccessResolver` port (`pipeline/ports.py`, one per tenant, `resolve(item, redactions) -> Access`) is where that is plugged
in. `RuleAccessResolver` (`pipeline/domain/access.py`) is an implementation that follows the same rules as his `acl.py`,
`classify.py` and `egress.py` (pull request 4), working from `SourceItem.acl_hints` and from what the sensitive-data filter
found. When the evidence objects can be read directly, a resolver that copies their ACL, sensitivity and `egress` block
replaces it with no other change.

**The rules.** Hint names are the connectors' own: `project_key`, `security_level` (Jira); `space_key`,
`read_restriction_groups` (Confluence); `project_path`, `visibility` (GitLab). A Jira security level gives the principal
`project:<key>:security_level:<name>`, Confluence read groups give `space:<key>:group:<name>`, a private GitLab project gives
`project:<path>:visibility:private`, and GitLab `internal` and `public` give `visibility:<value>`. A restricted principal names
its project or space because the stores filter on principals alone (a bare `visibility:private` would open every private
project); with no project or space known it stays unknown. Each makes the access list known, and all are restricted except
GitLab `internal` and `public`. A scope (`project:`, `space:`) never makes
an access list known. Sensitivity starts at 1 and only rises: personal data to 2, a secret to 3, a restriction at the source
to 2. The text may go to an external model only if sensitivity is at most 1, the access list is known and not restricted,
and redaction found neither personal data nor a secret. Any redaction kind that is not personal data counts as a secret, so
a new pattern blocks external use until someone decides otherwise. The thresholds are `AccessPolicy`: proposals until the
data owners set them.

**What this means today.** The connectors put what they harvest about access on the `RawObjectPublished` event as `source_acl` (Jira `project_key`, `security_level`; Confluence `space_key`, `read_restriction_groups`; GitLab `project_path`, `visibility`). The worker reads it from the message (also accepted under the key `acl`), keeps only text and lists of text, and merges it over the hints it derives from the payload, so a GitLab project's visibility now reaches the resolver. The event's `acl_ref` decides whether any of that is used: while it is `owners-only` (the writer's value until a source permission is mapped to a group, and the value assumed when the message has none) every chunk stays closed, with no readers and not for external models, whatever `source_acl` says; any other value lets the resolver's answer stand. An object whose source states nothing is still closed: no readers, and not for external models. That is the fail-closed rule working. Not implemented: ontology labels (`pii`, `hr`, ...) raising sensitivity, secret detection in the sensitive-data filter, and entity owners. Not checked against the real publisher: the message key (`source_acl` or `acl`).

**Closed by default.** With no resolver, every chunk has no readers (`visible_principals` empty, which matches nobody),
sensitivity 3 and `external_model_allowed` false, and `principals` are dropped unless `acl_known` is true (a scope alone
never makes an access list known). Nothing opens a chunk except a resolver. The `raw_object_processed` audit event counts
`no_reader` and `external_blocked` so operators can see a flow that is still closed.

**Where it is enforced.**

| Step | Rule |
|---|---|
| Embedding worker | With `EmbeddingProfile.external` true (OpenAI or Voyage), a chunk with `external_model_allowed` false is never read from the text store and never sent; it is audited as `embedding_skipped` (reason, never the text). The store query already filters it out (section 4); the worker checks again. An in-network profile (`external` false) may embed it. |
| Answer prompt | With an `external` LLM (Anthropic, and Bedrock until an in-network endpoint is approved), chunks that are not allowed are taken out **before** fusion, so the top results are filled with usable chunks, and their text is never fetched. The answer says how many were withheld (`withheld`, and `egress_withheld` in the `retrieved` event). If every match is blocked the engine refuses without building a prompt. A row that does not carry the flag counts as blocked. |
| Judge | It only sees the chunks that were cited, which are the ones in the prompt. |

The semantic lane cannot find a chunk that was never embedded, so a blocked chunk is still found by the keyword, code and
entity lanes (and shown to people who may read it) but not used by an external model. An in-network embedding model
(ADR-024, open item O-03) would let those chunks join the semantic lane.

**Open points.** (0) Confirm with the connectors team that the publisher puts the harvested ACL on the message as `source_acl`, and which `acl_ref` value means the permission is mapped. (1) The vocabulary of `visible_principals` must be the same as the principals the user store gives a user at
login (Akhil's examples were bare: `group:leads`, `security_level:Finance`, `visibility:private`; this resolver now prefixes
restricted ones with the project or space, for example `space:ENG:group:leads`, so pull request 4 and the user store must
agree on that form); today the user store returns plain names. (2) The store must persist the new chunk fields and filter pending chunks by
`external_model_allowed` for external profiles. (3) Whether Bedrock inside the AWS account counts as external.
(4) Nothing enforces redaction before egress beyond this flag: the sensitive-data filter and the flag are separate checks.

## 2b. Which files the code stages handle (the connector owner decides which files arrive)

- **Code files** with a grammar (`.py .js .jsx .ts .tsx .java .go .cs .kt .kts`): one chunk per definition, with constants
  and imports in the text and the definition and constant names as symbols. Any other file that arrives is cut into
  200-line windows without symbols.
- **Dependency manifests**, matched on the base name: `requirements*.txt`, `pyproject.toml`, `package.json`, `go.mod`,
  `pom.xml`, `build.gradle`, `build.gradle.kts` (a manifest, not Kotlin code), `*.csproj`. The chunk keeps the file text and
  carries the package names as symbols (Maven and Gradle as `group:artifact`; a name is matched in the file
  text as a whole token, and for Maven through the `artifactId`). A malformed or oversized (over 512,000 characters) manifest becomes plain-text
  windows. XML with a DOCTYPE or ENTITY declaration is refused.
- **Size limits for code:** a code chunk is cut at line breaks above 20,000 characters (a very long line is cut mid-line),
  and a file over 1,000,000 characters (a bundle or minified file) gives no chunks. Please do not send them.
- **Lock files** (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `poetry.lock`, `Pipfile.lock`, `go.sum`, and similar)
  give no chunks; please do not send them.
- Dependency edges between services (the ontology's `manifest_dependency` and `manifest_depends_on`) are not produced
  here; they belong to the link resolver.

## 3. What retrieval needs from the schema (the actual DDL belongs to the storage owner)

`chunk` table columns: `id uuid primary key`, `tenant_id uuid not null`, `config_id uuid`, `source_type`,
`source_item_id`, `source_object_key`, `parent_entity_id`, `position`, `context` (the title), `evidence_ref text not null`
(where the text is in S3; **there is no `text` column**), `content_hash`, `token_count`,
`chunker_version`, `visible_principals text[]`, `symbols text[]`, `symbol_text text` (symbols joined by spaces),
`paths text[]`, `refs text[]`, `repo text` and `story_keys text[]` (chunker version 2.1.0; see section 4b),
`entity_ids text[]` and `ontology_version text` (chunker 2.3.0; see section 4c), `scopes text[]`,
`sensitivity smallint not null default 3` and `external_model_allowed boolean not null default false` (chunker 2.8.0; see
section 2d; `visible_principals` defaults to the empty array, which nobody can read),
`created_at`, `search_text text` (`context || ' ' || text`, cached in Postgres for the BM25 index; see section 4) and, only if
the BM25 option is not used, `tsv tsvector` for the keyword lane. With no text column it **cannot be a generated column**: the
projector computes `to_tsvector('simple', context || ' ' || text)` from the text it is writing and stores it. (The `tsv`
holds the words of the text, so it is as sensitive as the text: same access rules.)

Indexes: GIN on `tsv`, `visible_principals`, `symbols`, `paths`, `refs`, `story_keys`, `entity_ids`; btree on `(tenant_id, source_type)` and
`(tenant_id, repo)` for the filters; a trigram GIN index on `symbol_text`
(`pg_trgm`); per embedding profile a table `chunk_embedding_<profile id>(chunk_id uuid primary key references chunk(id) on
delete cascade, embedding halfvec(<dimension>))` with an HNSW index using `halfvec_cosine_ops`.

## 4. Reference retrieval queries (text only; not shipped as code)

Every query carries the tenant and the access predicate in the same statement as the search (standards, section 3;
ADR-030). Parameters are bound, never interpolated; the embedding table name comes from a validated 12-hex profile ID.

```sql
-- the filter clause, added to each of the three lanes below (section 4b); empty list = no restriction
  and (cardinality(%(sources)s::text[]) = 0 or c.source_type = any(%(sources)s::text[]))
  and (cardinality(%(repos)s::text[]) = 0 or c.repo = any(%(repos)s::text[]))
  and (cardinality(%(stories)s::text[]) = 0 or c.story_keys && %(stories)s::text[])

-- semantic lane
select c.id::text from <embedding table> e join chunk c on c.id = e.chunk_id
where c.tenant_id = %(tenant)s and c.visible_principals && %(principals)s::text[]
  <filter clause>
order by e.embedding <=> %(qvec)s::halfvec limit %(limit)s

-- keyword lane
select c.id::text from chunk c
where c.tenant_id = %(tenant)s and c.visible_principals && %(principals)s::text[]
  and c.tsv @@ websearch_to_tsquery('simple', %(query)s)
  <filter clause>
order by ts_rank(c.tsv, websearch_to_tsquery('simple', %(query)s)) desc limit %(limit)s

-- keyword lane, BM25 variant (pg_textsearch; chosen direction, see section 5): needs search_text and a bm25 index
select c.id::text from chunk c
where c.tenant_id = %(tenant)s and c.visible_principals && %(principals)s::text[]
  and (c.search_text <@> to_bm25query(%(query)s, 'chunk_bm25')) < 0   -- keep matching rows only (see notes below)
  <filter clause>
order by c.search_text <@> to_bm25query(%(query)s, 'chunk_bm25'), c.id limit %(limit)s
```

BM25 lane notes (all observed on PostgreSQL 17.12 with `pg_textsearch` 1.7.0-dev built from the project's main branch,
index `create index chunk_bm25 on chunk using bm25(search_text) with (text_config='simple')`; 9 cases pass, temporary
table, rolled back):
- `<@>` returns the **negative** BM25 score, so lower is better, and it returns a score for **every** row (0 when nothing
  matches). Without the `< 0` condition a no-match question fills the lane with zero-score rows.
- A multi-word query matches **any** word (OR) and ranks by BM25, so a long question with filler words still finds chunks,
  best first. This removes the AND problem of `websearch_to_tsquery`.
- Add a tie-breaker (`c.id`): equal scores otherwise come back in arbitrary order.
- Tenant, access and the source, repo and story clauses are ordinary conditions in the same statement; another principal
  and another tenant got nothing.
- On the 45-row test table the planner chose a sequential scan with a sort, not the BM25 index, so index behaviour at
  real size (filters are applied after the BM25 ordered scan, which grows its batch until the limit is filled) is **not**
  verified. Needs a load test on realistic data with realistic tenant counts.
- BM25 statistics are computed over the whole index, so one tenant's term frequencies influence another tenant's scores
  (rankings only, no text). If that is not acceptable, use one index per tenant (a partial index per tenant, or
  partitioning, since statistics are local to a partition). Decision for the database owner.
- The index needs a text column or expression in Postgres, but chunk text lives in S3. The diagram allows chunk text to be
  cached in a PostgreSQL TEXT column; BM25 needs exactly that (`search_text = context || ' ' || text`, written by the
  projector with the chunk). Same sensitivity and access rules as the text in S3.

-- code lane (exact path, SHA and symbol first; partial identifier by trigram after)
select c.id::text from chunk c
where c.tenant_id = %(tenant)s and c.visible_principals && %(principals)s::text[]
  and (c.paths && %(paths)s::text[] or c.refs && %(refs)s::text[]
       or c.symbols && %(terms)s::text[] or c.symbol_text ilike any(%(patterns)s::text[]))
  <filter clause>
order by (c.paths && %(paths)s::text[]) desc, (c.refs && %(refs)s::text[]) desc,
         (c.symbols && %(terms)s::text[]) desc, c.created_at
limit %(limit)s

-- rows for the prompt (access predicate again, so a stale ID cannot leak a chunk); no text: the engine reads it
-- from the chunk text store by evidence_ref, only for the chunks that made the cut
select id::text, parent_entity_id, context, source_type, evidence_ref, source_object_key, visible_principals,
       external_model_allowed
from chunk where tenant_id = %s and visible_principals && %s::text[] and id = any(%s::uuid[])

-- embedding worker (it reads the text from the chunk text store and embeds context || E'\n' || text)
select c.id::text, c.context, c.evidence_ref from chunk c
where c.tenant_id = %s and not exists (select 1 from <embedding table> e where e.chunk_id = c.id)
  and not (c.id = any(%s::uuid[]))   -- exclude: chunks the embedding service rejected in this run (empty array = none)
  and (not %(external)s or c.external_model_allowed)   -- an external profile may only embed chunks that may leave
order by c.created_at limit %s
```

Text is read from S3 only after the tenant and access check above. A chunk whose text cannot be read is left out of the
answer and counted in the `retrieved` audit event (`text_unreadable`). The embedding worker raises instead (it never embeds
a chunk without its text), so one unreadable object stops the worker visibly rather than being skipped.

The fusion of the lanes (reciprocal rank fusion, then at most three chunks per parent entity, so an issue's acceptance-criteria
chunk is not lost behind its description chunk) is in `context_engine/domain/retrieval.py`; retrieval scores are retrieval
relevance, not a probability.

## 4b. Search filters (source, repo, story)

The caller of `/query` may send `sources`, `repos` and `stories`; the gateway validates them with
`usep.search_filter.build_filter` (an unknown source, a malformed key or repository, more than 20 values or a value over
300 characters gets a 422, so a typo never widens a search) and passes one `SearchFilter` to all three lanes.

- **Empty means no restriction**, not "match nothing" (`= any('{}')` would match nothing, hence the `cardinality(...) = 0`).
- Within one field the values are OR-ed; the fields are AND-ed. The filter narrows; it never replaces the tenant or the
  access predicate (a test checks that a filter cannot reach a chunk the user cannot see).
- `sources` are chunk `source_type` values: `jira`, `confluence`, `gitlab`, `figma` (`git` is accepted and mapped to `gitlab`,
  the name the ontology and golden set use). `repos` are `group/repo`, normalised by `usep.search_filter.repo_path` from a URL,
  a URL ending in `.git`, or a bare path; only GitLab chunks have a repo, so **a repo filter excludes Jira and Confluence chunks**.
- `stories` match `chunk.story_keys`, which today is a Jira chunk's **own** issue key. A story filter therefore returns that
  issue's own chunks only; merge requests and commits are not linked to stories yet (that is the link resolver's job), and
  nothing is inferred from the question: a key typed in the question is not a filter.
- New chunk fields from chunker version 2.1.0: `repo text` and `story_keys text[]` (2.2.0 adds `evidence_ref`, so existing
  chunks need a re-ingest anyway: their text must be written to S3). **Backfill for existing chunks:** re-run the
  chunker (the chunker version changed, so a re-ingest replaces them), or in SQL set `story_keys = array[parent_entity_id]`
  for Jira chunks and `repo` from the project part of `parent_entity_id` for GitLab chunks.
- The clauses above were run against PostgreSQL with pgvector (temporary tables, rolled back) for: empty filter, each field
  alone, two fields with no overlap, another principal, another tenant, and all three lanes.

## 4c. Entity lane (ontology entities)

A fourth lane adds chunks about the ontology entities a question mentions. It runs only when an `EntityDirectory` is
configured, in parallel with the other three, and **adds** candidates: it never restricts them. The same tenant,
access and filter clauses apply.

- **At ingest** `tag_entities(chunks, tenant_id, deps)` sets `entity_ids` (the entities the source object is about,
  including approved links such as a merge request to its story) and `ontology_version`, one directory lookup per
  source object. Unresolved candidates must not be returned. When the ontology version changes, re-tag.
- **At query time** the engine calls `resolve(question)` for the mentioned entities (`direct`), adds `neighbours(direct, 1)`
  (`related`, one hop, `ENTITY_HOPS` in the engine; widen if the golden set shows misses; at most 50 entities), then:

```sql
-- entity lane (direct = entities the question mentions, related = direct plus their neighbours)
select c.id::text from chunk c
where c.tenant_id = %(tenant)s and c.visible_principals && %(principals)s::text[]
  and c.entity_ids && %(related)s::text[]
  <filter clause>
order by (c.entity_ids && %(direct)s::text[]) desc, c.created_at
limit %(limit)s
```

- **Fusion:** the lane joins the reciprocal rank fusion, so a chunk found by the entity lane and another lane outranks one found by a single lane.
- **Not done:** boosting by ontology type (for example a "which service" question preferring Service chunks) and a
  hard filter by entity. Chunks carry no entity type yet; add it when the directory can return types. This SQL was
  run against PostgreSQL with pgvector (temporary tables, rolled back) for: a directly mentioned entity, a related
  entity only (direct ones rank first), a source filter, another principal, and another tenant.

## 5. Questions to settle with the owners

- **Agreed flow (team whiteboard, see `docs/poc-engineering-context-layer.md`).** The questions it raises are below.
  - Normalise, classify and redact move before SQS and write `/normalised-data/<cn>/<date>`. Who owns that writer?
    Does the Lambda then read the normalised object instead of the raw one?
  - The board's S3 paths (`/raw-data/<cn>/<date>`, `/chunks/<cn>/<date>/<chunk-id>`) have no tenant ID. The standards
    require it, and the built raw key starts `raw/{tenant}/`.
  - A date in the key stores the same object again on each fetch day. The built key uses the content hash instead.
  - "One chunk per story, doc or code block": is that the unit that is split further (as built), or literally one chunk?
  - Who builds the S3 query log, and is it separate from the audit events?

- **Entity directory:** who builds it (the resolver owner, or the registry owner)? What are entity IDs (the Jira key, a
  repo path, a graph node ID)? Does `neighbours` read Neo4j or the Postgres canonical registry? Without it the lane
  returns nothing and retrieval is unchanged.

- **Chunk text store (S3):** what is the key layout and the `evidence_ref` format (the test fake uses
  `evidence/<tenant>/<chunk id>`, a placeholder)? One object per chunk, or one per item with offsets and a hash? Who
  implements `ChunkTextStore`? Does the projector compute `tsv`, as section 3 assumes? When a chunk is replaced or its
  source entity deleted, the row and the S3 object must go together (the diagram's retract path); nothing here deletes
  from S3.
- **Evidence in the vector row:** the diagram's pgvector row carries `entity_id` and `evidence_ref`; this code has
  `parent_entity_id` and `evidence_ref`. Are `entity_id` and `parent_entity_id` the same thing? `tenant_id` is not shown on
  the diagram's row but the standards require it in every query.

- **Story keys on chunks:** should keys in merge request titles, commit messages and branch names also be copied onto
  those chunks, so a story filter finds the code that implemented it? That is the link resolver row (the task sheet says
  Saurav, the ownership document says Prasanth), so it is not done.
- **Keyword lane:** `websearch_to_tsquery` joins every word of the question with AND, so a long question matches only a
  chunk that contains all its words. **Direction chosen (Saurav): BM25 in Postgres with `pg_textsearch`** (PostgreSQL
  licence; ParadeDB `pg_search` is AGPL-3.0 with a commercial licence, which matters for UST-owned IP). The port
  (`keyword_ids`) does not change, only the SQL (section 4, tested). Needs from the database owner:
  (1) **PostgreSQL 17 or 18** (`pg_textsearch` supports 17, 18 and 19; the earlier local test database is 16) and
  `shared_preload_libraries = 'pg_textsearch'` plus a restart; (2) whether the managed Postgres allows the extension;
  (3) the cached `search_text` column (see the notes under the BM25 query); (4) one index or one per tenant (statistics
  are shared across tenants in one index); (5) a load test, because filters are applied after the BM25 scan.
  `pg_textsearch` was at 1.7.0-dev when tested (built from main); pin a released version. Fallback with no extension:
  OR-ed terms ranked by `ts_rank_cd`.

- **Cost tracking:** my row says LLM and embedding cost tracking; Akhil's logging row lists token and cost accounting.
  Who builds it? The model adapters do not yet report token counts.
- **Link resolver, claim extractor, conformance checker:** the task sheet gives them to Saurav; the ownership document
  names Prasanth for linking, claims and conformance. They are built in this branch
  (`pipeline/domain/links.py`, `claims.py`, `conformance.py`); confirm who owns them from here on.
- **Embeddings:** these use OpenAI `text-embedding-3-small` at 512 dimensions over the internet (Voyage is the alternative); ADR-024 (proposed) wants in-network open-source embeddings for
  restricted data. Needs a decision before Sprint 4 (O-03).
- **Model gateway:** Bedrock is the accepted gateway (ADR-022, with conditions; O-02 open). The Bedrock adapter is there;
  the model ID comes from `USEP_LLM_MODEL` only and there is no default.
