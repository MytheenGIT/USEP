"""What reading an attachment needs from outside: PDF parsing, OCR and speech to text.

Each port is one library or service, chosen and approved by the team; the processor in the pipeline only calls these.
A port raises ValueError or OSError when it cannot read the input at all (damaged file, unsupported codec); the
processor then skips that file, so one bad attachment never stops the others.
"""

from __future__ import annotations

from typing import Protocol


class PdfReader(Protocol):
    def page_texts(self, data: bytes) -> list[str]:
        """The text layer of each page, in order ('' for a page with none, such as a scan)."""
        ...

    def render_page(self, data: bytes, index: int) -> bytes:
        """Page `index` (from 0) as a PNG image, for OCR."""
        ...


class Ocr(Protocol):
    def image_text(self, image: bytes) -> str:
        """The text found in an image ('' when there is none)."""
        ...


class Transcriber(Protocol):
    def transcribe(self, data: bytes, mime: str) -> str:
        """Speech in an audio file, or in the soundtrack of a video file, as text ('' when there is none)."""
        ...


class KeyframeExtractor(Protocol):
    def keyframes(self, data: bytes) -> list[tuple[float, bytes]]:
        """(seconds from the start, PNG image) for each scene change in a video, in order."""
        ...
