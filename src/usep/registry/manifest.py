"""A release: the exact files that define the core or one pack, and a deterministic manifest over them (C-07 output).

Proposals [P] (S5-24):
- The core release holds `core/**`, `templates/**` and `shapes/**/*.ttl`; a pack release holds its pack folder
  `packs/<level folder>/<name>/**`. These are the files the loader reads and digests (`OntologyBundle._digest`), so a
  verified checkout reproduces the loader digest of the Git tree it came from.
- Line endings are normalised to LF before hashing and the normalised bytes are what the release stores, so a Windows
  and a Linux checkout give the same release (as the loader does).
- The manifest is canonical JSON (sorted keys, no spaces, UTF-8). It lists every file with its SHA-256 and size and
  carries an overall `digest` over that list. The signature covers SHA-256 of the canonical manifest bytes.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

import yaml

from usep.registry.ports import RegistryError

FORMAT = "usep.ontology.release/1"
CORE_ID = "core"
LEVEL_FOLDER = {"industry": "industry", "organization": "org", "application": "app", "project": "project"}
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_SKIP_PARTS = {"__pycache__", ".pytest_cache", ".git"}


def canonical(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalise(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def parse_version(text: str) -> tuple[int, int, int]:
    m = _VERSION.fullmatch(str(text).strip())
    if not m:
        raise RegistryError(f"not a semantic version: {text!r}")
    return int(m[1]), int(m[2]), int(m[3])


def safe_path(path: str) -> str:
    """A relative POSIX path with no `..`, no drive, no backslash: a release can never write outside its checkout."""
    p = PurePosixPath(path)
    if not path or "\\" in path or p.is_absolute() or ":" in path or any(part in ("..", ".", "") for part in path.split("/")):
        raise RegistryError(f"unsafe path in release: {path!r}")
    return path


def allowed_prefixes(kind: str, level: str, pack_dir: str | None) -> tuple[str, ...]:
    if kind == "core":
        return ("core/", "templates/", "shapes/")
    folder = LEVEL_FOLDER.get(level)
    if folder is None or not pack_dir:
        raise RegistryError(f"pack release has unknown level {level!r} or no folder")
    return (f"packs/{folder}/{pack_dir}/",)


@dataclass(frozen=True)
class Release:
    """A built release: its manifest and the bytes of each file (normalised)."""

    manifest: Mapping[str, Any]
    files: Mapping[str, bytes]

    @property
    def ref(self) -> str:
        return f"{self.manifest['id']}@{self.manifest['version']}"

    @property
    def manifest_bytes(self) -> bytes:
        return canonical(dict(self.manifest))

    @property
    def manifest_digest(self) -> bytes:
        return hashlib.sha256(self.manifest_bytes).digest()


def files_digest(entries: list[Mapping[str, Any]]) -> str:
    return sha256_hex(canonical([{"path": e["path"], "sha256": e["sha256"], "size": e["size"]} for e in entries]))


def _collect(root: Path, base: Path, pattern: str = "*", skip_gitkeep: bool = True) -> list[Path]:
    if not base.is_dir():
        return []
    out = []
    for p in base.rglob(pattern):
        rel = p.relative_to(root)
        if not p.is_file() or _SKIP_PARTS.intersection(rel.parts) or p.suffix == ".pyc":
            continue
        if skip_gitkeep and p.name == ".gitkeep":
            continue
        out.append(p)
    return out


def find_pack_dir(root: Path, pack_id: str) -> Path:
    for manifest in sorted((root / "packs").glob("*/*/pack.yml")):
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        if str(data.get("id")) == pack_id:
            return manifest.parent
    raise RegistryError(f"pack {pack_id} not found under {root / 'packs'}")


def build_release(root: str | Path, release_id: str, *, source_commit: str | None = None) -> Release:
    """Build the release of `release_id` ("core" or a pack id) from an ontology folder (a Git checkout)."""
    root = Path(root)
    if release_id == CORE_ID:
        pdir = root / "core"
        if not (pdir / "pack.yml").is_file():
            raise RegistryError(f"no core ontology at {pdir}")
        paths = _collect(root, root / "core") + _collect(root, root / "templates") + _collect(root, root / "shapes", "*.ttl", False)
        kind, pack_dir = "core", None
    else:
        pdir = find_pack_dir(root, release_id)
        paths = _collect(root, pdir, skip_gitkeep=False)          # the loader digests every file of a pack
        kind, pack_dir = "pack", pdir.name
    meta = yaml.safe_load((pdir / "pack.yml").read_text(encoding="utf-8")) or {}
    version = str(meta.get("version", ""))
    parse_version(version)
    level = "core" if kind == "core" else str(meta.get("level", ""))
    if kind == "pack" and LEVEL_FOLDER.get(level) != pdir.parent.name:
        raise RegistryError(f"pack {release_id}: level {level!r} does not match its folder packs/{pdir.parent.name}")
    files: dict[str, bytes] = {}
    for p in sorted(set(paths), key=lambda q: q.relative_to(root).as_posix()):
        files[safe_path(p.relative_to(root).as_posix())] = normalise(p.read_bytes())
    entries = [{"path": k, "sha256": sha256_hex(v), "size": len(v)} for k, v in files.items()]
    manifest: dict[str, Any] = {
        "format": FORMAT, "kind": kind, "id": release_id, "level": level, "version": version,
        "requires_core": meta.get("requires_core"), "reference_only": bool(meta.get("reference_only", False)),
        "pack_dir": pack_dir, "source_commit": source_commit, "files": entries, "digest": files_digest(entries),
    }
    return Release(manifest, files)


def check_manifest(manifest: Mapping[str, Any]) -> None:
    """Shape checks on a manifest read from the registry (fail closed on anything odd)."""
    if manifest.get("format") != FORMAT:
        raise RegistryError(f"unknown release format {manifest.get('format')!r}")
    kind = manifest.get("kind")
    if kind not in ("core", "pack") or (kind == "core") != (manifest.get("id") == CORE_ID):
        raise RegistryError(f"release {manifest.get('id')}: bad kind {kind!r}")
    parse_version(str(manifest.get("version", "")))
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise RegistryError(f"release {manifest.get('id')}: no files")
    prefixes = allowed_prefixes(kind, str(manifest.get("level", "")), manifest.get("pack_dir"))
    seen = set()
    for e in entries:
        path = safe_path(str(e.get("path", "")))
        if not path.startswith(prefixes):
            raise RegistryError(f"release {manifest.get('id')}: file {path} lies outside {prefixes}")
        if path in seen or not re.fullmatch(r"[0-9a-f]{64}", str(e.get("sha256", ""))):
            raise RegistryError(f"release {manifest.get('id')}: duplicate or malformed entry {path}")
        seen.add(path)
    if files_digest(entries) != manifest.get("digest"):
        raise RegistryError(f"release {manifest.get('id')}: the overall digest does not match the file list")
