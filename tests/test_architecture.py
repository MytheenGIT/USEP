"""Architecture rules for the monorepo layout (USEP standards, sections 1 and 3).

- Technology stays behind ports: code outside `adapters/` imports no vendor SDK and no adapter.
- Vendors live in `adapters/<tech>/`.
- A service imports only the shared package `usep` and itself; `usep` imports no service.
- The gateway is the composition root: it may import every service and adapter.
"""

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHARED = ROOT / "src" / "usep"
SERVICES = {
    "pipeline": ROOT / "services/pipeline/pipeline",
    "context_engine": ROOT / "services/context-engine/context_engine",
    "gateway": ROOT / "services/gateway/gateway",
}
PACKAGES = {"usep": SHARED, **SERVICES}
OWN_FILES = {  # the shared package also holds other teams' code (src/usep/ontology); this test guards mine
    "usep": [
        "ids.py",
        "pii.py",
        "chunk.py",
        "code_terms.py",
        "embeddings.py",
        "ports",
        "adapters",
    ],
}
COMPOSITION_ROOT = SERVICES["gateway"] / "api.py"


def imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.module or ""


def py_files(package):
    root = PACKAGES[package]
    own = OWN_FILES.get(package)
    return [
        p
        for p in sorted(root.rglob("*.py"))
        if "__pycache__" not in p.parts
        and (own is None or p.relative_to(root).parts[0] in own)
    ]


def is_adapter_code(path, package):
    return "adapters" in path.relative_to(PACKAGES[package]).parts


def test_every_package_exists():
    # `usep` is a namespace package (no __init__.py on main), shared with other teams; the services are regular packages
    assert all(p.is_dir() for p in PACKAGES.values())
    assert all(
        (p / "__init__.py").exists() for name, p in PACKAGES.items() if name != "usep"
    )


def test_code_outside_adapters_imports_no_vendor_and_no_adapter():
    problems = []
    for package in PACKAGES:
        for path in py_files(package):
            if is_adapter_code(path, package) or path == COMPOSITION_ROOT:
                continue
            for module in imports(path):
                top = module.split(".")[0]
                if ".adapters" in module:
                    problems.append(
                        f"{path.relative_to(ROOT)} imports adapter code: {module}"
                    )
                elif top not in sys.stdlib_module_names and top not in (
                    "__future__",
                    *PACKAGES,
                ):
                    problems.append(
                        f"{path.relative_to(ROOT)} imports third-party {module}"
                    )
    assert not problems, "\n".join(problems)


def test_a_service_imports_only_usep_and_itself_and_usep_imports_no_service():
    problems = []
    for package in PACKAGES:
        if package == "gateway":
            continue  # composition root
        for path in py_files(package):
            for module in imports(path):
                top = module.split(".")[0]
                if top in PACKAGES and top not in ("usep", package):
                    problems.append(
                        f"{path.relative_to(ROOT)} ({package}) imports {top}"
                    )
    assert not problems, "\n".join(problems)


def test_each_vendor_lives_in_its_own_adapter_package():
    """USEP README: vendors live in adapters/<tech>/. Shared helpers start with an underscore."""
    adapter_dirs = [
        root / "adapters" for root in PACKAGES.values() if (root / "adapters").exists()
    ]
    entries = [
        e
        for d in adapter_dirs
        for e in d.iterdir()
        if e.name != "__pycache__" and not e.name.startswith("_")
    ]
    assert len(entries) >= 4
    loose = [
        str(e.relative_to(ROOT))
        for e in entries
        if not (e.is_dir() and (e / "__init__.py").exists())
    ]
    assert not loose, f"adapters must be packages (adapters/<tech>/): {loose}"
