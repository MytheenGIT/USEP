"""Identifiers bound once per unit of work and read by every log line and span."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType
from typing import Final

CONTEXT_KEYS: Final = frozenset({"tenant_id", "connector_activity_id", "package_id"})

_values: ContextVar[Mapping[str, str]] = ContextVar(
    "usep_observability_context", default=MappingProxyType({})
)


@contextmanager
def bind(**values: object) -> Iterator[None]:
    """Bind identifiers for the duration of the block. Only `CONTEXT_KEYS` are accepted."""
    unknown = set(values) - CONTEXT_KEYS
    if unknown:
        raise ValueError(f"not a context key: {sorted(unknown)}")
    token = _values.set({**_values.get(), **{key: str(value) for key, value in values.items()}})
    try:
        yield
    finally:
        _values.reset(token)


def current() -> dict[str, str]:
    """Return the identifiers bound in this context."""
    return dict(_values.get())
