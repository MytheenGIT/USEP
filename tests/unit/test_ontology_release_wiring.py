"""An ontology release reaches the running pipeline: the next message uses the new ontology, a batch already under way finishes
under the one it started with (CC-18), and a release the process cannot reproduce changes nothing (fail closed, ADR-14)."""
import shutil
from pathlib import Path

import pytest
import yaml

from usep.core.clock import FakeClock
from usep.core.config import Config
from usep.core.errors import ConfigError
from usep.core.models import SourceRecord
from usep.events.adapters.memory import MemoryEventBus
from usep.events.catalog import Catalog
from usep.events.codec import EventPublisher
from usep.ingest.bus import PipelineWorker
from usep.ingest.run import build_ontology_watch
from usep.ontology.bundle import OntologyBundle
from usep.ontology.events import TOPIC, OntologyConfigCache, publish_release
from usep.ontology.gate import OntologyGate
from usep.pipeline.domain import Pipeline
from usep.pipeline.raw import RawIntake

ROOT = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference", "project.project-reference"]
TENANT = "t1"


def load(root=ROOT):
    return OntologyBundle.load(root, PACKS, allow_reference=True)


@pytest.fixture
def newer(tmp_path):
    """A second ontology whose digest differs: a project pack state row changes."""
    root = tmp_path / "ontology"
    shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns("__pycache__", "tests", "tools"))
    p = root / "packs/project/project-reference/workflow.yml"
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    data["issue_workflow"].append({"source_state": "Waiting on vendor", "change_state": "in_progress"})
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return root


def issue(status="Waiting on vendor", key="K-1"):
    return SourceRecord(tenant_id=TENANT, source_system="jira", source_id=key, source_version="2026-01-01T00:00:00.000Z#000001",
                        content_hash="h", attributes={"kind": "issue", "issue_type": "bug", "summary": "x", "status": status},
                        acl_ref="acl:x", classification="internal", extracted_at="2026-01-01T00:00:00.000Z", size_bytes=10,
                        entity_type="issue")


@pytest.fixture
def rig(newer):
    catalog, bus = Catalog.load(), MemoryEventBus()
    bus.declare("pipeline-ontology-release", TOPIC)
    old = load()
    pipe = Pipeline(FakeClock(), ontology=OntologyGate(old))
    cache = OntologyConfigCache(TENANT, "pipeline-ontology-release",
                                lambda pins: OntologyBundle.load(newer, [p.split("@")[0] for p in pins], allow_reference=True),
                                initial=old)
    worker = PipelineWorker(pipe, RawIntake(None), EventPublisher(bus, catalog), FakeClock(), ontology_cache=cache)
    return catalog, bus, pipe, worker, old, EventPublisher(bus, catalog)


def test_a_release_changes_what_the_next_message_is_mapped_with(rig, newer):
    catalog, bus, pipe, worker, old, pub = rig
    assert [q.reason for q in pipe.process([issue()]).quarantined] == ["Q-STATE"]            # the old ontology has no such state
    publish_release(pub, OntologyBundle.load(newer, PACKS, allow_reference=True), TENANT, FakeClock())
    assert worker.refresh_ontology(bus, catalog) is True
    out = pipe.process([issue()])
    assert out.quarantined == [] and out.events[0].mapped_attributes["change_state"] == "in_progress"


def test_a_batch_in_progress_finishes_under_the_ontology_it_started_with(rig, newer):
    catalog, bus, pipe, worker, old, pub = rig
    new = OntologyBundle.load(newer, PACKS, allow_reference=True)

    def records():
        yield issue(key="K-1")
        pipe.use_ontology(OntologyGate(new))                    # a release lands in the middle of the batch
        yield issue(key="K-2")

    out = pipe.process(records())
    assert [q.source_id for q in out.quarantined] == ["K-1", "K-2"]                          # both judged by the old gate
    assert [q.reason for q in pipe.process([issue(key="K-3")]).quarantined] == []            # the next batch uses the new one


def test_a_release_the_process_cannot_reproduce_changes_nothing(rig, newer):
    catalog, bus, pipe, worker, old, pub = rig
    from usep.ontology.events import release_body
    body = release_body(OntologyBundle.load(newer, PACKS, allow_reference=True), TENANT, FakeClock())
    body["digest"] = "0" * 64
    pub.publish(TOPIC, body)
    assert worker.refresh_ontology(bus, catalog) is False
    assert [q.reason for q in pipe.process([issue()]).quarantined] == ["Q-STATE"] and worker.ontology_cache.current is old


def test_a_worker_without_a_cache_ignores_releases(rig):
    catalog, bus, pipe, _, old, pub = rig
    plain = PipelineWorker(pipe, RawIntake(None), pub, FakeClock())
    assert plain.refresh_ontology(bus, catalog) is False


def test_the_watch_is_off_unless_configured_and_needs_an_ontology():
    assert build_ontology_watch(Config({})) is None
    with pytest.raises(ConfigError, match="needs ontology.dir"):
        build_ontology_watch(Config({"ontology": {"watch_releases": True}, "tenant_id": TENANT}))
    cache = build_ontology_watch(Config({"tenant_id": TENANT, "ontology": {"dir": str(ROOT), "packs": PACKS, "allow_reference_packs": True,
                                                                          "watch_releases": True}}))
    assert cache is not None and cache.tenant_id == TENANT and cache.current.pins.digest
