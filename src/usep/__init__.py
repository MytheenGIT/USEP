"""The shared core. `usep.ingestion` lives under services/connectors, so the package path spans both folders."""
from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)
