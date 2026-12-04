"""Builds an adapter from config. The only place where an adapter module is imported by name.

A config value `<key>.adapter` holds "package.module:ClassName". Swapping a fake for a real
adapter is a config change plus an adapter that passes the port's contract suite
(knowledge/10 rule 2). Vendor SDKs are imported inside adapter modules only.
"""
from __future__ import annotations

import importlib
from typing import Any

from usep.core.config import Config
from usep.core.errors import ConfigError


def load_class(spec: str) -> Any:
    module_name, _, class_name = spec.partition(":")
    if not module_name or not class_name:
        raise ConfigError(f"adapter reference must look like 'module:Class', got {spec!r}")
    try:
        return getattr(importlib.import_module(module_name), class_name)
    except (ImportError, AttributeError) as exc:
        raise ConfigError(f"cannot load adapter {spec!r}: {exc}") from exc


def build_adapter(config: Config, key: str, **kwargs: Any) -> Any:
    """Adapters with a `from_config(config, key, **kwargs)` classmethod read their own settings
    (for example a connection reference); others are built with the keyword arguments."""
    cls = load_class(config.require(f"{key}.adapter"))
    factory = getattr(cls, "from_config", None)
    return factory(config, key, **kwargs) if factory else cls(**kwargs)
