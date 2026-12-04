"""Registry client: pin policy, verify every file and the signature, materialise, load under require_signed, last good."""
import json
import shutil

import pytest
import yaml

from helpers.registry_rig import ONTOLOGY, PACKS, TENANT, make_rig
from usep.core.errors import ConfigError
from usep.events.adapters.memory import MemoryEventBus
from usep.events.catalog import Catalog
from usep.events.codec import EventPublisher
from usep.ontology.bundle import OntologyBundle
from usep.ontology.events import TOPIC, OntologyConfigCache
from usep.registry.adapters.local.store import LocalRegistryStore
from usep.registry.client import pin_and_announce, resolve_version
from usep.registry.ports import ObjectExists, RegistryError, RegistryUnavailable


@pytest.fixture
def rig(tmp_path):
    r = make_rig(tmp_path)
    r.publish_all()
    return r


def pin(rig, core="0", packs=(("org.org-reference", "0"), ("app.app-reference", "0.1.0"))):
    return rig.registry.append_pin(TENANT, core, packs, "test", "pilot pin")


def bump(rig, rel_dir: str, version: str):
    """Change a pack or the core in the Git copy and give it a new version."""
    f = rig.root / rel_dir / "pack.yml"
    data = yaml.safe_load(f.read_text(encoding="utf-8"))
    data["version"] = version
    f.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


# ---- pin policy -----------------------------------------------------------------------------------
def test_a_major_pin_takes_the_latest_minor_in_that_major_and_an_exact_pin_is_exact():
    avail = ["0.1.0", "0.2.0", "0.10.1", "1.0.0", "1.3.2"]
    assert resolve_version("0", avail, "latest_minor_in_major", "x") == "0.10.1"
    assert resolve_version("1", avail, "latest_minor_in_major", "x") == "1.3.2"
    assert resolve_version("0.2.0", avail, "latest_minor_in_major", "x") == "0.2.0"
    with pytest.raises(RegistryError, match="only a major"):
        resolve_version("1", avail, "exact", "x")
    with pytest.raises(RegistryError, match="not published"):
        resolve_version("0.3.0", avail, "exact", "x")
    with pytest.raises(RegistryError, match="no published version in major 2"):
        resolve_version("2", avail, "latest_minor_in_major", "x")


def test_a_pin_must_be_a_major_or_an_exact_version(rig):
    with pytest.raises(RegistryError, match="major version"):
        rig.registry.append_pin(TENANT, "0.2", [], "t", "")
    with pytest.raises(RegistryError, match="major version"):
        rig.registry.append_pin(TENANT, "0", [("app.app-reference", ">=0.1.0")], "t", "")


def test_pins_are_append_only_and_the_latest_is_in_force(rig):
    first = pin(rig)
    second = pin(rig, core="0.2.0")
    assert (first.seq, second.seq) == (1, 2)
    assert rig.registry.current_pin(TENANT).core == "0.2.0" and len(rig.registry.pin_history(TENANT)) == 2
    with pytest.raises(ObjectExists):
        rig.store.put_if_absent(f"pins/{TENANT}/0000000001.json", b"{}")


def test_a_new_minor_is_picked_up_by_a_major_pin(rig):
    pin(rig)
    assert "org.org-reference@0.1.0" in rig.client().load(TENANT).refs
    bump(rig, "packs/org/org-reference", "0.2.0")
    rig.publish("org.org-reference")
    assert "org.org-reference@0.2.0" in rig.client().load(TENANT).refs


# ---- verified load --------------------------------------------------------------------------------
def test_the_verified_checkout_loads_under_require_signed_with_the_git_digest(rig):
    pin(rig)
    result = rig.client().load(TENANT)
    git = OntologyBundle.load(rig.root, PACKS, allow_reference=True)
    assert result.bundle.pins.digest == git.pins.digest and not result.from_last_good
    assert set(result.checkout.releases.values()) == {"dev-1"}
    again = OntologyBundle.load(result.checkout.root, PACKS, allow_reference=True, require_signed=True)
    assert again.pins.digest == git.pins.digest                                  # found through the process record


def test_require_signed_refuses_a_plain_git_folder(rig):
    with pytest.raises(ConfigError, match="not signed"):
        OntologyBundle.load(rig.root, PACKS, allow_reference=True, require_signed=True)
    with pytest.raises(ConfigError, match="not signed"):
        OntologyBundle.load(ONTOLOGY, PACKS, allow_reference=True, require_signed=True)


def test_a_file_changed_in_the_checkout_after_verification_fails_the_load(rig):
    pin(rig)
    result = rig.client().load(TENANT)
    f = result.checkout.root / "core" / "vocabularies.yml"
    f.write_text(f.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="tampered"):
        OntologyBundle.load(result.checkout.root, PACKS, allow_reference=True, require_signed=True)
    assert rig.client().load(TENANT).bundle.pins.digest == result.bundle.pins.digest   # the client rebuilds its cache


def test_an_unverified_file_or_pack_added_to_the_checkout_fails_the_load(rig):
    pin(rig)
    root = rig.client().load(TENANT).checkout.root
    (root / "templates" / "extra.yml").write_text("id: extra\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="in no verified release"):
        OntologyBundle.load(root, PACKS, allow_reference=True, require_signed=True)
    (root / "templates" / "extra.yml").unlink()
    shutil.copytree(rig.root / "packs" / "industry" / "retail-reference", root / "packs" / "industry" / "retail-reference")
    with pytest.raises(ConfigError, match="not signed"):                        # a pack the client did not verify
        OntologyBundle.load(root, [*PACKS, "industry.retail-reference"], allow_reference=True, require_signed=True)


def test_a_tampered_file_in_the_registry_fails_closed(rig):
    pin(rig)
    key = "releases/core/0.3.0/files/core/concepts.yml"
    rig.store.objects[key] = rig.store.objects[key] + b"\n# injected\n"
    with pytest.raises(RegistryError, match="tampered"):
        rig.client().load(TENANT)


def test_a_tampered_manifest_fails_closed(rig):
    pin(rig)
    key = "releases/app.app-reference/0.1.0/manifest.json"
    manifest = json.loads(rig.store.objects[key])
    manifest["reference_only"] = False
    from usep.registry.manifest import canonical
    rig.store.objects[key] = canonical(manifest)
    with pytest.raises(RegistryError, match="covers another manifest"):
        rig.client().load(TENANT)


def test_a_missing_release_or_file_fails_closed(rig):
    pin(rig, packs=(("app.app-reference", "0.9.0"),))
    with pytest.raises(RegistryError, match="not published"):
        rig.client().load(TENANT)
    pin(rig)
    del rig.store.objects["releases/core/0.3.0/files/core/concepts.yml"]
    with pytest.raises(RegistryError, match="missing"):
        rig.client().load(TENANT)


@pytest.mark.parametrize("change, reason", [
    (lambda rows: rows[0].update(status="revoked"), "revoked"),
    (lambda rows: rows[0].update(not_after="2000-01-01T00:00:00.000Z"), "expired"),
    (lambda rows: rows.clear(), "unknown key"),
])
def test_a_release_whose_key_is_revoked_expired_or_unknown_fails_closed(rig, change, reason):
    pin(rig)
    change(rig.rows)
    rig.reload_trust()
    with pytest.raises(RegistryError, match=reason):
        rig.client().load(TENANT)


def test_a_reference_pack_needs_the_switch(rig):
    pin(rig)
    with pytest.raises(RegistryError, match="reference_only"):
        rig.client(allow_reference=False).load(TENANT)


def test_no_pin_fails_closed(rig):
    with pytest.raises(RegistryError, match="no ontology pin"):
        rig.client().load(TENANT)


# ---- last good ------------------------------------------------------------------------------------
def test_the_last_good_version_is_served_when_the_registry_is_unreachable(rig):
    pin(rig)
    client = rig.client()
    good = client.load(TENANT)
    rig.store.available = False
    served = client.load(TENANT)
    assert served.from_last_good and served.bundle.pins.digest == good.bundle.pins.digest
    assert "unreachable" in (client.last_error or "")


def test_the_last_good_version_is_verified_again(rig):
    pin(rig)
    client = rig.client()
    client.load(TENANT)
    rig.store.available = False
    rig.rows[0]["status"] = "revoked"
    rig.reload_trust()
    with pytest.raises(RegistryError, match="revoked"):
        client.load(TENANT)


def test_a_tampered_last_good_checkout_is_not_served(rig):
    pin(rig)
    client = rig.client()
    good = client.load(TENANT)
    rig.store.available = False
    f = good.checkout.root / "core" / "policies.yml"
    f.write_text(f.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="tampered"):
        client.load(TENANT)


def test_unreachable_with_no_last_good_fails_closed(rig):
    pin(rig)
    rig.store.available = False
    with pytest.raises(RegistryUnavailable, match="no last good"):
        rig.client().load(TENANT)


def test_a_verification_failure_does_not_fall_back_to_last_good(rig):
    pin(rig)
    client = rig.client()
    client.load(TENANT)
    key = "releases/core/0.3.0/files/core/concepts.yml"
    rig.store.objects[key] += b"\n# injected\n"
    with pytest.raises(RegistryError, match="tampered"):
        client.load(TENANT)


# ---- pin change and the release event --------------------------------------------------------------
def test_a_pin_change_records_the_pin_and_publishes_ontology_release(rig):
    catalog, bus = Catalog.load(), MemoryEventBus()
    bus.declare("consumer-a", TOPIC)
    client = rig.client()
    record, result, event_id = pin_and_announce(client, TENANT, "0", [("org.org-reference", "0"), ("app.app-reference", "0")],
                                                pinned_by="lead-ontology-engineer", reason="pilot",
                                                publisher=EventPublisher(bus, catalog))
    assert record.seq == 1 and event_id
    cache = OntologyConfigCache(TENANT, "consumer-a", client.loader_for(TENANT))
    assert cache.refresh(bus, catalog) is True and cache.current.pins.digest == result.bundle.pins.digest


def test_a_pin_that_does_not_verify_is_never_recorded(rig):
    rig.rows[0]["status"] = "revoked"
    rig.reload_trust()
    with pytest.raises(RegistryError):
        pin_and_announce(rig.client(), TENANT, "0", [], pinned_by="t", reason="")
    rig.rows[0]["status"] = "active"
    rig.reload_trust()
    assert rig.registry.current_pin(TENANT) is None


def test_the_release_watch_refuses_a_release_it_cannot_verify(rig):
    catalog, bus = Catalog.load(), MemoryEventBus()
    bus.declare("consumer-a", TOPIC)
    client = rig.client()
    _, result, _ = pin_and_announce(client, TENANT, "0", [("org.org-reference", "0"), ("app.app-reference", "0")],
                                    pinned_by="t", reason="", publisher=EventPublisher(bus, catalog))
    rig.store.objects["releases/org.org-reference/0.1.0/files/packs/org/org-reference/pack.yml"] += b"\n#x\n"
    cache = OntologyConfigCache(TENANT, "consumer-a", client.loader_for(TENANT))
    assert cache.refresh(bus, catalog) is False and "tampered" in cache.last_error


# ---- local directory store ---------------------------------------------------------------------------
def test_the_local_store_is_put_if_absent_and_refuses_unsafe_keys(tmp_path):
    store = LocalRegistryStore(tmp_path / "reg")
    assert store.put_if_absent("a/b.json", b"1") is True and store.put_if_absent("a/b.json", b"1") is False
    with pytest.raises(ObjectExists):
        store.put_if_absent("a/b.json", b"2")
    assert store.get("a/b.json") == b"1" and store.list("a/") == ["a/b.json"] and store.get("a/c") is None
    for bad in ("../x", "/abs", "a\\b", "C:/x", "a//b"):
        with pytest.raises(RegistryError, match="unsafe"):
            store.put_if_absent(bad, b"x")
    with pytest.raises(RegistryUnavailable):
        LocalRegistryStore(tmp_path / "absent").list("")


# ---- object-store adapter with an injected client ----------------------------------------------------
class _ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self):
        self.objects, self.down = {}, False

    def put_object(self, Bucket, Key, Body, IfNoneMatch):
        if self.down:
            raise _ClientError("ServiceUnavailable")
        if Key in self.objects:
            raise _ClientError("PreconditionFailed")
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise _ClientError("NoSuchKey")
        body = self.objects[Key]
        return {"Body": type("B", (), {"read": lambda self: body})()}

    def list_objects_v2(self, Bucket, Prefix, **kw):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)], "IsTruncated": False}


def test_the_object_store_adapter_is_put_if_absent_and_reports_unavailable():
    from usep.registry.adapters.s3.store import ObjectRegistryStore
    s3 = FakeS3()
    store = ObjectRegistryStore(s3, "bucket", prefix="ontology")
    assert store.put_if_absent("a/b", b"1") is True and store.put_if_absent("a/b", b"1") is False
    with pytest.raises(ObjectExists):
        store.put_if_absent("a/b", b"2")
    assert store.get("a/b") == b"1" and store.get("a/c") is None and store.list("a/") == ["a/b"]
    assert list(s3.objects) == ["ontology/a/b"]
    s3.down = True
    with pytest.raises(RegistryUnavailable):
        store.put_if_absent("a/d", b"x")
