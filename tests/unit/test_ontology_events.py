"""Ontology releases on the bus: publish versions and a digest, switch only on a matching digest, fail closed otherwise."""
import shutil
from pathlib import Path

import pytest
import yaml

from usep.core.clock import FakeClock
from usep.core.errors import ConfigError
from usep.events.adapters.memory import MemoryEventBus
from usep.events.catalog import Catalog
from usep.events.codec import EventPublisher
from usep.ontology.bundle import OntologyBundle
from usep.ontology.events import TOPIC, OntologyConfigCache, publish_release, release_body

ROOT = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference"]
TENANT = "tenant-a"


def load(root=ROOT, packs=PACKS):
    return OntologyBundle.load(root, packs, allow_reference=True)


@pytest.fixture
def rig():
    catalog = Catalog.load()
    bus = MemoryEventBus()
    bus.declare("consumer-a", TOPIC)
    return catalog, bus, EventPublisher(bus, catalog), FakeClock()


def loader_for(root):
    return lambda pins: OntologyBundle.load(root, [p.split("@")[0] for p in pins], allow_reference=True)


def test_the_event_carries_versions_and_a_digest_and_no_definitions(rig):
    b = load()
    body = release_body(b, TENANT, FakeClock())
    assert set(body) == {"event_id", "schema_version", "topic", "tenant_id", "emitted_at", "core_version", "packs", "digest"}
    assert body["digest"] == b.pins.digest and [p["id"] for p in body["packs"]] == PACKS


def test_a_consumer_switches_to_a_release_whose_digest_it_reproduces(rig, tmp_path):
    catalog, bus, pub, clock = rig
    new_root = tmp_path / "ontology"
    shutil.copytree(ROOT, new_root, ignore=shutil.ignore_patterns("__pycache__", "tests", "tools"))
    f = new_root / "core" / "vocabularies.yml"
    f.write_text(f.read_text(encoding="utf-8") + "\n", encoding="utf-8")                  # a new digest
    old = load()
    new = OntologyBundle.load(new_root, PACKS, allow_reference=True)
    assert new.pins.digest != old.pins.digest
    cache = OntologyConfigCache(TENANT, "consumer-a", loader_for(new_root), initial=old)
    publish_release(pub, new, TENANT, clock)
    assert cache.refresh(bus, catalog) is True and cache.current.pins.digest == new.pins.digest and cache.last_error is None


def test_a_release_the_consumer_cannot_reproduce_is_refused_and_the_current_ontology_stays(rig):
    catalog, bus, pub, clock = rig
    old = load()
    foreign = load()
    body = release_body(foreign, TENANT, clock)
    body["digest"] = "0" * 64                                                            # what the sender had differs from the local files
    pub.publish(TOPIC, body)
    cache = OntologyConfigCache(TENANT, "consumer-a", loader_for(ROOT), initial=None)
    cache.current = old
    assert cache.refresh(bus, catalog) is False and cache.current is old and "differs" in cache.last_error


def test_a_release_that_will_not_load_is_refused(rig):
    catalog, bus, pub, clock = rig
    old = load()
    publish_release(pub, load(packs=["app.app-reference"]), TENANT, clock)

    def failing(pins):
        raise ConfigError("pack app.app-reference is not signed and ontology.require_signed is set")

    cache = OntologyConfigCache(TENANT, "consumer-a", failing, initial=old)
    assert cache.refresh(bus, catalog) is False and cache.current is old and "refused" in cache.last_error


def test_the_same_digest_changes_nothing_and_another_tenants_release_is_ignored(rig):
    catalog, bus, pub, clock = rig
    cur = load()
    calls = []
    cache = OntologyConfigCache(TENANT, "consumer-a", lambda pins: calls.append(pins) or cur, initial=cur)
    publish_release(pub, cur, TENANT, clock)
    publish_release(pub, load(packs=["app.app-reference"]), "tenant-b", clock)
    assert cache.refresh(bus, catalog) is False and calls == [] and cache.current is cur


def test_an_event_that_breaks_the_contract_is_not_applied(rig):
    catalog, bus, pub, clock = rig
    body = release_body(load(), TENANT, clock)
    body["digest"] = "not-a-digest"
    with pytest.raises(Exception):
        pub.publish(TOPIC, body)                                                         # the publisher refuses it before the bus
