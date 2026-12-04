"""Config wiring (S5-25): the relay command reads the prune and lease keys (S5-22), and `build_ontology` and the release
watch load the tenant's pinned, verified checkout from the ontology registry when one is configured (S5-24)."""
import shutil
import uuid
from pathlib import Path

import pytest
import yaml

from helpers.registry_rig import PACKS, copy_ontology, new_key
from usep.core.clock import FakeClock, to_iso
from usep.core.config import Config
from usep.core.errors import ConfigError
from usep.core.ids import uuid7
from usep.core.models import OutboxRow
from usep.events.adapters.memory import MemoryEventBus
from usep.events.catalog import Catalog
from usep.events.codec import EventPublisher
from usep.ingest.run import build_bus_stack, build_loop_stack, build_ontology_watch, relay_options, run_relay
from usep.metadata.adapters.memory import MemoryMetadataStore
from usep.ontology.bundle import OntologyBundle, build_ontology
from usep.ontology.registry_source import build_registry_client
from usep.registry.adapters.ecdsa.keys import EcdsaVerifier
from usep.registry.adapters.local.store import LocalRegistryStore
from usep.registry.client import pin_and_announce
from usep.registry.manifest import build_release
from usep.registry.registry import Registry
from usep.registry.trust import TrustStore, sign_manifest, trust_entry
from usep.relay.domain import DEFAULT_CONSUMERS

USEP = Path(__file__).resolve().parents[2]
LOCAL = USEP / "config" / "local.yaml"
ONTOLOGY = USEP / "ontology"
TRUST = USEP / "config" / "registry" / "ontology-trust-store.yaml"
T = "tenant-local"
DAY = 86400.0


def layered(tmp_path, data: dict) -> Config:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return Config.load([LOCAL, path])


def bus_config(tmp_path, **extra) -> Config:
    data = {"ingest": {"mode": "bus"}, "bus": {"families": ["git"]}, "ontology": {"dir": str(ONTOLOGY)}, **extra}
    return layered(tmp_path, data)


# ---- relay: prune and lease keys ------------------------------------------------------------------
def test_local_yaml_relay_keys_reach_the_relay_the_command_builds():
    stack, _ = build_loop_stack(Config.load([LOCAL]))
    relay = stack.relay
    assert relay._single is True and relay._prune_days == 7.0 and relay.consumers == DEFAULT_CONSUMERS
    assert relay._prune_batch == 1000 and relay._prune_interval == 3600.0
    assert relay._audit is None                    # the memory audit sink cannot append: no prune records


def test_relay_options_follow_config_and_take_an_audit_store_that_can_append(tmp_path):
    class Audit:
        def append(self, *a, **kw):
            return None

    c = bus_config(tmp_path, relay={"single_instance": False, "prune_after_days": 2.5, "prune_consumers": ["graph"],
                                    "prune_batch_size": 50, "prune_interval_seconds": 10, "batch_size": 7})
    audit = Audit()
    opts = relay_options(c, audit)
    assert opts == {"batch_size": 7, "single_instance": False, "prune_after_days": 2.5, "prune_consumers": ("graph",),
                    "prune_batch_size": 50, "prune_interval_seconds": 10.0, "audit": audit}
    assert relay_options(c, object())["audit"] is None
    relay = build_bus_stack(c, FakeClock(), store=MemoryMetadataStore()).relay
    assert relay._single is False and relay.consumers == ("relay", "graph") and relay._prune_days == 2.5
    off = bus_config(tmp_path, relay={"prune_after_days": None})
    assert build_bus_stack(off, FakeClock(), store=MemoryMetadataStore()).relay._prune_days is None


def fill(store, clock, n, start=0):
    created = to_iso(clock.time() - 10 * DAY)
    with store.transaction() as tx:
        for i in range(start, start + n):
            tx.insert_outbox(OutboxRow(uuid7(), T, str(uuid.uuid5(uuid.NAMESPACE_URL, f"e{i}")), "name", "entity_changed", created))


def mark_others(store):
    head = store.outbox_head(T).position
    for name in DEFAULT_CONSUMERS:
        if name != "relay":
            store.put_watermark(T, name, head, "2026-01-01T00:00:00.000Z")


def test_the_relay_command_prunes_on_the_configured_interval_with_fake_time(tmp_path):
    c = bus_config(tmp_path, relay={"interval_seconds": 4, "prune_interval_seconds": 10, "prune_after_days": 7})
    clock, store = FakeClock(), MemoryMetadataStore()
    stack = build_bus_stack(c, clock, store=store)
    stack.bus.declare("test-committed", "committed.architecture")
    fill(store, clock, 5)
    mark_others(store)
    t0, prunes, real_prune = clock.time(), [], stack.relay.prune

    def prune(tenant):
        prunes.append(clock.time() - t0)
        return real_prune(tenant)

    stack.relay.prune = prune
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        clock.advance(seconds)
        if len(sleeps) == 1:                       # new committed rows arrive between passes
            fill(store, clock, 3, start=100)
            mark_others(store)

    stats = run_relay(c, stack.relay, stop=lambda: len(sleeps) >= 4, sleep=sleep)
    assert prunes == [0.0, 12.0]                   # first pass, then the first pass at or after 10 s
    assert stats.published == 8 and stats.pruned == 4 + 3      # the newest row always stays
    assert [e.position for e in store.outbox_after(T, 0, 100)] == [8]


# ---- ontology from the registry ---------------------------------------------------------------------
class LocalRegistry:
    """A local-directory registry in tmp_path: a dev key made in tmp, signed releases, a trust store file, a tenant pin."""

    def __init__(self, tmp_path: Path, packs=(*PACKS, "project.project-reference")):
        self.root = copy_ontology(tmp_path / "ontology")
        self.dir, self.cache, self.trust_file = tmp_path / "registry", tmp_path / "cache", tmp_path / "trust.yaml"
        self.dir.mkdir()
        self.signer, public = new_key(tmp_path / "keys", "dev-1")
        self.trust_file.write_text(yaml.safe_dump({"keys": [trust_entry("dev-1", public)]}), encoding="utf-8")
        self.clock = FakeClock()
        self.registry = Registry(LocalRegistryStore(self.dir), TrustStore.load(self.trust_file), EcdsaVerifier(), self.clock)
        for rid in ("core", *packs):
            release = build_release(self.root, rid)
            self.registry.publish(release, [sign_manifest(release.ref, release.manifest_digest, self.signer, self.clock.iso())])

    def pin(self, packs=(("org.org-reference", "0"), ("app.app-reference", "0.1.0"))):
        return self.registry.append_pin(T, "0", packs, "test", "pilot pin")

    def config(self, tmp_path, **ontology) -> Config:
        data = {"tenant_id": T, "ontology": {
            "dir": str(tmp_path / "no-such-folder"),          # ignored when a registry is configured
            "require_signed": True, "allow_reference_packs": True, "default_pin_policy": "latest_minor_in_major",
            "registry": {"adapter": "local", "dir": str(self.dir), "cache_dir": str(self.cache),
                         "trust_store": str(self.trust_file)}, **ontology}}
        return layered(tmp_path, data)


def test_build_ontology_loads_the_tenants_pinned_verified_checkout(tmp_path):
    reg = LocalRegistry(tmp_path)
    reg.pin()
    bundle = build_ontology(reg.config(tmp_path))
    git = OntologyBundle.load(reg.root, PACKS, allow_reference=True)
    assert bundle is not None and bundle.pins.digest == git.pins.digest
    assert sorted(p.id for p in bundle.pins.packs) == sorted(PACKS)
    assert (reg.cache / "tenants" / f"{T}.json").is_file()        # the last good pointer is kept


def test_a_tampered_file_in_the_registry_fails_closed(tmp_path):
    reg = LocalRegistry(tmp_path)
    reg.pin()
    core = reg.registry.list_versions("core")[-1]
    target = reg.dir / "releases" / "core" / core / "files" / "core" / "concepts.yml"
    assert target.is_file()
    target.write_bytes(target.read_bytes() + b"\n# injected\n")
    with pytest.raises(ConfigError, match="tampered"):
        build_ontology(reg.config(tmp_path))


def test_a_tenant_with_no_pin_or_an_untrusted_key_fails_closed(tmp_path):
    reg = LocalRegistry(tmp_path)
    with pytest.raises(ConfigError, match="no ontology pin"):
        build_ontology(reg.config(tmp_path))
    reg.pin()
    reg.trust_file.write_text(yaml.safe_dump({"keys": []}), encoding="utf-8")
    with pytest.raises(ConfigError):
        build_ontology(reg.config(tmp_path))


def test_require_signed_without_a_registry_fails_closed_and_the_plain_folder_still_works(tmp_path):
    with pytest.raises(ConfigError, match="ontology.registry.adapter"):
        build_ontology(layered(tmp_path, {"ontology": {"require_signed": True}}))
    plain = build_ontology(Config.load([LOCAL]))
    assert plain is not None and len(plain.pins.packs) == 5
    assert build_ontology(Config({"tenant_id": T})) is None
    with pytest.raises(ConfigError, match="unknown ontology.registry.adapter"):
        build_registry_client(layered(tmp_path, {"ontology": {"registry": {"adapter": "nope",
                                                                           "trust_store": str(TRUST)}}}))


def test_the_release_watch_loads_releases_through_the_registry(tmp_path):
    reg = LocalRegistry(tmp_path)
    reg.pin()
    c = reg.config(tmp_path, watch_releases=True)
    cache = build_ontology_watch(c)
    assert cache.current.pins.digest == OntologyBundle.load(reg.root, PACKS, allow_reference=True).pins.digest
    catalog, bus = Catalog.load(), MemoryEventBus()
    bus.declare(c.get("ontology.release_consumer"), "ontology.release")
    client = build_registry_client(c)
    new_packs = [("org.org-reference", "0"), ("app.app-reference", "0"), ("project.project-reference", "0")]
    _, result, _ = pin_and_announce(client, T, "0", new_packs, pinned_by="t", reason="", publisher=EventPublisher(bus, catalog))
    assert cache.refresh(bus, catalog) is True and cache.current.pins.digest == result.bundle.pins.digest


def test_the_release_watch_refuses_a_release_the_registry_cannot_verify(tmp_path):
    reg = LocalRegistry(tmp_path)
    reg.pin()
    c = reg.config(tmp_path, watch_releases=True)
    cache = build_ontology_watch(c)
    before = cache.current.pins.digest
    catalog, bus = Catalog.load(), MemoryEventBus()
    bus.declare(c.get("ontology.release_consumer"), "ontology.release")
    new_packs = [("org.org-reference", "0"), ("app.app-reference", "0"), ("project.project-reference", "0")]
    pin_and_announce(build_registry_client(c), T, "0", new_packs, pinned_by="t", reason="",
                     publisher=EventPublisher(bus, catalog))
    version = reg.registry.list_versions("project.project-reference")[-1]
    files = reg.dir / "releases" / "project.project-reference" / version / "files"
    victim = next(p for p in sorted(files.rglob("*.yml")))
    victim.write_bytes(victim.read_bytes() + b"\n# injected\n")
    shutil.rmtree(reg.cache / "checkouts")                     # force a fresh fetch from the registry
    assert cache.refresh(bus, catalog) is False and "tampered" in cache.last_error
    assert cache.current.pins.digest == before
