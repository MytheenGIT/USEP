"""`python -m usep.registry`: build, sign, publish, pin and verify ontology releases with the local adapters.

  keygen  --key FILE --key-id ID [--not-after ISO]       new development P-256 key; prints the trust store row
  build   --ontology DIR --id core|PACK --out DIR        pack CI, then the release (manifest.json and files/)
  sign    --release DIR --key FILE --key-id ID           adds signatures/<key id>.json (development key)
  publish --release DIR --registry DIR --trust-store F   refuses an unsigned or untrusted release
  pin     --registry DIR --trust-store F --cache DIR --tenant T --core V [--pack ID@V ...]
  verify  --registry DIR --trust-store F --cache DIR --tenant T
  list    --registry DIR --trust-store F --id ID
  release --ontology DIR --registry DIR --trust-store F --cache DIR --tenant T --key FILE --key-id ID --pack ID ...
          one step for a development setup: pack CI, then build, sign and publish core and each pack, then pin the
          tenant to exactly those versions and verify the checkout (the release pipeline is not built, OI-128 b)

Production signs through the KMS adapter (`adapters/kms`, `pack.signing_key_ref`) from the release pipeline, which is
not built; this CLI signs with a local key file only. Exit 0 on success, 1 on any refusal (the reason is printed).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Sequence

import yaml

from usep.core.clock import SystemClock
from usep.registry.manifest import Release, build_release, canonical, safe_path
from usep.registry.ports import RegistryError
from usep.registry.registry import Registry
from usep.registry.trust import TrustStore, sign_manifest, trust_entry


def _write_release(release: Release, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_bytes(release.manifest_bytes)
    for path, data in release.files.items():
        target = out / "files" / safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _read_release(folder: Path) -> tuple[Release, list[bytes]]:
    manifest_bytes = (folder / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if canonical(manifest) != manifest_bytes:
        raise RegistryError("manifest.json is not canonical JSON")
    files = {e["path"]: (folder / "files" / safe_path(e["path"])).read_bytes() for e in manifest["files"]}
    sigs = [p.read_bytes() for p in sorted((folder / "signatures").glob("*.json"))] if (folder / "signatures").is_dir() else []
    return Release(manifest, files), sigs


def _registry(args: argparse.Namespace) -> Registry:
    from usep.registry.adapters.ecdsa.keys import EcdsaVerifier
    from usep.registry.adapters.local.store import LocalRegistryStore

    root = Path(args.registry)
    root.mkdir(parents=True, exist_ok=True)
    return Registry(LocalRegistryStore(root), TrustStore.load(args.trust_store), EcdsaVerifier(), SystemClock())


def _client(args: argparse.Namespace):
    from usep.registry.client import RegistryClient

    return RegistryClient(_registry(args), args.cache, pin_policy=args.pin_policy, allow_reference=args.allow_reference)


def _pack_ci(ontology: Path) -> None:
    script = ontology / "tools" / "check_ontology.py"
    if not script.is_file():
        raise RegistryError(f"pack CI not found at {script}; pass --skip-ci only for a folder already checked")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    if done.returncode != 0:                                  # pack.conflict_policy fail (LLD 2.3): no release
        raise RegistryError("pack CI failed, no release built:\n" + done.stdout + done.stderr)


def cmd_keygen(args: argparse.Namespace) -> int:
    from usep.registry.adapters.ecdsa.keys import generate_key_file

    public = generate_key_file(args.key)
    print(yaml.safe_dump({"keys": [trust_entry(args.key_id, public, not_after=args.not_after)]}, sort_keys=False))
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    ontology = Path(args.ontology)
    if not args.skip_ci:
        _pack_ci(ontology)
    release = build_release(ontology, args.id, source_commit=args.source_commit)
    _write_release(release, Path(args.out))
    print(f"built {release.ref} digest {release.manifest['digest']} ({len(release.files)} files)")
    return 0


def cmd_sign(args: argparse.Namespace) -> int:
    from usep.registry.adapters.ecdsa.keys import LocalKeySigner

    folder = Path(args.release)
    release, _ = _read_release(folder)
    doc = sign_manifest(release.ref, release.manifest_digest, LocalKeySigner(args.key, args.key_id), SystemClock().iso())
    (folder / "signatures").mkdir(exist_ok=True)
    (folder / "signatures" / f"{safe_path(args.key_id)}.json").write_bytes(doc)
    print(f"signed {release.ref} with {args.key_id}")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    release, sigs = _read_release(Path(args.release))
    new = _registry(args).publish(release, sigs)
    print(f"{'published' if new else 'already published'} {release.ref}")
    return 0


def cmd_pin(args: argparse.Namespace) -> int:
    from usep.ontology.events import release_body
    from usep.registry.client import pin_and_announce

    packs = []
    for ref in args.pack or []:
        pack_id, sep, version = ref.partition("@")
        if not sep:
            raise RegistryError(f"--pack takes ID@VERSION, got {ref!r}")
        packs.append((pack_id, version))
    record, result, _ = pin_and_announce(_client(args), args.tenant, args.core, packs, pinned_by=args.by, reason=args.reason)
    print(f"pinned {args.tenant} seq {record.seq}: {', '.join(result.refs)}")
    # No bus here: the body the release pipeline publishes on `ontology.release` (usep.ontology.events.publish_release).
    print(json.dumps(release_body(result.bundle, args.tenant, SystemClock()), sort_keys=True))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    """Build, sign and publish core and each named pack, then pin the tenant to those exact versions (development)."""
    from usep.registry.adapters.ecdsa.keys import LocalKeySigner

    ontology = Path(args.ontology)
    if not args.skip_ci:
        _pack_ci(ontology)
    registry = _registry(args)
    signer = LocalKeySigner(args.key, args.key_id)
    refs: dict[str, str] = {}
    for rid in ["core", *args.pack]:
        release = build_release(ontology, rid, source_commit=args.source_commit)
        doc = sign_manifest(release.ref, release.manifest_digest, signer, SystemClock().iso())
        new = registry.publish(release, [doc])
        refs[rid] = str(release.manifest["version"])
        print(f"{'published' if new else 'already published'} {release.ref}")
    args.core = refs["core"]
    args.pack = [f"{rid}@{version}" for rid, version in refs.items() if rid != "core"]
    return cmd_pin(args)


def cmd_verify(args: argparse.Namespace) -> int:
    result = _client(args).load(args.tenant)
    print(f"verified {args.tenant}: {', '.join(result.refs)} digest {result.bundle.pins.digest}"
          + (f" ({result.note})" if result.from_last_good else ""))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    for version in _registry(args).list_versions(args.id):
        print(version)
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m usep.registry", description="Ontology registry and pack signing (C-06, C-07)")
    sub = p.add_subparsers(dest="command", required=True)

    def reg(sp: argparse.ArgumentParser, client: bool = False) -> None:
        sp.add_argument("--registry", required=True)
        sp.add_argument("--trust-store", required=True)
        if client:
            sp.add_argument("--cache", required=True)
            sp.add_argument("--tenant", required=True)
            sp.add_argument("--pin-policy", default="latest_minor_in_major")
            sp.add_argument("--allow-reference", action="store_true")

    k = sub.add_parser("keygen"); k.add_argument("--key", required=True); k.add_argument("--key-id", required=True)
    k.add_argument("--not-after"); k.set_defaults(func=cmd_keygen)
    b = sub.add_parser("build"); b.add_argument("--ontology", required=True); b.add_argument("--id", required=True)
    b.add_argument("--out", required=True); b.add_argument("--source-commit"); b.add_argument("--skip-ci", action="store_true")
    b.set_defaults(func=cmd_build)
    s = sub.add_parser("sign"); s.add_argument("--release", required=True); s.add_argument("--key", required=True)
    s.add_argument("--key-id", required=True); s.set_defaults(func=cmd_sign)
    pub = sub.add_parser("publish"); pub.add_argument("--release", required=True); reg(pub); pub.set_defaults(func=cmd_publish)
    pin = sub.add_parser("pin"); reg(pin, client=True); pin.add_argument("--core", required=True)
    pin.add_argument("--pack", action="append"); pin.add_argument("--by", default="cli")
    pin.add_argument("--reason", default=""); pin.set_defaults(func=cmd_pin)
    rl = sub.add_parser("release"); reg(rl, client=True); rl.add_argument("--ontology", required=True)
    rl.add_argument("--key", required=True); rl.add_argument("--key-id", required=True)
    rl.add_argument("--pack", action="append", default=[]); rl.add_argument("--by", default="cli")
    rl.add_argument("--reason", default="release"); rl.add_argument("--source-commit"); rl.add_argument("--skip-ci", action="store_true")
    rl.set_defaults(func=cmd_release)
    v = sub.add_parser("verify"); reg(v, client=True); v.set_defaults(func=cmd_verify)
    ls = sub.add_parser("list"); reg(ls); ls.add_argument("--id", required=True); ls.set_defaults(func=cmd_list)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except (RegistryError, OSError, ValueError, KeyError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
