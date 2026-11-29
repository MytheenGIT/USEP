"""Attachment processor (P-002): the text in a PDF, an image, an audio file or a video, with a label for where it was.

- PDF: the text layer, page by page. A page with almost no text (a scan) goes through OCR instead.
- Image: OCR.
- Audio: a transcript.
- Video: a transcript of the soundtrack, plus OCR of each keyframe (slides and screen shares carry the text).

The result is a list of `Segment`s, each with a label ("page 3", "page 3 (ocr)", "transcript", "00:12:05") that becomes
part of the chunk context so a citation can point at the page or the moment. Which files arrive, and how their bytes
reach the worker, is the connector owner's choice; this module only turns bytes into text. A tool that is not
configured (no OCR, say) means that kind of text is not extracted: the file still yields what the other tools find.
The text is redacted by the normal pipeline filter afterwards, like any other text.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

from pipeline.domain.item import SourceItem
from pipeline.domain.normalizer import MalformedRawObject
from usep.ports.attachments import KeyframeExtractor, Ocr, PdfReader, Transcriber

MAX_ATTACHMENT_BYTES = 50_000_000  # shortcut: no streaming, larger files are skipped; raise with the real file mix
MIN_PAGE_CHARS = 20  # a page with less text than this is treated as a scan
MAX_PDF_PAGES = 500
MAX_KEYFRAMES = 200


@dataclass(frozen=True)
class Segment:
    label: str
    text: str


@dataclass(frozen=True)
class AttachmentTools:
    pdf: PdfReader | None = None
    ocr: Ocr | None = None
    transcriber: Transcriber | None = None
    keyframes: KeyframeExtractor | None = None


def _clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def _pdf(data: bytes, tools: AttachmentTools) -> list[Segment]:
    if tools.pdf is None:
        return []
    segments: list[Segment] = []
    for index, raw in enumerate(tools.pdf.page_texts(data)[:MAX_PDF_PAGES]):
        text, page = raw.strip(), index + 1
        if len(text) >= MIN_PAGE_CHARS:
            segments.append(Segment(f"page {page}", text))
        elif tools.ocr is not None:
            scanned = tools.ocr.image_text(tools.pdf.render_page(data, index)).strip()
            if scanned:
                segments.append(Segment(f"page {page} (ocr)", scanned))
        elif text:
            segments.append(Segment(f"page {page}", text))
    return segments


def _video(data: bytes, mime: str, tools: AttachmentTools) -> list[Segment]:
    segments: list[Segment] = []
    if tools.transcriber is not None:
        spoken = tools.transcriber.transcribe(data, mime).strip()
        if spoken:
            segments.append(Segment("transcript", spoken))
    if tools.keyframes is not None and tools.ocr is not None:
        shown_before = ""
        for seconds, image in tools.keyframes.keyframes(data)[:MAX_KEYFRAMES]:
            shown = tools.ocr.image_text(image).strip()
            if (
                shown and shown != shown_before
            ):  # a slide on screen for minutes is one segment
                segments.append(Segment(_clock(seconds), shown))
                shown_before = shown
    return segments


def extract_segments(mime: str, data: bytes, tools: AttachmentTools) -> list[Segment]:
    """The text in one attachment. Empty for a type nobody handles, an empty or oversized file, or one no tool can read."""
    if not data or len(data) > MAX_ATTACHMENT_BYTES:
        return []
    kind = mime.split(";")[0].strip().lower()
    try:
        if kind == "application/pdf":
            return _pdf(data, tools)
        if kind.startswith("image/"):
            text = tools.ocr.image_text(data).strip() if tools.ocr else ""
            return [Segment("image", text)] if text else []
        if kind.startswith("audio/"):
            text = (
                tools.transcriber.transcribe(data, kind).strip()
                if tools.transcriber
                else ""
            )
            return [Segment("transcript", text)] if text else []
        if kind.startswith("video/"):
            return _video(data, kind, tools)
    except Exception:  # noqa: BLE001 - any library's own error on a damaged file: skip the file, not the message
        return []
    return []


def attachment_items(
    source: str,
    object_id: str,
    payload: dict[str, Any],
    tools: AttachmentTools | None,
) -> list[SourceItem]:
    """A raw attachment as one item whose text segments the chunker takes. No tools, or no text found: no items.

    Proposed raw shape (no connector writes it yet): `parent` (the id of the page or issue it hangs on), `name`,
    `mime` and `content` (base64). A payload that is not that shape raises `MalformedRawObject`.
    """
    mime, content = payload.get("mime"), payload.get("content")
    if not isinstance(mime, str) or not isinstance(content, str):
        raise MalformedRawObject("attachment has no mime type or content")
    try:
        data = base64.b64decode(content, validate=True)
    except ValueError as error:
        raise MalformedRawObject("attachment content is not base64") from error
    segments = extract_segments(mime, data, tools) if tools else []
    if not segments:
        return []
    name, parent = payload.get("name"), payload.get("parent")
    return [
        SourceItem(
            source,
            "attachment",
            object_id,
            {
                "name": name if isinstance(name, str) else "attachment",
                "parent": parent if isinstance(parent, str) and parent else object_id,
                "segments": [{"label": s.label, "text": s.text} for s in segments],
            },
        )
    ]
