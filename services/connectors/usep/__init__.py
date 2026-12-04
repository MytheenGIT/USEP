"""Connector-side part of the `usep` package: ingestion lives here, core lives in the repo-root src/usep.

extend_path merges both directories into one package, so `usep.ingestion` and `usep.core` both resolve.
Without it, the regular src/usep package shadows this folder and `usep.ingestion` cannot be imported.
"""
from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)
