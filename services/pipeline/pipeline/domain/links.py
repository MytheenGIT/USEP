"""Link resolver (P-006): the edges a raw object states about other objects, found by rules, each with its evidence.

- A story key (PAY-12) in a merge request's title, source branch or description, or in a commit message, gives
  `references` from the request or commit to that story.
- A merge request `changes` each file it touches, and a file `belongs_to` a module when its path falls under one of
  the module roots in configuration (longest root wins). With no roots configured there are no module edges: the
  repository's own layout is not guessed.
- A Confluence page `references` the stories whose keys appear in its body and the pages it links to.

An edge names its target by source key only; whether that key is a Story or a Task is the entity resolver's to say, so
every story or page edge is `pending_resolution`. `confidence` is 1.0 for a key in a title, branch or link (the
author's explicit act), 0.9 in a description, commit message or page body. Evidence is the matched token, never the
text around it. People are not linked.

Links are derived from one raw object and replaced with it (`LinkStore.replace_object_links`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from usep.search_filter import STORY_KEY, repo_path

CONFIDENCE = {
    "title": 1.0,
    "branch": 1.0,
    "link": 1.0,
    "description": 0.9,
    "commit": 0.9,
    "body": 0.9,
}
# Look-alikes that are not Jira keys (UTF-8, SHA-256): used only when no project keys are configured.
NOT_STORY = frozenset(
    {
        "UTF",
        "ISO",
        "SHA",
        "MD",
        "RFC",
        "CVE",
        "CWE",
        "TLS",
        "SSL",
        "AES",
        "RSA",
        "PEP",
        "HTTP",
        "IPV",
        "JDK",
        "JVM",
        "ECMA",
        "WCAG",
        "ARIA",
        "IEEE",
        "OWASP",
        "GPT",
        "LLM",
        "COVID",
        "ES",
        "PCI",
    }
)
LINKED_TYPES = frozenset({("gitlab", "merge_request"), ("confluence", "page")})
_PAGE_ID = re.compile(r"/pages/(\d+)(?:[/?#\"']|$)|[?&]pageId=(\d+)")


@dataclass(frozen=True)
class Link:
    rel: str  # references | changes | belongs_to
    from_ref: str  # source/object_type/object_id of the object that states the link
    to_ref: str  # a story key, "confluence/page/<id>", "gitlab/file/<repo>:<path>" or "module:<name>"
    confidence: float
    method: str  # the field or rule that found it: title, branch, description, commit, body, link, diff, module_root
    evidence: str  # the matched token
    pending_resolution: bool = False  # the target's type is not known yet


def has_link_rules(source: str, object_type: str) -> bool:
    return (source, object_type) in LINKED_TYPES


def _keys(text: Any, allowed: Sequence[str] = ()) -> list[str]:
    """Story keys in text. With project keys configured only those count; otherwise known look-alikes are left out."""
    if not isinstance(text, str):
        return []
    found = {key: key.split("-")[0] for key in STORY_KEY.findall(text)}
    if allowed:
        return sorted(k for k, project in found.items() if project in allowed)
    return sorted(k for k, project in found.items() if project not in NOT_STORY)


def _module(path: str, roots: Mapping[str, str]) -> tuple[str, str] | None:
    best = max(
        (r for r in roots if path.startswith(r.rstrip("/") + "/")),
        key=len,
        default=None,
    )
    return (roots[best], best) if best is not None else None


def _gitlab_links(
    here: str,
    payload: dict[str, Any],
    roots: Mapping[str, str],
    allowed: Sequence[str],
) -> list[Link]:
    mr = payload.get("merge_request")
    mr = mr if isinstance(mr, dict) else {}
    found: dict[
        str, tuple[str, float]
    ] = {}  # key -> (field, confidence); the best field wins
    for field in ("title", "source_branch", "description"):
        method = "branch" if field == "source_branch" else field
        for key in _keys(mr.get(field), allowed):
            if key not in found or CONFIDENCE[method] > found[key][1]:
                found[key] = (method, CONFIDENCE[method])
    links = [
        Link("references", here, key, conf, method, key, True)
        for key, (method, conf) in sorted(found.items())
    ]
    for commit in payload.get("commits") or []:
        if isinstance(commit, dict) and isinstance(commit.get("id"), str):
            sha = commit["id"]
            links += [
                Link(
                    "references",
                    f"{here}@{sha}",
                    key,
                    CONFIDENCE["commit"],
                    "commit",
                    key,
                    True,
                )
                for key in _keys(commit.get("message"), allowed)
            ]
    web_url = mr.get("web_url")
    repo = repo_path(web_url.rsplit("/-/", 1)[0]) if isinstance(web_url, str) else ""
    seen: set[str] = set()
    for diff in payload.get("diffs") or []:
        path = diff.get("new_path") if isinstance(diff, dict) else None
        if not isinstance(path, str) or not path or path in seen:
            continue
        seen.add(path)
        file_ref = f"gitlab/file/{repo}:{path}"
        links.append(Link("changes", here, file_ref, 1.0, "diff", path))
        module = _module(path, roots)
        if module:
            name, root = module
            links.append(
                Link("belongs_to", file_ref, f"module:{name}", 1.0, "module_root", root)
            )
    return links


def _confluence_links(
    here: str, page_id: str, payload: dict[str, Any], allowed: Sequence[str]
) -> list[Link]:
    page = payload["page"] if isinstance(payload.get("page"), dict) else payload
    body = (page.get("body") or {}).get("storage") or {}
    value = body.get("value")
    html = value if isinstance(value, str) else ""
    links = [
        Link("references", here, key, CONFIDENCE["body"], "body", key, True)
        for key in _keys(
            html,
            allowed,
        )
    ]
    targets = {m.group(1) or m.group(2) for m in _PAGE_ID.finditer(html)} - {page_id}
    links += [
        Link(
            "references",
            here,
            f"confluence/page/{t}",
            CONFIDENCE["link"],
            "link",
            t,
            True,
        )
        for t in sorted(targets)
    ]
    return links


def resolve_links(
    source: str,
    object_type: str,
    object_id: str,
    payload: dict[str, Any],
    module_roots: Mapping[str, str] | Sequence[tuple[str, str]] = (),
    project_keys: Sequence[str] = (),
) -> list[Link]:
    """The links in one raw object, in a stable order. `module_roots` maps a path prefix to a module name;
    `project_keys` are the Jira project keys that count as story keys (empty: any key but known look-alikes)."""
    here = f"{source}/{object_type}/{object_id}"
    roots = dict(module_roots)
    if source == "gitlab" and object_type == "merge_request":
        return _gitlab_links(here, payload, roots, project_keys)
    if source == "confluence" and object_type == "page":
        return _confluence_links(here, object_id, payload, project_keys)
    return []
