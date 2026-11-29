"""Test setup for the PoC services: pipeline, context engine and gateway.

Puts their packages on the import path (service folder names contain hyphens, so each holds one importable package).
Their tests are the top-level `tests/test_*.py` files and need the packages in `requirements-poc-dev.txt`.

When one of those packages is missing, the run stops with a message saying what to install, so a green run always
means the PoC tests ran. To run only the root project's own tests without them, set `USEP_SKIP_POC_TESTS=1`: the PoC
tests are then not collected and the report header says so.

`tests/conftest.py` is shared with other branches and only adds `src`; keep the PoC paths here.
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
for rel in ("src", "services/pipeline", "services/context-engine", "services/gateway"):
    path = str(ROOT / rel)
    if path not in sys.path:
        sys.path.insert(0, path)

POC_PACKAGES = ("fastapi", "argon2", "itsdangerous", "bs4", "tree_sitter", "httpx")
MISSING = [name for name in POC_PACKAGES if importlib.util.find_spec(name) is None]
SKIP_ON_PURPOSE = os.environ.get("USEP_SKIP_POC_TESTS") == "1"
INSTALL_HINT = "pip install -r requirements-poc-dev.txt"

# The PoC tests are the top-level test files; the root project's own tests live under tests/unit.
collect_ignore_glob = ["tests/test_*.py"] if MISSING and SKIP_ON_PURPOSE else []


def pytest_configure(config: pytest.Config) -> None:
    if MISSING and not SKIP_ON_PURPOSE:
        raise pytest.UsageError(
            f"PoC test packages missing ({', '.join(MISSING)}): {INSTALL_HINT}, "
            "or set USEP_SKIP_POC_TESTS=1 to run without the PoC tests"
        )


def pytest_report_header(config: pytest.Config) -> str | None:
    if MISSING and SKIP_ON_PURPOSE:
        return f"PoC tests skipped on purpose (USEP_SKIP_POC_TESTS=1; missing {', '.join(MISSING)})"
    return None
