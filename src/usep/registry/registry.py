"""The registry (C-06): signed immutable releases, a version index and an append-only pin map per tenant (LLD 2.3 Table 3).

Object layout in the `RegistryStore` [P]:
  releases/<id>/<version>/manifest.json          canonical manifest (written last, so a visible version is complete)
  releases/<id>/<version>/files/<path>           each defining file, LF-normalised
  releases/<id>/<version>/signatures/<key>.json  one signature document per key (write-once; rotation adds one)
  pins/<tenant_id>/<seq, 10 digits>.json         pin records, append-only; the highest sequence is in force

"Never publish an unsigned version" (LLD 2.3): `publish` refuses a release that has no signature by an active,
unexpired, trusted key, and refuses a manifest whose files do not match it. Nothing is ever overwritten.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from usep.core.clock import Clock
from usep.registry.manifest import CORE_ID, Release, canonical, check_manifest, parse_version, sha256_hex
from usep.registry.ports import ObjectExists, RegistryError, RegistryStore, SignatureVerifier
from usep.registry.trust import TrustStore, verify_signatures

PIN_FORMAT = "usep.ontology.pin/1"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PIN_VERSION = re.compile(r"^\d+(\.\d+\.\d+)?$")       # a major only, or an exact version


def _check_id(value: str, what: str) -> str:
    if not _ID.fullmatch(str(value or "")):
        raise RegistryError(f"invalid {what}: {value!r}")
    return value


def release_prefix(release_id: str, version: str) -> str:
    return f"releases/{_check_id(release_id, 'release id')}/{version}/"


@dataclass(frozen=True)
class PinRecord:
    tenant_id: str
    seq: int
    core: str
    packs: tuple[tuple[str, str], ...]             # (pack id, version or major)
    pinned_at: str
    pinned_by: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {"format": PIN_FORMAT, "tenant_id": self.tenant_id, "seq": self.seq, "core": self.core,
                "packs": [{"id": i, "version": v} for i, v in self.packs], "pinned_at": self.pinned_at,
                "pinned_by": self.pinned_by, "reason": self.reason}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PinRecord":
        if data.get("format") != PIN_FORMAT:
            raise RegistryError("unknown pin record format")
        return cls(str(data["tenant_id"]), int(data["seq"]), str(data["core"]),
                   tuple((str(p["id"]), str(p["version"])) for p in data.get("packs") or []),
                   str(data.get("pinned_at", "")), str(data.get("pinned_by", "")), str(data.get("reason", "")))


@dataclass
class FetchedRelease:
    """A release read back from the store and fully verified: signature and every file hash."""

    manifest: dict[str, Any]
    manifest_bytes: bytes
    signatures: list[bytes]
    files: dict[str, bytes]
    key_id: str
    ref: str = field(init=False)

    def __post_init__(self) -> None:
        self.ref = f"{self.manifest['id']}@{self.manifest['version']}"


def check_pin_version(version: str) -> str:
    if not _PIN_VERSION.fullmatch(str(version)):
        raise RegistryError(f"a pin gives a major version (for example 1) or an exact version (1.2.3), not {version!r}")
    return str(version)


class Registry:
    def __init__(self, store: RegistryStore, trust: TrustStore, verifier: SignatureVerifier, clock: Clock) -> None:
        self.store, self.trust, self.verifier, self.clock = store, trust, verifier, clock

    # ---- publish ---------------------------------------------------------------------------------
    def publish(self, release: Release, signatures: Sequence[bytes]) -> bool:
        """Publish a signed release. True if new, False if the same release was already published. Raises RegistryError
        for an unsigned or untrusted release, a manifest that does not match its files, or a different release under the
        same id and version (ObjectExists)."""
        manifest = dict(release.manifest)
        check_manifest(manifest)
        for entry in manifest["files"]:
            data = release.files.get(entry["path"])
            if data is None or sha256_hex(data) != entry["sha256"] or len(data) != entry["size"]:
                raise RegistryError(f"release {release.ref}: file {entry['path']} does not match the manifest")
        if set(release.files) != {e["path"] for e in manifest["files"]}:
            raise RegistryError(f"release {release.ref}: files not named in the manifest")
        verify_signatures(release.ref, release.manifest_digest, signatures, self.trust, self.verifier, self.clock.time())
        prefix = release_prefix(manifest["id"], manifest["version"])
        existing = self.store.get(prefix + "manifest.json")
        if existing is not None and existing != release.manifest_bytes:
            raise ObjectExists(f"release {release.ref} is already published with other content; publish a new version")
        if existing is not None:
            return False                       # a repeat (ECDSA signatures differ per run; add a key with add_signature)
        for path, data in sorted(release.files.items()):
            self.store.put_if_absent(prefix + "files/" + path, data)
        for doc in signatures:
            key_id = _check_id(json.loads(doc)["key_id"], "key id")
            self.store.put_if_absent(prefix + f"signatures/{key_id}.json", doc)
        return self.store.put_if_absent(prefix + "manifest.json", release.manifest_bytes)

    def add_signature(self, release_id: str, version: str, signature: bytes) -> None:
        """Counter-sign a published release (key rotation). The new signature must verify."""
        prefix = release_prefix(release_id, version)
        manifest_bytes = self.store.get(prefix + "manifest.json")
        if manifest_bytes is None:
            raise RegistryError(f"release {release_id}@{version} is not published")
        verify_signatures(f"{release_id}@{version}", hashlib.sha256(manifest_bytes).digest(), [signature], self.trust,
                          self.verifier, self.clock.time())
        key_id = _check_id(json.loads(signature)["key_id"], "key id")
        self.store.put_if_absent(prefix + f"signatures/{key_id}.json", signature)

    # ---- version index ----------------------------------------------------------------------------
    def list_versions(self, release_id: str) -> list[str]:
        prefix = f"releases/{_check_id(release_id, 'release id')}/"
        versions = set()
        for key in self.store.list(prefix):
            rest = key[len(prefix):].split("/")
            if len(rest) == 2 and rest[1] == "manifest.json":
                try:
                    parse_version(rest[0])
                except RegistryError:
                    continue
                versions.add(rest[0])
        return sorted(versions, key=parse_version)

    def fetch(self, release_id: str, version: str) -> FetchedRelease:
        """Read a release and verify it: canonical manifest, shape, signature, every file hash. Fails closed."""
        ref = f"{release_id}@{version}"
        prefix = release_prefix(release_id, version)
        manifest_bytes = self.store.get(prefix + "manifest.json")
        if manifest_bytes is None:
            raise RegistryError(f"release {ref} is not in the registry")
        manifest = verify_manifest_bytes(manifest_bytes, release_id, version)
        sig_keys = self.store.list(prefix + "signatures/")
        signatures = [b for b in (self.store.get(k) for k in sig_keys) if b is not None]
        key_id = verify_signatures(ref, hashlib.sha256(manifest_bytes).digest(), signatures, self.trust, self.verifier,
                                   self.clock.time())
        files: dict[str, bytes] = {}
        for entry in manifest["files"]:
            data = self.store.get(prefix + "files/" + entry["path"])
            if data is None:
                raise RegistryError(f"release {ref}: file {entry['path']} is missing")
            if sha256_hex(data) != entry["sha256"] or len(data) != entry["size"]:
                raise RegistryError(f"release {ref}: file {entry['path']} does not match its signed hash (tampered)")
            files[entry["path"]] = data
        return FetchedRelease(manifest, manifest_bytes, signatures, files, key_id)

    # ---- pins -------------------------------------------------------------------------------------
    def pin_history(self, tenant_id: str) -> list[PinRecord]:
        prefix = f"pins/{_check_id(tenant_id, 'tenant id')}/"
        out = []
        for key in self.store.list(prefix):
            raw = self.store.get(key)
            if raw is None:
                continue
            record = PinRecord.from_dict(json.loads(raw))
            if record.tenant_id != tenant_id or f"{record.seq:010d}.json" != key[len(prefix):]:
                raise RegistryError(f"pin record {key} does not match its place")   # a copied or edited record
            out.append(record)
        return sorted(out, key=lambda r: r.seq)

    def current_pin(self, tenant_id: str) -> PinRecord | None:
        history = self.pin_history(tenant_id)
        return history[-1] if history else None

    def append_pin(self, tenant_id: str, core: str, packs: Iterable[tuple[str, str]], pinned_by: str, reason: str) -> PinRecord:
        """Record a new pin for the tenant (append-only; an earlier record is never changed)."""
        _check_id(tenant_id, "tenant id")
        check_pin_version(core)
        pack_list = tuple((_check_id(i, "pack id"), check_pin_version(v)) for i, v in packs)
        if len({i for i, _ in pack_list}) != len(pack_list) or any(i == CORE_ID for i, _ in pack_list):
            raise RegistryError("a pin names each pack once and does not name the core as a pack")
        for _ in range(5):                                         # a concurrent append takes the sequence: try the next
            history = self.pin_history(tenant_id)
            seq = (history[-1].seq + 1) if history else 1
            record = PinRecord(tenant_id, seq, core, pack_list, self.clock.iso(), pinned_by, reason)
            try:
                self.store.put_if_absent(f"pins/{tenant_id}/{seq:010d}.json", canonical(record.as_dict()))
                return record
            except ObjectExists:
                continue
        raise RegistryError(f"could not append a pin for {tenant_id}: too many concurrent writers")


def verify_manifest_bytes(manifest_bytes: bytes, release_id: str, version: str) -> dict[str, Any]:
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RegistryError(f"release {release_id}@{version}: unreadable manifest") from exc
    if not isinstance(manifest, dict) or canonical(manifest) != manifest_bytes:
        raise RegistryError(f"release {release_id}@{version}: manifest is not canonical JSON")
    check_manifest(manifest)
    if manifest["id"] != release_id or manifest["version"] != version:
        raise RegistryError(f"release {release_id}@{version}: manifest names {manifest['id']}@{manifest['version']}")
    return manifest
