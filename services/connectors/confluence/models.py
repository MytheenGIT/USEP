from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from common.source_document import SourceDocument


class ConfluenceVersion(BaseModel):
    number: int
    author: str | None = None
    when: datetime | None = None
    message: str | None = None


class ConfluenceChildRef(BaseModel):
    """A reference to a child page, preserving hierarchy without inlining its body."""

    page_id: str
    title: str
    url: str


class ConfluenceComment(BaseModel):
    comment_id: str
    author: str | None = None
    body: str = ""  # storage-format HTML, as Confluence stores it
    created_at: datetime | None = None


class ConfluenceAttachmentMeta(BaseModel):
    """Attachment metadata plus, when downloaded, where the file was stored."""

    attachment_id: str
    filename: str
    mime_type: str | None = None
    size_bytes: int | None = None
    created_at: datetime | None = None
    stored_ref: str | None = None
    content_hash: str | None = None
    # Why the file was not stored: "Q-SIZE", "disabled", or "download_failed".
    skipped_reason: str | None = None


class ConfluenceDocument(SourceDocument):
    """Normalized Confluence page. Title/content/labels/version/children stay separate."""

    space_key: str
    page_id: str
    content: str = ""
    labels: list[str] = []
    version: ConfluenceVersion
    # Newest first, as returned by the version endpoint (metadata only, no old bodies).
    version_history: list[ConfluenceVersion] = []
    ancestors: list[ConfluenceChildRef] = []
    children: list[ConfluenceChildRef] = []
    comments: list[ConfluenceComment] = []
    attachments: list[ConfluenceAttachmentMeta] = []
