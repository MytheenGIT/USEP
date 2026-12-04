# Mapping file format

A mapping file turns the objects one source system emits into core concepts, so the pipeline can accept, hold or ignore each record. It lives with the application pack (HLD 4.4: C-06 holds mappings; HLD 6 Table 10), in `<pack>/mappings/<source_system>.yml`, and is pinned with the pack, so a package records which mapping was used. The rules are proposals [P] until the application architect signs the pack. The loader enforces this page (`validate_mapping_file` in `src/usep/ontology/bundle.py`); a file that breaks it fails the load, so nothing is guessed.

## File

| Key | Required | Meaning |
|---|---|---|
| `source_system` | no (defaults to the file name) | Matches `SourceRecord.source_system` |
| `on_unmapped` | no (default `quarantine`) | What happens to a record with no matching entry: `quarantine` (Q-SCHEMA, words "unmapped type") or `evidence` (passes; it can still support other entities) |
| `mappings` | yes | List of entries, below. Order matters inside a pack: the first match wins |
| `unmapped_policy`, `permissions` | no | Notes for readers; not read by code |

Any other top-level key is an error.

## Entry

Each entry has `source_object` (the record kind: `attributes.kind`, else `entity_type`) and exactly one outcome:

| Outcome | Keys | Result |
|---|---|---|
| Entity | `entity: <Concept>`, optional `fields` | Record becomes that concept; required attributes and enumerated values are checked |
| Relationship | `relationship: <id>`, `from_entity` (required), `to_entity` (optional) | Passes; edges come from the edge rules |
| Role | `role: carrier \| unmodelled \| evidence` | Passes; the record builds edges (carrier), has no core concept yet (unmodelled), or is evidence |
| None | `entity: null` and nothing else | Makes no entity; evidence |

Other keys: `when` (a map from a record field to a list of allowed values; every field must match, and an empty list matches a missing value) and `note` (for readers). Any other key is an error.

`fields` maps an ontology attribute (left) to a source field path (right). The left side must be an attribute of the concept or a common attribute. A right side ending in a bracket note, for example `"issue.status (project pack maps this)"`, is read without its note and its value is not checked against the core vocabulary here: the project pack translates it.

## Field paths

A path such as `issue.summary` is looked up in this order: the whole path as one key, then walked through nested maps, then the last segment alone.

## Rejected at load

Unknown keys; an entry with no outcome or with two; `fields` on a non-entity entry; an unknown concept, relationship or attribute; a relationship with no `from_entity`; `from_entity` or `to_entity` on a non-relationship; `when` that is not a map of lists; two entries in one file with the same `source_object` and `when` (the later one could never apply); an `on_unmapped` other than `quarantine` or `evidence`.

## Not in the format yet

Signing and the pack registry (C-06, C-07), and a mapping version separate from the pack version.

## State translation (built 30 Nov 2026)

A field written `"issue.status (project pack maps this)"` is a source state that the project pack turns into a core value (HLD 6 Table 10).
The tables are in the pack's `workflow.yml`: a list of rows `{source_state, <core attribute>: <core value>}` with two optional keys,
`concept` (the row applies to that concept only: a Requirement and an Incident both have a `status`, with different values) and
`source_system` (default: the file's `source_system`). Rules:

- The gate translates the field and the event carries the core value in `mapped_attributes`; the source value stays in `attributes`.
- A source state with no row, or a row that gives a value the concept does not allow, quarantines the record as **Q-STATE**. The reason
  names the core attribute, never the source state's text. With no project pack pinned, every such record is Q-STATE (fail closed).
- The core value must be in the attribute's vocabulary: a wrong table fails the load (and pack CI), not the record.
- Matching ignores case and surrounding space. A table for the concept wins over one for the attribute alone; a more specific pack level
  wins over a less specific one; two packs at one level may not translate one state (CC-16).
- **Fallback by status category (S5-79, proposal [P]).** When the record carries `status_category` (the Jira connector sends `new`, `indeterminate` or `done`) and no row names the state itself, a row with `source_state: "category:<value>"` is used. A state that has its own row always wins. A pack with no `category:` rows keeps the strict rule above, so the fallback is opt-in; a category no row names is still Q-STATE.
- The reference tables in `packs/project/project-reference/workflow.yml` are proposals [P] until the delivery lead names the real workflow (OI-19).

## Conditions (decided 1 Dec 2026, OI-131)

`when: {<field>: [values]}` selects a rule. A field with a list value (for example a page's labels) matches when any of its
values is in the list; a single value matches when it is in the list; `[]` means the field has no value (a page with no label).
Rules are tried in file order within the most specific pack level, so put the rule that should win first.
