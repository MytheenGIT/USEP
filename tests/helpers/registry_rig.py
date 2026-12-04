"""Test rig for the ontology registry: a copy of the ontology, development keys in a temporary folder, a memory store.

Keys are generated per test run under pytest's tmp_path; no private key is ever written inside the repository.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from usep.core.clock import FakeClock, to_iso
from usep.registry.adapters.ecdsa.keys import EcdsaVerifier, LocalKeySigner, generate_key_file
from usep.registry.adapters.memory.store import MemoryRegistryStore
from usep.registry.client import RegistryClient
from usep.registry.manifest import build_release
from usep.registry.registry import Registry
from usep.registry.trust import TrustStore, sign_manifest, trust_entry

ONTOLOGY = Path(__file__).resolve().parents[2] / "ontology"
PACKS = ["org.org-reference", "app.app-reference"]
TENANT = "tenant-a"


def copy_ontology(dest: Path) -> Path:
    shutil.copytree(ONTOLOGY, dest, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests", "tools"))
    return dest


def new_key(folder: Path, key_id: str) -> tuple[LocalKeySigner, str]:
    path = folder / f"{key_id}.pem"
    public = generate_key_file(path)
    return LocalKeySigner(path, key_id), public


@dataclass
class Rig:
    root: Path
    tmp: Path
    clock: FakeClock
    store: MemoryRegistryStore
    signer: LocalKeySigner
    rows: list
    registry: Registry

    def trust(self) -> TrustStore:
        return TrustStore.from_dict({"keys": self.rows})

    def reload_trust(self) -> None:
        self.registry.trust = self.trust()

    def sign(self, release, signer=None) -> bytes:
        return sign_manifest(release.ref, release.manifest_digest, signer or self.signer, self.clock.iso())

    def publish(self, release_id: str, root: Path | None = None, signer=None):
        release = build_release(root or self.root, release_id)
        self.registry.publish(release, [self.sign(release, signer)])
        return release

    def publish_all(self) -> None:
        for rid in ["core", *PACKS]:
            self.publish(rid)

    def client(self, **kw) -> RegistryClient:
        kw.setdefault("allow_reference", True)
        return RegistryClient(self.registry, self.tmp / "cache", **kw)


def make_rig(tmp_path: Path, *, not_after: float | None = None) -> Rig:
    root = copy_ontology(tmp_path / "ontology")
    keys = tmp_path / "keys"
    signer, public = new_key(keys, "dev-1")
    clock = FakeClock()
    rows = [trust_entry("dev-1", public, not_after=to_iso(not_after) if not_after else None)]
    store = MemoryRegistryStore()
    registry = Registry(store, TrustStore.from_dict({"keys": rows}), EcdsaVerifier(), clock)
    return Rig(root, tmp_path, clock, store, signer, rows, registry)
