"""Ontology snapshot (Stage D): the graph built from one normalize batch, written as immutable files in S3.

Layout:  ontology/<tenant>/<stamp>/{entities.jsonl, edges.jsonl, manifest.json}   (one snapshot per tenant per run)

  entities.jsonl  one graph node per line, sorted by id
  edges.jsonl     one graph link per line, sorted by (source, relation, target)
  manifest.json   tenant, stamp, the normalize batches the graph was built from, pins, ontology digest, counts,
                  SHA-256 and size of each file, and the digest of every entity event the graph was built from

Every object is written with put_if_absent, so a snapshot is never overwritten. The stamp (UTC, to the microsecond) is
the only thing that differs between two runs over the same input, apart from `recorded_at` on each record, which is the
run time. Compare snapshots by entity id and attributes, not by file hash.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from usep.adapters.s3.snapshot_store import S3SnapshotStore
from usep.pipeline.topics import NORMALIZED_OBJECT


def stamp_now() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def batches(events: Iterable[Mapping[str, Any]], tenant: str) -> dict[str, list[Mapping[str, Any]]]:
    """Entity events grouped by the normalize batch they came from. An event's snapshot_ref names the object it was
    built from; events not built from a normalize object are left out of snapshots."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for ev in events:
        payload = ev.get("payload") if isinstance(ev, Mapping) else None
        match = NORMALIZED_OBJECT.search(str((payload or {}).get("snapshot_ref", "")))
        if match and match["tenant"] == tenant:
            groups.setdefault(match["nid"], []).append(ev)
    return groups


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _jsonl(rows: list[Any]) -> bytes:
    return b"".join(_canonical(r) + b"\n" for r in rows)


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def write_snapshot(s3: Any, bucket: str, tenant: str, graph: Mapping[str, Any], *, batches: list[str],
                   pins: list[str], ontology_digest: str, events: list[Mapping[str, Any]], stamp: str) -> str:
    """Write one tenant snapshot. `graph` is the Graphify dict (`to_graphify`). Returns the folder prefix."""
    nodes = sorted(graph["nodes"], key=lambda n: str(n["id"]))
    links = sorted(graph["links"], key=lambda e: (str(e["source"]), str(e["relation"]), str(e["target"])))
    files = {"entities.jsonl": _jsonl(nodes), "edges.jsonl": _jsonl(links)}
    manifest = {
        "tenant_id": tenant,
        "stamp": stamp,
        "batches": sorted(batches),
        "pins": sorted(pins),
        "ontology_digest": ontology_digest,
        "counts": {"entities": len(nodes), "edges": len(links), "input_events": len(events)},
        "files": {name: {"sha256": _sha256(body), "bytes": len(body)} for name, body in files.items()},
        "inputs": sorted(({"event_id": str(ev.get("event_id", "")), "sha256": _sha256(_canonical(ev))} for ev in events),
                         key=lambda d: d["sha256"]),
    }
    base = f"ontology/{tenant}/{stamp}"
    store = S3SnapshotStore(s3, bucket)
    for name, body in files.items():
        store.put_if_absent(f"{base}/{name}", body)
    store.put_if_absent(f"{base}/manifest.json", _canonical(manifest) + b"\n")
    return f"{base}/"


def write_tenant_snapshot(s3: Any, bucket: str, tenant: str, view: Any, events: list[Mapping[str, Any]], *,
                          pins: list[str], stamp: str) -> list[str]:
    """One snapshot for the whole tenant, built from every entity event that came from a normalize batch. The batches
    it covers are listed in the manifest. Returns [] when there are no such events."""
    from usep.graph.adapters.graphify import to_graphify
    from usep.graph.entity_events import build_graph

    batched = batches(events, tenant)
    if not batched:
        return []
    used = [ev for group in batched.values() for ev in group]
    graph = to_graphify(build_graph(view, tenant, used).result.graph)
    return [write_snapshot(s3, bucket, tenant, graph, batches=list(batched), pins=pins,
                           ontology_digest=view.bundle.pins.digest, events=used, stamp=stamp)]
