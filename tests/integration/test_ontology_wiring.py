"""The ontology is loaded from config, gates ingest (G1) and is pinned in every package (HLD 6.1)."""
import copy
from pathlib import Path

from usep.context_engine.engine import Anchor, ContextRequest
from usep.core.access import Requester
from usep.core.clock import FakeClock
from usep.core.config import Config
from usep.core.models import GraphNode
from usep.core.registry import build_adapter
from usep.ingest.run import build_engine, build_link_index, build_pipeline, build_runner, build_sealing
from usep.metadata.adapters.memory import MemoryMetadataStore
from usep.ontology import OntologyBundle, build_ontology
from usep.pipeline.domain import entity_key

CONFIG = Path(__file__).resolve().parents[2] / "config" / "local.yaml"
ROOT = Path(__file__).resolve().parents[2] / "ontology"
REQUEST = ContextRequest("dependency_review", "dependencies_of", (Anchor("entity_id", "a"),))
ALICE = Requester("t1", "alice", "engineer")


def engine_for(config, ontology=None, sealing=None):
    graph, index = build_adapter(config, "store.graph"), build_link_index(config)
    graph.upsert_node(GraphNode("t1", "a", {"name": "a", "kind": "Service"}, ("eng",), (), "2026-01-01T00:00:00.000Z",   # typed: the five gates are required (S5-50)
                                "2026-01-01T00:00:00.000Z", 1))
    return build_engine(config, MemoryMetadataStore(), graph, index, clock=FakeClock(), sealing=sealing, ontology=ontology)


def test_the_ontology_comes_from_config():
    bundle = build_ontology(Config.load([CONFIG]))
    assert bundle is not None
    assert [p.id for p in bundle.pins.packs] == ["industry.retail-reference", "org.org-reference", "app.app-reference", "app.retail-app-reference", "project.project-reference"]
    assert build_ontology(Config({})) is None                     # unset: the gate is off and nothing is pinned


def test_the_pipeline_gets_the_gate_only_when_the_ontology_is_configured():
    assert build_pipeline(Config.load([CONFIG]), FakeClock())._ontology is not None
    assert build_pipeline(Config({}), FakeClock())._ontology is None


def test_a_package_records_the_core_and_pack_versions_in_force():
    config = Config.load([CONFIG])
    package = engine_for(config).request(ALICE, REQUEST)
    pins = build_ontology(config).pins
    assert package.content["ontology_version"] == "0.3.0"
    assert package.content["ontology"] == pins.as_dict()
    assert package.content["ontology"]["digest"] == pins.digest


def local_config_without_ontology() -> Config:
    config = Config.load([CONFIG])
    config._flat = {k: v for k, v in config._flat.items() if not k.startswith("ontology.")}
    return config


def test_without_an_ontology_a_package_says_unversioned_and_carries_no_pins():
    package = engine_for(local_config_without_ontology()).request(ALICE, REQUEST)
    assert package.content["ontology_version"] == "unversioned" and "ontology" not in package.content


def test_a_different_pin_is_a_different_package_and_is_never_served_from_the_old_cache():
    config = Config.load([CONFIG])
    full = OntologyBundle.load(ROOT, ["org.org-reference", "app.app-reference"], allow_reference=True)
    bare = OntologyBundle.load(ROOT, [], allow_reference=True)
    a = engine_for(config, full).request(ALICE, REQUEST)
    b = engine_for(config, bare).request(ALICE, REQUEST)
    assert a.content["ontology"]["digest"] != b.content["ontology"]["digest"]
    assert a.content_hash != b.content_hash
    engine = engine_for(config, full)
    first = engine.request(ALICE, REQUEST)
    assert engine.request(ALICE, REQUEST) is first                # same pin and watermark: served from cache
    engine._pins = bare.pins
    assert engine.request(ALICE, REQUEST) is not first            # pin changed: rebuilt, not reused


def test_the_seal_covers_the_pins():
    config = Config.load([CONFIG])
    clock = FakeClock()
    sealing = build_sealing(config, clock)
    engine = engine_for(config, sealing=sealing)
    sealed = engine.request_sealed(ALICE, REQUEST)
    assert sealing.verifier.verify(sealed.document, "t1").ok
    tampered = copy.deepcopy(dict(sealed.document))
    tampered["ontology"]["digest"] = "0" * 64                     # claim a different ontology after signing
    assert not sealing.verifier.verify(tampered, "t1").ok


def test_the_sync_slice_quarantines_a_record_that_breaks_the_ontology_and_lands_the_rest():
    runner, store = build_runner(Config.load([CONFIG]), "git", "all", clock=FakeClock())
    source = runner._client
    source.put("o/good", {"kind": "repository", "repository": "o/good", "name": "good"})
    source.put("o/readme", {"kind": "readme", "path": "README.md"})                       # unlisted git kind: evidence
    source.put("o/adr", {"kind": "adr", "title": "Use X", "status": "Whatever"})          # status not in the vocabulary
    summary = runner.run_once()
    assert summary.records_published == 3 and summary.quarantined == 1
    assert store.current("tenant-local", entity_key("tenant-local", "git", "o/good"), "name").value == "good"
    assert store.current("tenant-local", entity_key("tenant-local", "git", "o/readme"), "path").value == "README.md"
    assert store.current("tenant-local", entity_key("tenant-local", "git", "o/adr"), "title") is None
    rows = store.quarantine_rows("tenant-local")
    assert [(r.reason, r.detail) for r in rows] == [("Q-SCHEMA", "value not allowed for status")]
