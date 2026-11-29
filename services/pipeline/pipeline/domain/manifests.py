"""Dependency manifests: package names and versions from the files that declare them (Code parser row).

Standard library only. The output stays at the parser level: the edges between services (the ontology's
`manifest_dependency` and `manifest_depends_on`) belong to the link resolver, not to this module.

Which files arrive is the connector owner's choice. The manifest names this module recognises are MANIFEST_NAMES.
A malformed, oversized or unrecognised manifest gives None and the chunker falls back to plain text. Lock files are
machine-generated and are skipped.
"""

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_MANIFEST_CHARS = 512_000
MANIFEST_NAMES = (
    "requirements*.txt",
    "pyproject.toml",
    "package.json",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "*.csproj",
)
LOCK_FILES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pipfile.lock",
        "go.sum",
        "cargo.lock",
        "gradle.lockfile",
        "packages.lock.json",
        "composer.lock",
        "gemfile.lock",
    }
)


@dataclass(frozen=True)
class Dependency:
    name: str  # as written; Maven and Gradle use group:artifact
    version: str  # the version or range as written, or empty
    scope: str  # runtime, dev, peer, optional, indirect, managed, or an extras or group name
    token: str = ""  # what to look for in the file text to find this dependency (empty: the name); Maven: the artifactId

    @property
    def search_text(self) -> str:
        return self.token or self.name


@dataclass(frozen=True)
class Manifest:
    ecosystem: str  # pypi, npm, go, maven, gradle or nuget
    dependencies: tuple[Dependency, ...]


def is_lock_file(path: str) -> bool:
    return PurePosixPath(path).name.lower() in LOCK_FILES


def manifest_kind(path: str) -> str | None:
    """The manifest format for a file name, matched on the base name (so build.gradle.kts is not Kotlin code)."""
    name = PurePosixPath(path).name.lower()
    if re.fullmatch(r"requirements[\w.-]*\.txt", name):
        return "requirements"
    if name.endswith(".csproj"):
        return "csproj"
    return {
        "pyproject.toml": "pyproject",
        "package.json": "package_json",
        "go.mod": "go_mod",
        "pom.xml": "pom",
        "build.gradle": "gradle",
        "build.gradle.kts": "gradle",
    }.get(name)


_ECOSYSTEMS = {
    "requirements": "pypi",
    "pyproject": "pypi",
    "package_json": "npm",
    "go_mod": "go",
    "pom": "maven",
    "gradle": "gradle",
    "csproj": "nuget",
}
_REQUIREMENT = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*?)\s*(?:;.*)?$"
)
_GRADLE = re.compile(
    r"""\b(api|implementation|compileOnly|runtimeOnly|testImplementation|testCompileOnly|testRuntimeOnly|"""
    r"""annotationProcessor|kapt|classpath|compile|runtime|testCompile)\s*\(?\s*["']([\w.-]+):([\w.-]+)(?::([\w.\[\],+()-]+))?["']"""
)
_DIRECT_REFERENCE = re.compile(
    r"^\s*[A-Za-z0-9][\w.-]*\s*(?:\[[^\]]*\])?\s*@\s*\S+"
)  # name @ https://...


def _requirement(spec: str, scope: str) -> Dependency | None:
    spec = spec.split(" #", maxsplit=1)[0].strip()
    if not spec or spec.startswith("-"):
        return None
    if "://" in spec and not _DIRECT_REFERENCE.match(
        spec
    ):  # git+ssh://... and plain URLs name no package
        return None
    match = _REQUIREMENT.match(spec)
    if match is None:
        return None
    version = match.group(2).strip("() ")
    return Dependency(
        match.group(1), version if re.match(r"^[<>=!~]", version) else "", scope
    )


def _requirements(path: str, text: str) -> list[Dependency]:
    scope = (
        "dev" if re.search(r"dev|test", PurePosixPath(path).name.lower()) else "runtime"
    )
    return [d for d in (_requirement(line, scope) for line in text.splitlines()) if d]


def _strings(value: object, scope: str) -> list[Dependency]:
    if not isinstance(value, list):
        raise ValueError("expected a list of requirement strings")
    return [
        d
        for d in (_requirement(item, scope) for item in value if isinstance(item, str))
        if d
    ]


def _table(value: object, scope: str) -> list[Dependency]:
    if not isinstance(value, dict):
        raise ValueError("expected a table of dependencies")
    out = []
    for name, spec in value.items():
        if str(name).lower() == "python":
            continue
        version = (
            spec
            if isinstance(spec, str)
            else (spec.get("version", "") if isinstance(spec, dict) else "")
        )
        out.append(Dependency(str(name), str(version), scope))
    return out


def _pyproject(path: str, text: str) -> list[Dependency]:
    data = tomllib.loads(text)
    out: list[Dependency] = []
    project = data.get("project", {})
    if "dependencies" in project:
        out += _strings(project["dependencies"], "runtime")
    for group, items in project.get("optional-dependencies", {}).items():
        out += _strings(items, str(group))
    for group, items in data.get("dependency-groups", {}).items():
        out += _strings([i for i in items if isinstance(i, str)], str(group))
    poetry = data.get("tool", {}).get("poetry", {})
    if "dependencies" in poetry:
        out += _table(poetry["dependencies"], "runtime")
    for group, body in poetry.get("group", {}).items():
        out += _table(body.get("dependencies", {}), str(group))
    return out


def _package_json(path: str, text: str) -> list[Dependency]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("package.json is not an object")
    out: list[Dependency] = []
    for key, scope in (
        ("dependencies", "runtime"),
        ("devDependencies", "dev"),
        ("peerDependencies", "peer"),
        ("optionalDependencies", "optional"),
    ):
        if key in data:
            section = data[key]
            if not isinstance(section, dict):
                raise ValueError(f"{key} is not an object")
            out += [
                Dependency(str(name), str(version), scope)
                for name, version in section.items()
            ]
    return out


def _go_mod(path: str, text: str) -> list[Dependency]:
    """Only `require` lines and `require ( ... )` blocks; exclude, replace and retract entries are not dependencies."""
    out: list[Dependency] = []
    block = None  # the directive of the open block, such as require or exclude
    for line in text.splitlines():
        entry = line.split("//")[0].strip()
        indirect = "// indirect" in line
        if block is None:
            opened = re.match(r"^(\w+)\s*\($", entry)
            if opened:
                block = opened.group(1)
                continue
            single = re.match(r"^require\s+(\S+)\s+(v\S+)$", entry)
            if single:
                out.append(
                    Dependency(
                        single.group(1),
                        single.group(2),
                        "indirect" if indirect else "runtime",
                    )
                )
        elif entry == ")":
            block = None
        elif block == "require":
            member = re.match(r"^(\S+)\s+(v\S+)$", entry)
            if member:
                out.append(
                    Dependency(
                        member.group(1),
                        member.group(2),
                        "indirect" if indirect else "runtime",
                    )
                )
    return out


def _xml_root(text: str) -> ET.Element:
    """XML from an untrusted repository: no DOCTYPE and no ENTITY, so no entity expansion."""
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("DOCTYPE or ENTITY declarations are not accepted")
    return ET.fromstring(text)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]  # drops the XML namespace, such as the Maven one


def _child_text(element: ET.Element, name: str) -> str:
    child = next((c for c in element if _local(c.tag) == name), None)
    return (child.text or "").strip() if child is not None else ""


def _pom(path: str, text: str) -> list[Dependency]:
    root = _xml_root(text)
    out: list[Dependency] = []
    for block in (
        c for c in root if _local(c.tag) in ("dependencies", "dependencyManagement")
    ):
        managed = _local(block.tag) == "dependencyManagement"
        holders = (
            [h for h in block if _local(h.tag) == "dependencies"]
            if managed
            else [block]
        )
        for holder in holders:
            for dep in (d for d in holder if _local(d.tag) == "dependency"):
                group, artifact = (
                    _child_text(dep, "groupId"),
                    _child_text(dep, "artifactId"),
                )
                if artifact:
                    out.append(
                        Dependency(
                            f"{group}:{artifact}" if group else artifact,
                            _child_text(dep, "version"),
                            "managed"
                            if managed
                            else (_child_text(dep, "scope") or "runtime"),
                            token=artifact,
                        )
                    )  # group:artifact never appears literally in a pom
    return out


def _gradle(path: str, text: str) -> list[Dependency]:
    # shortcut: regex over the build script; variables, version catalogs (libs.versions.toml) and project(...) are not
    # resolved, upgrade with a Gradle-aware parser when needed
    return [
        Dependency(
            f"{m.group(2)}:{m.group(3)}",
            m.group(4) or "",
            "dev" if m.group(1).startswith("test") else "runtime",
        )
        for m in _GRADLE.finditer(text)
    ]


def _csproj(path: str, text: str) -> list[Dependency]:
    root = _xml_root(text)
    out = []
    for ref in (e for e in root.iter() if _local(e.tag) == "PackageReference"):
        name = ref.get("Include") or ref.get("Update")
        if name:
            out.append(
                Dependency(
                    name, ref.get("Version") or _child_text(ref, "Version"), "runtime"
                )
            )
    return out


_PARSERS: dict[str, Callable[[str, str], list[Dependency]]] = {
    "requirements": _requirements,
    "pyproject": _pyproject,
    "package_json": _package_json,
    "go_mod": _go_mod,
    "pom": _pom,
    "gradle": _gradle,
    "csproj": _csproj,
}


def parse_manifest(path: str, text: str) -> Manifest | None:
    """Dependencies of a manifest, or None when the file is not one, is too large, or does not parse. Never raises."""
    kind = manifest_kind(path)
    if kind is None or len(text) > MAX_MANIFEST_CHARS:
        return None
    try:
        found = _PARSERS[kind](path, text)
    except (ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        return None
    seen: set[tuple[str, str]] = set()
    unique: list[Dependency] = []
    for d in found:
        if (d.name, d.scope) not in seen:
            seen.add((d.name, d.scope))
            unique.append(d)
    return Manifest(ecosystem=_ECOSYSTEMS[kind], dependencies=tuple(unique))
