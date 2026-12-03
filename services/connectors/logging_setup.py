from __future__ import annotations

import logging
import sys

import structlog

from usep.observability import context


def _usep_context(_logger, _method, event_dict: dict) -> dict:
    return {**context.current(), **event_dict}


def configure_logging(level: str = "INFO") -> None:
    """Every line goes to stdout as JSON and to the standard logger, where the telemetry handler reads it."""
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(h, "usep_stdout", False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.usep_stdout = True  # type: ignore[attr-defined]
        handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, structlog.processors.JSONRenderer()],
            )
        )
        root.addHandler(handler)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _usep_context,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
