"""A checkout the registry client has verified, and the check the loader runs against it (`ontology.require_signed`).

The client records each checkout it materialised from verified releases. `OntologyBundle.load(..., require_signed=True)`
accepts a folder only through such a record, and re-hashes at load time every file it reads: each must be in a verified
release with the same SHA-256, every verified file of the loaded core and packs must be there, and the core and pack
versions must be the verified ones. A file changed on disk after verification therefore fails the load [P] (S5-24).
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from usep.core.errors import ConfigError


@dataclass(frozen=True)
class VerifiedPack:
    id: str
    version: str
    level: str
    prefix: str                                          # packs/<folder>/<name>/


@dataclass(frozen=True)
class VerifiedCheckout:
    root: Path
    core_version: str
    packs: tuple[VerifiedPack, ...]
    files: Mapping[str, str]                             # relative path -> SHA-256 of the LF-normalised bytes
    releases: Mapping[str, str]                          # ref -> key id that verified it

    def confirm(self, root: Path, core_version: str, packs: Sequence[tuple[str, str, str]], files: Mapping[str, str]) -> None:
        """Raise ConfigError unless the load matches this verified checkout. `packs` are (id, version, prefix)."""
        if Path(root).resolve() != self.root.resolve():
            raise ConfigError(f"ontology at {root} is not the verified checkout {self.root}")
        if core_version != self.core_version:
            raise ConfigError(f"core {core_version} is not the verified core {self.core_version}")
        known = {(p.id, p.version, p.prefix) for p in self.packs}
        for pack in packs:
            if tuple(pack) not in known:
                raise ConfigError(f"pack {pack[0]}@{pack[1]} is not signed: it is not a verified release in this checkout")
        for path, digest in files.items():
            want = self.files.get(path)
            if want is None:
                raise ConfigError(f"ontology file {path} is not signed: it is in no verified release")
            if want != digest:
                raise ConfigError(f"ontology file {path} changed after verification (tampered)")
        covered = ("core/", "templates/", "shapes/", *(p[2] for p in packs))
        missing = sorted(p for p in self.files if p.startswith(covered) and p not in files)
        if missing:
            raise ConfigError(f"verified ontology file {missing[0]} is missing from the checkout")


_LOCK = threading.Lock()
_VERIFIED: dict[Path, VerifiedCheckout] = {}


def register(checkout: VerifiedCheckout) -> None:
    with _LOCK:
        _VERIFIED[checkout.root.resolve()] = checkout


def lookup(root: str | Path) -> VerifiedCheckout | None:
    with _LOCK:
        return _VERIFIED.get(Path(root).resolve())
