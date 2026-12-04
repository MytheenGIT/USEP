# ontology: the USEP world model, held in Git

Layer L4 (HLD 6). The core world model and the four pack levels live here as plain files. Packs are versioned,
signed and published from Git by pack CI (C-07) to the ontology registry (C-06). This folder holds definitions only.
It holds no tenant data and no data from a source system.

```
ontology/
  core/                  Core world model: concepts, relationship types, domains, vocabularies, policy hooks, baseline policies
  packs/
    industry/            Regulatory concepts, controls, vocabularies        (industry practice lead)   Phase 3
    org/                 Glossary, source precedence, policies, approvals,  (enterprise architect)     v0 in S6
                         Tier 3 list
    app/                 Systems mapped to core types, connector mappings   (application architect)    v0 in S6
    project/             Delivery vocabulary, workflows, definition of done (delivery lead)            OI-19
  shapes/                SHACL constraints (Turtle) for the core and for relationship endpoints
  templates/             Named, permission-aware query templates with depth and fan-out limits
  tools/check_ontology.py   Local pack CI: additive-only, policy, template and shape checks
  tests/                 pytest suite and synthetic fixture
```

## What each part holds (HLD 6 Table 9)

| Part | Files | Count |
|---|---|---|
| Core concepts | `core/concepts.yml` | 15 (plus the `Pack` meta node); `Application` is a Service subclass in the application pack since core 0.3.0 |
| Relationship types | `core/relationships.yml` | 13 (`modifies` added by core 0.3.0) |
| Semantic domains | `core/domains.yml` | 7, each with an owner role |
| Constraints | `shapes/core-shapes.ttl`, `shapes/core-relationship-shapes.ttl` | cardinality, mandatory attributes, allowed values, temporal validity, endpoint types |
| Query templates | `templates/*.yml` | 10, each limited to depth 3 and fan-out 200 |
| Policy hooks | `core/policy-hooks.yml` | sensitivity, criticality, regulatory_scope, acl_state |
| Baseline policies | `core/policies.yml` | deny by default; owners only when permissions are unknown; Tier 3 never autonomous |

## Rules the checks enforce

- Packs add; they never delete or redefine a core concept, relationship or policy (ADR-08). Keys such as `remove` or `override` are rejected.
- Policies only tighten. A pack policy may deny, require approval or restrict to owners. It can never allow (HLD 6.1; CC-17).
- Two packs at one level that define the same term fail (CC-16).
- Every template filters on `tenant_id` (ADR-10), applies `{{access_predicate}}` inside the match (ADR-06), has a LIMIT, and goes no deeper than 3.
- Every core concept and relationship type has a shape.

## Run

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt
python ontology/tools/check_ontology.py
python -m pytest ontology/tests -q
```

- Two packs at one level may not define the same precedence attribute, glossary term, workflow section, `on_unmapped` choice or
  mapping (same source system, object and condition): pack CI reports it and the run-time load fails naming both packs (CC-16).
  A more specific level wins, so `on_unmapped` and a mapping from the project or application pack beat one from a less specific pack.
- Policies only tighten, checked in pack CI and again when the bundle loads (fail closed): no layer may allow; a pack cannot change
  `default_decision` or `combine`; a pack rule on the same condition as a core rule cannot ask for fewer approvers, a lower tier,
  `autonomous: true` or no change-board record (CC-17).
- `entity_id` is a UUID v5 made from the source record (architect decision 30 Nov 2026, ADR-38 as proposed): the shape rejects a v7.
- Ontology releases are events: `ontology.release` carries versions and a digest, never definitions. `usep.ontology.events` publishes
  one and `OntologyConfigCache` switches only when its own load reproduces the digest (proposal, LLD v0.3 L-26; the schema is not
  released yet). Build record `phases/01-pilot/sprint-2/evidence/S5-18-ontology-review-changes.md`.

## How the code uses these files

The package `src/usep/ontology/` reads this folder at run time. Nothing there writes a definition.

- **Config** (`config/local.yaml`): `ontology.dir`, `ontology.packs` (the exact packs a tenant pins, by id), `ontology.allow_reference_packs`, `ontology.require_signed`. With `ontology.dir` unset the gate is off and nothing is pinned.
- **Loader** (`bundle.py`): loads the core and the pinned packs and fails closed: a missing pack, a pack that needs a different core, a `reference_only` pack without permission, two packs at one level defining one concept, or a mapping to an unknown concept or attribute. It also computes a digest of every defining file (line endings normalised).
- **Systems** (`systems.yml` in an application pack): each registered system must map to a known core type, be registered once, and name only regulatory scopes that a pinned pack defines. A row's `source_refs` (`{source_system, ref}`: the Git repository `owner/name`, the Jira project key or the Confluence space key; compared trimmed and case folded) must name one of the row's `source_systems`; two systems at one level may not claim one reference (CC-16) and a more specific level wins. An organization pack's `system-scopes.yml` (`system_scopes: [{system_id, add: [...]}]`) may add scopes to a registered system, never remove one. The pipeline stamps `regulatory_scope` (the sorted union of the matched systems' scopes, `OntologyBundle.scope_of`) on the entity event of a matching record; no match means no scope. The writer stores it as a current value and the graph carries it as a node property (OI-63; S5-40). Nothing evaluates the policies that read it yet.
- **Gate G1** (`gate.py`, run by the pipeline after the cheap checks and before linking): the app pack mapping turns a record's `kind` into a core concept; required attributes and enumerated values are checked. A record that fails is quarantined as `Q-SCHEMA`. A source object with no mapping follows the mapping file's `on_unmapped` (`quarantine` for Jira, `evidence` for Git and Confluence).
- **Pins**: every context package carries `ontology_version` (the core version) and an `ontology` block (core, each pack id, level and version, and the digest). The seal covers it, and a different pin never reuses a cached package.

Pack CI (`tools/check_ontology.py`) still decides whether a pack is allowed to exist (additive only, policies only tighten). The loader trusts a pack that passed it. The run-time validator reads the YAML, not the Turtle shapes, so rdflib stays out of the run-time path.

State translation is built (30 Nov 2026, `MAPPING-FORMAT.md`). Not built: signing and the registry (C-06, C-07), and a map stage that puts ontology attribute names on the event (needs OI-98). Nested source paths are read since 28 Nov 2026. The mapping file format is in `MAPPING-FORMAT.md` and is enforced at load.

## What is a source fact and what is a proposal

- **From the sources:** concept names, relationship type names, the seven domains, the pack levels and what each adds,
  the four rules (additive, most specific wins, policies only tighten, same-level conflicts fail), the constraint
  "every Service has exactly one owning Team", the query template `impact_of_change` and its depth and fan-out limits,
  the four policy hook attributes, the approval tiers, and the precedence and winner rules.
- **Proposals (P), open item OI-49:** the attributes on each concept, the domain given to each concept, the endpoint
  signatures of each relationship type, the controlled vocabulary values, the YAML and Turtle file formats, the
  placeholder namespace IRI `https://usep.invalid/ontology/core#`, and the exact text of the eight templates.
- **Placeholders:** the `*-reference` packs are examples of shape. Their glossary, precedence order, system rows and
  definition-of-done items are placeholders until the owners decide. No real organization, system or person is named.

## Core 0.3.0: the flagship meaning (1 Dec 2026; proposals, OI-59, OI-106, OI-58, OI-143)

The flagship question is "what does this change touch, who owns it, which policies apply".

- **`modifies`** (Change to Service, API, DataAsset) is a core relationship type (handoff decision O3). It has endpoint shapes, a
  pair of validity indexes in `platform-iac/compose/neo4j/schema.cypher`, and a row in every list of edge types.
- **Templates:** `impact_of_change` 1.1 takes a Change as anchor, follows `modifies` out of it and then the structural edges;
  `changes_touching` reads `modifies` backwards from an entity; `policies_for` follows `governed_by`. The engine's hop table
  (`src/usep/context_engine/templates.py`) holds the same three, and a test keeps the two in step.
- **`Application`** left the core (it is not a node label in LLD 3.3 Table 8) and is a subclass of `Service` in
  `packs/app/app-reference/concepts.yml` (decision O1). A pack that types a system `Application` is pinned with that pack.
  **`KPI`** is a subclass of `Control` in `packs/org/org-reference/concepts.yml` (decision O2).
- **Pack subclass triples** are in `shapes/packs/<level>/<pack>.ttl` (`usep:Application rdfs:subClassOf usep:Service`). SHACL
  follows them when they are loaded with the data, so a core rule on Service also covers an Application.
- **`change-targets.yml`** in an application pack maps a file path prefix in a Git repository, or a Jira component in a project,
  to the link-index key of a Service. `usep.edges.change_targets` turns it into edge rules: the Change record itself
  `modifies` the Service. No row, no edge; nothing is guessed. Pack CI checks the format and same-level clashes (CC-16).
  Not wired yet: the pack loader does not read the file and `ingest/run.py` does not pass the rules to the edge projector;
  the Git connector emits no pull request record.

## Open points

- Where a pack keeps its own shapes. The Roadmap layout has one `shapes/` folder; this repo puts core shapes at the
  root and leaves room for `shapes/packs/<level>/<pack>.ttl` (OI-49).
- Where the engineering domain fragment lives (OI-18) and whether the pilot needs a project pack (OI-19).
- Pack signing: `signed: false` and `signature_ref: null` until C-07 exists. Nothing here is published.
