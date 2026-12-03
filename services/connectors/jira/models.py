from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from common.source_document import SourceDocument


class JiraComment(BaseModel):
    comment_id: str
    author: str | None = None
    body: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    raw: dict[str, Any]


class JiraChangelogEntry(BaseModel):
    change_id: str
    author: str | None = None
    created_at: datetime | None = None
    field: str
    from_value: str | None = None
    to_value: str | None = None
    raw: dict[str, Any]


class JiraLink(BaseModel):
    """One issue link: ``direction`` is "outward" or "inward" as Jira names it (for example "blocks")."""

    link_type: str
    direction: str
    issue_key: str
    summary: str | None = None
    status: str | None = None


class JiraAttachmentMeta(BaseModel):
    """Attachment metadata plus, when downloaded, where the binary was stored."""

    attachment_id: str
    filename: str
    mime_type: str | None = None
    size_bytes: int | None = None
    url: str
    created_at: datetime | None = None
    stored_ref: str | None = None
    content_hash: str | None = None
    # Why the binary was not stored: "Q-SIZE" (over the limit), "disabled", or "download_failed".
    skipped_reason: str | None = None


class JiraDocument(SourceDocument):
    """Normalized Jira issue. Comments and changelog stay separate fields.

    ``description`` and comment bodies are Markdown converted from ADF, so
    headings and acceptance-criteria blocks survive for the chunker.
    """

    issue_key: str
    summary: str
    description: str | None = None
    status: str
    priority: str | None = None
    issue_type: str | None = None
    project_key: str | None = None
    labels: list[str] = []
    components: list[str] = []
    fix_versions: list[str] = []
    parent_key: str | None = None
    resolution: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    comments: list[JiraComment] = []
    changelog: list[JiraChangelogEntry] = []
    attachments: list[JiraAttachmentMeta] = []
    assignee: str | None = None
    reporter: str | None = None
    linked_issues: list[JiraLink] = []
