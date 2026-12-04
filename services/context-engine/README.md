# C-08 Context engine

Hybrid retrieval (semantic, keyword and code lanes with reciprocal rank fusion), prompt assembly, answer generation, the citation validator and the claim judge. Package `context_engine`. The stores and the audit writer are injected.

Imports only `usep` and itself (the gateway is the composition root and may import the other services).
See `docs/poc-engineering-context-layer.md` and `docs/poc-handoff-interfaces.md`.

## Tests

Run from the repository root (no database needed):

```
python -m pytest tests -q --ignore=tests/unit
```

Covered by:

- tests/test_core.py
- tests/test_lanes.py
- tests/test_models.py
- tests/test_code_lane.py
- tests/test_architecture.py
