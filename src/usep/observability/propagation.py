"""W3C trace context over HTTP and the bus (section 6.5).

A trace continues over an SQS message when its attributes carry the same `traceparent` value.
"""

from __future__ import annotations

from collections.abc import Mapping

from opentelemetry import propagate
from opentelemetry.context import Context


def inject(carrier: dict[str, str]) -> dict[str, str]:
    """Add the current `traceparent` to `carrier` (HTTP headers or message attributes)."""
    propagate.inject(carrier)
    return carrier


def extract(carrier: Mapping[str, str]) -> Context:
    """Return the context carried by `carrier`, to pass to `tracer.start_as_current_span`."""
    return propagate.extract(dict(carrier))
