"""Ontology registry (C-06) and pack signing (C-07): signed, immutable releases, per-tenant pins, a verifying client.

LLD 2.3 Table 3: C-06 publishes signed versions with dependency and pin information, keeps a version index and a pin map
per tenant, serves the last good version and never publishes an unsigned version (`ontology.default_pin_policy`: latest
minor within the pinned major). C-07 produces signed pack bundles (`pack.signing_key_ref`, `pack.conflict_policy` fail).
HLD 6.1: packs are semantically versioned, signed and published from Git; a tenant pins exact versions.

Layout: `ports.py` (store, signer, signature verifier), `manifest.py` (deterministic release manifest), `trust.py`
(trust store, offline verification), `registry.py` (publish, version index, pins), `client.py` (resolve, verify,
materialise, load, last good), `cli.py` (`python -m usep.registry`). Vendor code is in `adapters/` only.
Every design choice here is a proposal (build record S5-24), not an accepted ADR.
"""
