"""Build the ontology registry client (C-06) from config, for `build_ontology` and the release watch (S5-25).

Config (all under `ontology.`):
  registry.adapter      local (a directory) | memory (in process, empty; tests) | <module>:<Class> (any RegistryStore
                        with `from_config(config, key)`; an object store such as S3 needs an injected client)
  registry.dir          the local registry folder (releases and pins)
  registry.cache_dir    verified checkouts and the last good pointer per tenant
  registry.trust_store  the trust store file (public keys only)
  default_pin_policy    latest_minor_in_major (default) | exact
  allow_reference_packs reference packs may load (local only)
`tenant_id` names the tenant whose pin is loaded. Relative paths are tried against the current directory, then
against the repository root (as `ontology.dir` is). Signatures are verified offline with the ECDSA P-256 verifier.
Proposals [P], build record S5-25.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from usep.core.config import Config
from usep.core.errors import ConfigError

REPO_ROOT = Path(__file__).resolve().parents[3]


def registry_configured(config: Config) -> bool:
    return bool(config.get("ontology.registry.adapter"))


def _path(config: Config, key: str) -> Path:
    raw = config.get(key)
    if not raw:
        raise ConfigError(f"{key} is required when ontology.registry.adapter is set")
    path = Path(str(raw))
    if path.is_absolute() or path.exists():
        return path
    return REPO_ROOT / path


def build_registry_store(config: Config) -> Any:
    adapter = str(config.get("ontology.registry.adapter"))
    if adapter == "local":
        from usep.registry.adapters.local.store import LocalRegistryStore

        root = _path(config, "ontology.registry.dir")
        root.mkdir(parents=True, exist_ok=True)
        return LocalRegistryStore(root)
    if adapter == "memory":
        from usep.registry.adapters.memory.store import MemoryRegistryStore

        return MemoryRegistryStore()
    if ":" in adapter:
        from usep.core.registry import build_adapter

        return build_adapter(config, "ontology.registry")
    raise ConfigError(f"unknown ontology.registry.adapter {adapter!r}; use local, memory or <module>:<Class>")


def build_registry_client(config: Config, *, store: Any = None, clock: Any = None):
    """A `RegistryClient` over the configured store and trust store. `store` and `clock` may be injected (tests)."""
    from usep.core.clock import SystemClock
    from usep.registry.adapters.ecdsa.keys import EcdsaVerifier
    from usep.registry.client import RegistryClient
    from usep.registry.registry import Registry
    from usep.registry.trust import TrustStore

    if not registry_configured(config):
        raise ConfigError("ontology.registry.adapter is not set")
    trust = TrustStore.load(_path(config, "ontology.registry.trust_store"))
    registry = Registry(store if store is not None else build_registry_store(config), trust, EcdsaVerifier(),
                        clock or SystemClock())
    return RegistryClient(registry, _path(config, "ontology.registry.cache_dir"),
                          pin_policy=str(config.get("ontology.default_pin_policy", "latest_minor_in_major")),
                          allow_reference=bool(config.get("ontology.allow_reference_packs", False)))
