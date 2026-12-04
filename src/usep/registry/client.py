"""Registry client: resolve a tenant's pins, fetch and verify each release, materialise a verified checkout, load it.

LLD 2.3 Table 3 (C-06): serve the last good version; never use an unsigned one. HLD 6.1: a tenant pins exact versions.
Proposals [P] (S5-24):
- Pin policy (`ontology.default_pin_policy`): `latest_minor_in_major` (default) resolves a major-only pin to the highest
  published version in that major; an exact pin (1.2.3) is always exact. `exact` refuses a major-only pin.
- Fail closed: a bad signature, an unknown, revoked or expired key, a tampered or missing file, a missing release, a
  release that does not fit (a pack outside its folder, a core it does not accept, a reference pack not allowed) raise
  RegistryError and nothing new is served. Only an unreachable registry (RegistryUnavailable) falls back to the last
  good checkout, and that checkout is verified again (signatures against today's trust store, every file re-hashed).
- The checkout lives in a local cache folder named after the release set; the loader re-hashes it on every load.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from usep.core.clock import Clock
from usep.ontology.bundle import OntologyBundle, satisfies
from usep.registry.manifest import CORE_ID, LEVEL_FOLDER, canonical, parse_version, safe_path, sha256_hex
from usep.registry.ports import RegistryError, RegistryUnavailable
from usep.registry.registry import FetchedRelease, PinRecord, Registry, verify_manifest_bytes
from usep.registry.trust import verify_signatures
from usep.registry.verified import VerifiedCheckout, VerifiedPack, register

log = logging.getLogger("usep.registry")
PIN_POLICIES = ("latest_minor_in_major", "exact")


@dataclass(frozen=True)
class LoadResult:
    bundle: OntologyBundle
    checkout: VerifiedCheckout
    refs: tuple[str, ...]
    from_last_good: bool
    note: str | None = None


def resolve_version(pin: str, available: Sequence[str], policy: str, what: str) -> str:
    """The version a pin selects from the published `available` versions."""
    if policy not in PIN_POLICIES:
        raise RegistryError(f"unknown ontology.default_pin_policy {policy!r}; use one of {PIN_POLICIES}")
    if "." in pin:
        parse_version(pin)
        if pin not in available:
            raise RegistryError(f"{what}@{pin} is pinned but not published")
        return pin
    if policy == "exact":
        raise RegistryError(f"{what}: pin {pin!r} gives only a major and ontology.default_pin_policy is exact")
    major = int(pin)
    candidates = [v for v in available if parse_version(v)[0] == major]
    if not candidates:
        raise RegistryError(f"{what}: no published version in major {major}")
    return max(candidates, key=parse_version)


class RegistryClient:
    def __init__(self, registry: Registry, cache_dir: str | Path, *, pin_policy: str = "latest_minor_in_major",
                 allow_reference: bool = False) -> None:
        if pin_policy not in PIN_POLICIES:
            raise RegistryError(f"unknown ontology.default_pin_policy {pin_policy!r}; use one of {PIN_POLICIES}")
        self.registry, self.cache = registry, Path(cache_dir)
        self.pin_policy, self.allow_reference = pin_policy, allow_reference
        self.last_error: str | None = None

    @property
    def clock(self) -> Clock:
        return self.registry.clock

    # ---- resolve ----------------------------------------------------------------------------------
    def resolve(self, pin: PinRecord) -> list[tuple[str, str]]:
        """(release id, version) for the core and each pinned pack, core first."""
        out = [(CORE_ID, resolve_version(pin.core, self.registry.list_versions(CORE_ID), self.pin_policy, CORE_ID))]
        for pack_id, version in pin.packs:
            out.append((pack_id, resolve_version(version, self.registry.list_versions(pack_id), self.pin_policy, pack_id)))
        return out

    # ---- load -------------------------------------------------------------------------------------
    def load(self, tenant_id: str) -> LoadResult:
        """The tenant's pinned ontology from verified releases; the last good checkout if the registry is unreachable."""
        try:
            pin = self.registry.current_pin(tenant_id)
            if pin is None:
                raise RegistryError(f"tenant {tenant_id} has no ontology pin")
            fetched = [self.registry.fetch(i, v) for i, v in self.resolve(pin)]
        except RegistryUnavailable as exc:
            self.last_error = f"registry unreachable: {exc}"
            log.warning("ontology registry unreachable, serving the last good version: %s", exc)
            return self._last_good(tenant_id, str(exc))
        result = self._materialise_and_load(fetched)
        self._remember(tenant_id, result)
        self.last_error = None
        return result

    def load_refs(self, refs: Iterable[str]) -> LoadResult:
        """Load exact `<id>@<version>` refs (the core among them), verified. No fallback: used to check a release."""
        fetched = []
        for ref in refs:
            release_id, _, version = ref.partition("@")
            fetched.append(self.registry.fetch(release_id, version))
        return self._materialise_and_load(fetched)

    def loader_for(self, tenant_id: str) -> Callable[[list[str]], OntologyBundle]:
        """A loader for `OntologyConfigCache`: the event names packs; the core comes from the tenant's current pin."""
        def load(pack_refs: list[str]) -> OntologyBundle:
            pin = self.registry.current_pin(tenant_id)
            if pin is None:
                raise RegistryError(f"tenant {tenant_id} has no ontology pin")
            core = resolve_version(pin.core, self.registry.list_versions(CORE_ID), self.pin_policy, CORE_ID)
            return self.load_refs([f"{CORE_ID}@{core}", *pack_refs]).bundle
        return load

    # ---- verify the set and materialise -------------------------------------------------------------
    def _check_set(self, fetched: Sequence[FetchedRelease]) -> None:
        cores = [f for f in fetched if f.manifest["kind"] == "core"]
        if len(cores) != 1:
            raise RegistryError("a checkout needs exactly one core release")
        core_version = cores[0].manifest["version"]
        seen_paths: dict[str, str] = {}
        seen_ids: set[str] = set()
        for f in fetched:
            if f.manifest["id"] in seen_ids:
                raise RegistryError(f"release {f.manifest['id']} named twice")
            seen_ids.add(f.manifest["id"])
            if f.manifest["kind"] == "pack":
                if not satisfies(core_version, str(f.manifest.get("requires_core") or "")):
                    raise RegistryError(f"pack {f.ref} needs core {f.manifest.get('requires_core')}, pinned core is {core_version}")
                if f.manifest.get("reference_only") and not self.allow_reference:
                    raise RegistryError(f"pack {f.ref} is reference_only; set ontology.allow_reference_packs to use it")
            for path in f.files:
                if path in seen_paths:
                    raise RegistryError(f"file {path} is in both {seen_paths[path]} and {f.ref}")
                seen_paths[path] = f.ref

    def _materialise_and_load(self, fetched: Sequence[FetchedRelease]) -> LoadResult:
        self._check_set(fetched)
        name = sha256_hex(canonical(sorted([f.ref, sha256_hex(f.manifest_bytes)] for f in fetched)))[:32]
        base = self.cache / "checkouts" / name
        tree = base / "tree"
        files = {p: d for f in fetched for p, d in f.files.items()}
        if not (base.is_dir() and _tree_matches(tree, files)):
            if base.exists():
                shutil.rmtree(base)                                 # our own cache, damaged or partial: rebuild it
            self._write_checkout(base, fetched, files)
        checkout = _checkout_of(tree, fetched)
        return LoadResult(self._load_bundle(checkout, fetched), checkout, tuple(f.ref for f in fetched), False)

    def _write_checkout(self, base: Path, fetched: Sequence[FetchedRelease], files: dict[str, bytes]) -> None:
        base.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=base.parent, prefix=".tmp-"))
        try:
            for path, data in files.items():
                target = tmp / "tree" / safe_path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            for f in fetched:
                rdir = tmp / "releases" / f.ref
                (rdir / "signatures").mkdir(parents=True, exist_ok=True)
                (rdir / "manifest.json").write_bytes(f.manifest_bytes)
                for i, sig in enumerate(f.signatures):
                    (rdir / "signatures" / f"{i:03d}.json").write_bytes(sig)
            os.replace(tmp, base)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
            if not (base.is_dir() and _tree_matches(base / "tree", files)):
                raise

    def _load_bundle(self, checkout: VerifiedCheckout, fetched: Sequence[FetchedRelease]) -> OntologyBundle:
        register(checkout)
        pack_ids = [f.manifest["id"] for f in fetched if f.manifest["kind"] == "pack"]
        return OntologyBundle.load(checkout.root, pack_ids, allow_reference=self.allow_reference, require_signed=True,
                                   verification=checkout)

    # ---- last good --------------------------------------------------------------------------------
    def _pointer(self, tenant_id: str) -> Path:
        return self.cache / "tenants" / f"{safe_path(tenant_id)}.json"

    def _remember(self, tenant_id: str, result: LoadResult) -> None:
        pointer = self._pointer(tenant_id)
        pointer.parent.mkdir(parents=True, exist_ok=True)
        tmp = pointer.with_suffix(".tmp")
        tmp.write_text(json.dumps({"checkout": result.checkout.root.parent.name, "refs": list(result.refs),
                                   "digest": result.bundle.pins.digest, "at": self.clock.iso()}), encoding="utf-8")
        os.replace(tmp, pointer)

    def _last_good(self, tenant_id: str, why: str) -> LoadResult:
        pointer = self._pointer(tenant_id)
        if not pointer.is_file():
            raise RegistryUnavailable(f"registry unreachable and no last good ontology for {tenant_id}: {why}")
        record = json.loads(pointer.read_text(encoding="utf-8"))
        base = self.cache / "checkouts" / safe_path(str(record["checkout"]))
        fetched = []
        for ref in record["refs"]:
            release_id, _, version = ref.partition("@")
            rdir = base / "releases" / safe_path(ref)
            manifest_bytes = (rdir / "manifest.json").read_bytes() if (rdir / "manifest.json").is_file() else None
            if manifest_bytes is None:
                raise RegistryError(f"last good ontology for {tenant_id}: release {ref} is missing from the cache")
            manifest = verify_manifest_bytes(manifest_bytes, release_id, version)
            sigs = [p.read_bytes() for p in sorted((rdir / "signatures").glob("*.json"))]
            key_id = verify_signatures(ref, hashlib.sha256(manifest_bytes).digest(), sigs, self.registry.trust,
                                       self.registry.verifier, self.clock.time())
            fetched.append(FetchedRelease(manifest, manifest_bytes, sigs, {}, key_id))
        checkout = _checkout_of(base / "tree", fetched)
        bundle = self._load_bundle(checkout, fetched)                # re-hashes every file against the signed manifests
        if bundle.pins.digest != record.get("digest"):
            raise RegistryError(f"last good ontology for {tenant_id} does not reproduce its digest")
        return LoadResult(bundle, checkout, tuple(record["refs"]), True, f"serving last good version: {why}")


def _tree_matches(tree: Path, files: dict[str, bytes]) -> bool:
    if not tree.is_dir():
        return False
    present = {p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()}
    if present != set(files):
        return False
    return all((tree / p).read_bytes() == d for p, d in files.items())


def _checkout_of(tree: Path, fetched: Sequence[FetchedRelease]) -> VerifiedCheckout:
    core = next(f for f in fetched if f.manifest["kind"] == "core")
    packs = []
    hashes: dict[str, str] = {}
    for f in fetched:
        hashes.update({e["path"]: e["sha256"] for e in f.manifest["files"]})
        m = f.manifest
        if m["kind"] == "pack":
            packs.append(VerifiedPack(m["id"], m["version"], m["level"], f"packs/{LEVEL_FOLDER[m['level']]}/{m['pack_dir']}/"))
    return VerifiedCheckout(tree, core.manifest["version"], tuple(packs), hashes, {f.ref: f.key_id for f in fetched})


def pin_and_announce(client: RegistryClient, tenant_id: str, core: str, packs: Sequence[tuple[str, str]], *,
                     pinned_by: str, reason: str, publisher: Any = None) -> tuple[PinRecord, LoadResult, str | None]:
    """Check that the new pin resolves to verified releases that load, record it (append-only), then publish an
    `ontology.release` event (LLD v0.3 L-26) when a publisher is given. A pin that does not verify is never recorded."""
    from usep.ontology.events import publish_release

    registry = client.registry
    probe = PinRecord(tenant_id, 0, core, tuple(packs), "", pinned_by, reason)
    result = client.load_refs(f"{i}@{v}" for i, v in client.resolve(probe))
    record = registry.append_pin(tenant_id, core, packs, pinned_by, reason)
    event_id = publish_release(publisher, result.bundle, tenant_id, registry.clock) if publisher is not None else None
    return record, result, event_id
