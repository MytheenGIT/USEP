# C-02 Pipeline: processing stages

The stages assigned to Saurav: the sensitive-data filter and chunker (`process_item`), the code parser (tree-sitter symbols), and the embedding worker (`embed_pending`). Package `pipeline`. Fetching, scheduling, cursors, raw landing and storage belong to other owners.

Imports only `usep` and itself (the gateway is the composition root and may import the other services).
See `docs/poc-engineering-context-layer.md` and `docs/poc-handoff-interfaces.md`.

## Tests

Run from the repository root (no database needed):

```
python -m pytest tests -q --ignore=tests/unit
```

Covered by:

- tests/test_chunking.py
- tests/test_pipeline.py
- tests/test_code_lane.py
- tests/test_rules.py
- tests/test_architecture.py
