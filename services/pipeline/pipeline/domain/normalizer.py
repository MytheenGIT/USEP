"""Normalizer (P-001): the raw payload a connector wrote, to the source items the chunker takes.

The shapes below are what the connectors branch writes today (`services/connectors`: Jira, Confluence, GitLab). They are not
the shapes the chunker was first written for, so each source is mapped here and nowhere else:

- Jira issue: the issue, plus `comments_all` (the complete comment list; `fields.comment.comments` can be cut short).
- Confluence page: everything is under `page`.
- GitLab file (proposed shape, see `_gitlab_file`): project_url, path, ref, text.
- GitLab merge request: `merge_request`, `diffs` (not `changes`), `commits` (a list inside the merge request: each
  commit becomes its own item, so its message can be found by the commit SHA). Notes and approvals are not chunked.

An object type nobody maps gives no items; the caller audits that, so a new type shows up instead of vanishing. A payload
that is the wrong shape raises `MalformedRawObject`.
"""

from __future__ import annotations

from typing import Any

from pipeline.domain.item import SourceItem
from usep.search_filter import repo_path


class MalformedRawObject(ValueError):
    """The raw payload does not have the fields its source and type promise."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise MalformedRawObject(message)


def normalize(
    source: str, object_type: str, object_id: str, payload: Any
) -> list[SourceItem]:
    _need(isinstance(payload, dict), "raw payload is not a JSON object")
    handler = _HANDLERS.get((source, object_type))
    return handler(object_id, payload) if handler else []


def _jira_issue(object_id: str, payload: dict[str, Any]) -> list[SourceItem]:
    key = payload.get("key")
    if not isinstance(key, str) or not key:
        raise MalformedRawObject("Jira issue has no key")
    fields = dict(payload.get("fields") or {})
    comments = payload.get("comments_all")
    if not isinstance(
        comments, list
    ):  # an older writer: fall back to what the issue itself carried
        comments = (fields.get("comment") or {}).get("comments") or []
    fields["comment"] = {"comments": comments}
    project = (fields.get("project") or {}).get("key", "")
    security = (fields.get("security") or {}).get("name", "")
    return [
        SourceItem(
            "jira",
            "issue",
            key,
            {"key": key, "fields": fields},
            acl_hints={"project_key": project, "security_level": security},
        )
    ]


def _confluence_page(object_id: str, payload: dict[str, Any]) -> list[SourceItem]:
    page = payload["page"] if isinstance(payload.get("page"), dict) else payload
    page_id = page.get("id")
    _need(page_id not in (None, ""), "Confluence page has no id")
    body = (page.get("body") or {}).get("storage") or {}
    _need(isinstance(body.get("value", ""), str), "Confluence page body is not text")
    groups = (
        ((page.get("restrictions") or {}).get("read") or {}).get("restrictions") or {}
    ).get("group") or {}
    return [
        SourceItem(
            "confluence",
            "page",
            str(page_id),
            page,
            acl_hints={
                "space_key": (page.get("space") or {}).get("key", ""),
                "read_restriction_groups": sorted(
                    g.get("name", "")
                    for g in groups.get("results") or []
                    if g.get("name")
                ),
            },
        )
    ]


def _project_url(web_url: str) -> str:
    return web_url.rsplit("/-/", 1)[0]


def _gitlab_merge_request(object_id: str, payload: dict[str, Any]) -> list[SourceItem]:
    mr = payload.get("merge_request")
    if not isinstance(mr, dict) or mr.get("iid") is None:
        raise MalformedRawObject("GitLab merge request has no iid")
    web_url = mr.get("web_url")
    if not isinstance(web_url, str) or not web_url:
        raise MalformedRawObject("GitLab merge request has no web_url")
    changes = [
        {
            "new_path": d.get("new_path"),
            "old_path": d.get("old_path"),
            "diff": d.get("diff") or "",
        }
        for d in payload.get("diffs") or []
        if isinstance(d, dict)
    ]
    project = _project_url(web_url)
    acl = {"project_path": repo_path(project)}
    items = [
        SourceItem(
            "gitlab",
            "merge_request",
            object_id,
            {
                "iid": mr["iid"],
                "title": mr.get("title") or "",
                "description": mr.get("description") or "",
                "web_url": web_url,
                "changes": changes,
            },
            acl_hints=acl,
        )
    ]
    for commit in payload.get("commits") or []:
        sha = commit.get("id") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not sha:
            continue
        message = commit.get("message") or ""
        items.append(
            SourceItem(
                "gitlab",
                "commit",
                f"{object_id}@{sha}",
                {
                    "id": sha,
                    "short_id": sha[:8],
                    "title": message.split("\n", 1)[0],
                    "message": message,
                    "web_url": commit.get("web_url") or f"{project}/-/commit/{sha}",
                    "changes": [],
                },
                acl_hints=acl,
            )
        )
    return items


def _gitlab_file(object_id: str, payload: dict[str, Any]) -> list[SourceItem]:
    """A file at a ref. Proposed raw shape (no connector writes it yet): `project_url`, `path`, `ref`, `text`."""
    project, path, text = (
        payload.get("project_url"),
        payload.get("path"),
        payload.get("text"),
    )
    if not isinstance(project, str) or not project:
        raise MalformedRawObject("GitLab file has no project_url")
    if not isinstance(path, str) or not path:
        raise MalformedRawObject("GitLab file has no path")
    if not isinstance(text, str):
        raise MalformedRawObject("GitLab file has no text (a binary file is not sent)")
    ref = payload.get("ref") if isinstance(payload.get("ref"), str) else ""
    return [
        SourceItem(
            "gitlab",
            "file",
            object_id,
            {
                "path": path,
                "ref": ref,
                "text": text,
                "web_url": f"{project.rstrip('/')}/-/blob/{ref}/{path}",
            },
            acl_hints={"project_path": repo_path(project)},
        )
    ]


_HANDLERS = {
    ("gitlab", "file"): _gitlab_file,
    ("jira", "issue"): _jira_issue,
    ("confluence", "page"): _confluence_page,
    ("gitlab", "merge_request"): _gitlab_merge_request,
}
