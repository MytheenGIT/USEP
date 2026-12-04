"""Layered configuration. Later files override earlier ones.

Keys are dotted lower_snake_case with a service prefix (LLD 1). Template keys in
config/defaults.yaml such as connector.<family>.poll_interval apply to every family unless a
concrete key (connector.git.poll_interval) overrides them. Values are references or settings,
never secrets (Vault paths only).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from usep.core.errors import ConfigError

_MISSING = object()


def _flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in data.items():
        full = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            flat.update(_flatten(value, full))
        else:
            flat[full] = value
    return flat


class Config:
    def __init__(self, data: Mapping[str, Any] | None = None) -> None:
        self._flat = _flatten(data or {})

    @classmethod
    def load(cls, paths: Iterable[str | Path]) -> "Config":
        merged: dict[str, Any] = {}
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                merged.update(_flatten(yaml.safe_load(handle) or {}))
        config = cls()
        config._flat = merged
        return config

    def get(self, key: str, default: Any = None) -> Any:
        value = self._lookup(key)
        return default if value is _MISSING else value

    def require(self, key: str) -> Any:
        value = self._lookup(key)
        if value is _MISSING or value is None:
            raise ConfigError(f"missing config key: {key}")
        return value

    def section(self, prefix: str) -> dict[str, Any]:
        """The keys under `prefix` as a nested dict (the inverse of flattening)."""
        nested: dict[str, Any] = {}
        marker = prefix + "."
        for key, value in self._flat.items():
            if key.startswith(marker):
                parts = key[len(marker):].split(".")
                node = nested
                for part in parts[:-1]:
                    node = node.setdefault(part, {})
                node[parts[-1]] = value
        return nested

    def _lookup(self, key: str) -> Any:
        if key in self._flat:
            return self._flat[key]
        parts = key.split(".")
        for index in range(len(parts)):
            for placeholder in ("<family>", "<target>"):
                candidate = ".".join(parts[:index] + [placeholder] + parts[index + 1 :])
                if candidate in self._flat:
                    return self._flat[candidate]
        return _MISSING
