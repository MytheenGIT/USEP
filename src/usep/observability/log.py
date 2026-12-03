"""JSON log formatter with an allow-list of fields (USEP_Observability 6.1, 10).

Only allow-listed fields are written. Any other field passed as `extra` is dropped. An exception is
logged as its type and frames, never its message, because messages can echo secrets or source content.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any, Final, TextIO

from opentelemetry import trace

from usep.core.errors import frames_only
from usep.observability import context
from usep.sensitive.detector import detect

WITHHELD: Final = "message withheld: matched a sensitive-data pattern"

ALLOWED_FIELDS: Final = frozenset(
    {
        "source",
        "scope_id",
        "object_id",
        "outcome",
        "status",
        "reason_code",
        "counts",
        "attempts",
        "connector_activity_id",
        "package_id",
        # The ingestion observer's fields (common/observer.py). Ids, numbers and short tokens only.
        "endpoint",
        "latency_ms",
        "retry_count",
        "error_type",
        "delay_s",
        "lane",
        "seconds",
        "reason",
        "retry_at",
        "connector",
        "configuration_id",
        "documents_count",
        "tenant_id",
        "action",
        "exception_type",
        "frames",
    }
)


def safe_value(value: object) -> object:
    """An allow-listed extra, unless its text holds a secret or personal-data shape."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return WITHHELD if detect(text).matched else value


def _message(record: logging.LogRecord) -> str:
    """The message text, unless it holds a secret or personal-data shape (then it is withheld)."""
    text = record.getMessage()
    return WITHHELD if detect(text).matched else text


class JsonFormatter(logging.Formatter):
    """One JSON object per line, written with the service identity on every line."""

    def __init__(self, *, service: str, version: str, component: str) -> None:
        """Bind the service identity that every line carries."""
        super().__init__()
        self._identity = {"service": service, "version": version, "component": component}

    def format(self, record: logging.LogRecord) -> str:
        """Render one record as a JSON line."""
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "event": _message(record),
            **self._identity,
            **context.current(),
        }
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            payload["trace_id"] = format(span.trace_id, "032x")
            payload["span_id"] = format(span.span_id, "016x")
        for key in ALLOWED_FIELDS & record.__dict__.keys():
            payload.setdefault(key, safe_value(record.__dict__[key]))
        if record.exc_info and record.exc_info[1] is not None:
            payload["exception_type"] = type(record.exc_info[1]).__name__
            payload["frames"] = frames_only(record.exc_info[1])
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


class _JsonStreamHandler(logging.StreamHandler[TextIO]):
    """Marks the stdout handler this module installs, so `configure` can replace it and no other."""


def configure(*, service: str, version: str, component: str, level: int = logging.INFO) -> None:
    """Send the root logger's output to stdout as JSON. Other handlers (OTLP export) are kept."""
    handler = _JsonStreamHandler()
    handler.setFormatter(JsonFormatter(service=service, version=version, component=component))
    root = logging.getLogger()
    root.handlers = [h for h in root.handlers if not isinstance(h, _JsonStreamHandler)] + [handler]
    root.setLevel(level)
