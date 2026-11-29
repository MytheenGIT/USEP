"""Test setup for the PoC services: pipeline, context engine and gateway.

Puts their packages on the import path (service folder names contain hyphens, so each holds one importable package).
Their tests are the top-level `tests/test_*.py` files and need the packages in `requirements-poc-dev.txt`. When those
are not installed, for example with only the root project's dev extras, the PoC tests are not collected and the report
header says what to install, instead of every PoC test file failing with an import error.

`tests/conftest.py` is shared with other branches and only adds `src`; keep the PoC paths here.
"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for rel in ("src", "services/pipeline", "services/context-engine", "services/gateway"):
    path = str(ROOT / rel)
    if path not in sys.path:
        sys.path.insert(0, path)

POC_PACKAGES = ("fastapi", "argon2", "itsdangerous", "bs4", "tree_sitter", "httpx")
MISSING = [name for name in POC_PACKAGES if importlib.util.find_spec(name) is None]

# The PoC tests are the top-level test files; the root project's own tests live under tests/unit.
collect_ignore_glob = ["tests/test_*.py"] if MISSING else []


def pytest_report_header(config: object) -> str | None:
    if MISSING:
        return (
            f"PoC tests not collected (missing {', '.join(MISSING)}): "
            "pip install -r requirements-poc-dev.txt"
        )
    return None
