"""The event contract catalogue: topics from topics.yaml and schemas by topic and version.

Reads definitions from `contracts/events/` in the repository. Names follow LLD 3.5 (`raw.<family>`);
the SNS and SQS names replace dots with hyphens and end in `.fifo` (ADR-29).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from usep.events.errors import UnknownSchemaVersion, UnknownTopic

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "contracts" / "events"
_PARAM_VALUE = re.compile(r"^[a-z][a-z0-9_]*$")
_VERSION = re.compile(r"^(\d+)\.(\d+)$")
# Characters SQS allows in a message group id (letters, digits and these punctuation marks).
_GROUP_SAFE = re.compile(r"^[A-Za-z0-9!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~]+$")


@dataclass(frozen=True, slots=True)
class TopicSpec:
    id: str
    name: str
    param: str | None
    envelope: str
    key: tuple[str, ...]
    dedup: tuple[str, ...]
    record_retention: str
    bus_retention: str
    compatibility: str


@dataclass(frozen=True, slots=True)
class Limits:
    max_message_bytes: int = 65536
    platform_max_message_bytes: int = 262144
    max_group_id_length: int = 128


def version_key(version: str) -> tuple[int, int]:
    match = _VERSION.match(version)
    if not match:
        raise ValueError(f"not a version: {version!r}")
    return int(match.group(1)), int(match.group(2))


def bus_topic_name(topic: str) -> str:
    """raw.git -> raw-git.fifo (SNS names cannot contain dots)."""
    return topic.replace(".", "-") + ".fifo"


def queue_name(consumer: str) -> str:
    return consumer + ".fifo"


def dead_letter_queue_name(consumer: str) -> str:
    return consumer + "-dlq.fifo"


def group_part(value: Any, max_length: int) -> str:
    """One group-key value in a form SQS accepts. Odd or long values are hashed, which keeps the
    same value in the same group, so order is kept."""
    text = str(value)
    if text and len(text) <= max_length and _GROUP_SAFE.match(text):
        return text
    return "h:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


class Catalog:
    def __init__(self, topics: Mapping[str, TopicSpec], schemas: Mapping[tuple[str, str], dict],
                 limits: Limits, directory: Path) -> None:
        self.topics = dict(topics)
        self._schemas = dict(schemas)
        self.limits = limits
        self.directory = directory

    @classmethod
    def load(cls, directory: str | Path | None = None) -> "Catalog":
        base = Path(directory) if directory else DEFAULT_DIR
        raw = yaml.safe_load((base / "topics.yaml").read_text(encoding="utf-8"))
        topics = {
            t["id"]: TopicSpec(
                id=t["id"], name=t["name"], param=t.get("param"), envelope=t["envelope"],
                key=tuple(t["key"]), dedup=tuple(t["dedup"]), record_retention=t["record_retention"],
                bus_retention=t["bus_retention"], compatibility=t["compatibility"],
            )
            for t in raw["topics"]
        }
        schemas: dict[tuple[str, str], dict] = {}
        for tid in topics:
            folder = base / "schemas" / tid
            for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
                schemas[(tid, path.stem)] = json.loads(path.read_text(encoding="utf-8"))
        return cls(topics, schemas, Limits(**raw.get("limits", {})), base)

    # ---- topics ----
    def resolve(self, name: str) -> tuple[TopicSpec, str | None]:
        """The spec for a topic name such as raw.git, and its parameter value (git)."""
        for spec in self.topics.values():
            if spec.param is None:
                if name == spec.id:
                    return spec, None
            else:
                prefix = spec.id + "."
                if name.startswith(prefix) and _PARAM_VALUE.match(name[len(prefix):]):
                    return spec, name[len(prefix):]
        raise UnknownTopic(f"no topic matches {name!r}")

    def group_id(self, spec: TopicSpec, body: Mapping[str, Any]) -> str:
        parts = [group_part(body[field], self.limits.max_group_id_length) for field in spec.key]
        joined = "#".join(parts)
        if len(joined) > self.limits.max_group_id_length:
            joined = "h:" + hashlib.sha256(joined.encode("utf-8")).hexdigest()
        return joined

    def dedup_id(self, spec: TopicSpec, topic: str, body: Mapping[str, Any]) -> str:
        values = [topic] + ["" if body.get(f) is None else str(body[f]) for f in spec.dedup]
        return hashlib.sha256("\x1f".join(values).encode("utf-8")).hexdigest()

    # ---- schemas ----
    def versions(self, topic_id: str) -> list[str]:
        return sorted((v for (t, v) in self._schemas if t == topic_id), key=version_key)

    def schema(self, topic_id: str, version: str) -> dict:
        try:
            return self._schemas[(topic_id, version)]
        except KeyError:
            known = ", ".join(self.versions(topic_id)) or "none"
            raise UnknownSchemaVersion(f"{topic_id} has no schema {version!r} (known: {known})") from None

    def latest(self, topic_id: str, major: int | None = None) -> str:
        versions = [v for v in self.versions(topic_id) if major is None or version_key(v)[0] == major]
        if not versions:
            raise UnknownSchemaVersion(f"{topic_id} has no schema for major {major}")
        return versions[-1]
