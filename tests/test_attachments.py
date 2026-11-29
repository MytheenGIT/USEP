"""The attachment processor: bytes to labelled text, with fakes for the PDF, OCR and speech tools."""

from dataclasses import replace

from pipeline.domain.attachments import (
    MAX_ATTACHMENT_BYTES,
    AttachmentTools,
    Segment,
    extract_segments,
)
from pipeline.domain.item import SourceItem
from pipeline.service import PipelineDeps, process_item

LONG = "This page has a real text layer."


class FakePdf:
    def __init__(self, pages):
        self.pages = pages

    def page_texts(self, data):
        return self.pages

    def render_page(self, data, index):
        return f"png{index}".encode()


class FakeOcr:
    def image_text(self, image):
        return {b"png1": "scanned words"}.get(image, image.decode(errors="ignore"))


class FakeSpeech:
    def transcribe(self, data, mime):
        return "we agreed to ship on Friday"


class FakeFrames:
    def keyframes(self, data):
        return [(0.0, b"Slide A"), (30.0, b"Slide A"), (3725.0, b"Slide B"), (9.0, b"")]


def test_a_pdf_page_with_a_text_layer_is_read_and_a_scanned_page_goes_through_ocr():
    tools = AttachmentTools(pdf=FakePdf([LONG, "  ", "x"]), ocr=FakeOcr())
    assert extract_segments("application/pdf", b"%PDF", tools) == [
        Segment("page 1", LONG),
        Segment("page 2 (ocr)", "scanned words"),
        Segment("page 3 (ocr)", "png2"),
    ]


def test_without_ocr_a_scanned_page_keeps_what_little_text_it_has_and_a_blank_one_gives_nothing():
    tools = AttachmentTools(pdf=FakePdf([LONG, "", "ok"]))
    assert [s.label for s in extract_segments("application/pdf", b"x", tools)] == [
        "page 1",
        "page 3",
    ]


def test_an_image_is_ocrd_and_audio_is_transcribed():
    tools = AttachmentTools(ocr=FakeOcr(), transcriber=FakeSpeech())
    assert extract_segments("image/png", b"hello", tools) == [Segment("image", "hello")]
    assert extract_segments("audio/mpeg", b"x", tools) == [
        Segment("transcript", "we agreed to ship on Friday")
    ]


def test_a_video_gives_a_transcript_and_each_new_slide_once_stamped_with_its_time():
    tools = AttachmentTools(
        ocr=FakeOcr(), transcriber=FakeSpeech(), keyframes=FakeFrames()
    )
    got = extract_segments("video/mp4; codecs=avc1", b"x", tools)
    assert [s.label for s in got] == ["transcript", "00:00:00", "01:02:05"]
    assert got[2].text == "Slide B"


def test_unknown_types_empty_and_oversized_files_give_nothing():
    tools = AttachmentTools(
        pdf=FakePdf([LONG]), ocr=FakeOcr(), transcriber=FakeSpeech()
    )
    assert extract_segments("application/zip", b"x", tools) == []
    assert extract_segments("application/pdf", b"", tools) == []
    assert (
        extract_segments("audio/mpeg", b"x" * (MAX_ATTACHMENT_BYTES + 1), tools) == []
    )
    assert extract_segments("image/png", b"x", AttachmentTools()) == []


def test_a_damaged_file_is_skipped_without_raising():
    class Broken(FakePdf):
        def page_texts(self, data):
            raise ValueError("damaged")

    assert (
        extract_segments("application/pdf", b"x", AttachmentTools(pdf=Broken([]))) == []
    )


def test_attachment_text_is_chunked_with_its_place_as_context_and_redacted_like_any_text():
    segments = [{"label": "page 2", "text": "card 4111 1111 1111 1111 on file"}]
    item = SourceItem(
        "confluence",
        "attachment",
        "att-1",
        {"name": "spec.pdf", "parent": "10", "segments": segments},
    )
    deps = PipelineDeps(repo_factory=lambda t: None, audit_factory=lambda c, t: None)
    result = process_item(item, "confluence", "raw/key", deps)
    (chunk,) = result.chunks
    assert (
        chunk.context == "attachment spec.pdf / page 2"
        and chunk.parent_entity_id == "10"
    )
    assert "4111" not in chunk.text and result.redactions


def attachment_event(content):
    from tests.test_raw_event import event

    return event(object_id="att-1", source="confluence", object_type="attachment"), {
        "parent": "10",
        "name": "spec.pdf",
        "mime": "application/pdf",
        "content": content,
    }


def test_a_raw_attachment_goes_through_the_worker_to_stored_chunks_and_a_broken_one_is_refused():
    import base64

    import pytest
    from pipeline.domain.normalizer import MalformedRawObject
    from pipeline.ports import RawObject
    from pipeline.service import process_raw_event

    from tests.test_raw_event import World

    ev, payload = attachment_event(base64.b64encode(b"%PDF").decode())
    world = World({ev.object_key: RawObject(payload, "v1")})
    deps = replace(
        world.deps(), attachment_tools=AttachmentTools(pdf=FakePdf([LONG, "", ""]))
    )
    assert process_raw_event(ev, "t", deps).chunks == 1
    (tenant_store,) = world.stores.values()
    (chunk,) = tenant_store.rows["confluence/attachment/att-1"][1]
    assert (
        chunk.context == "attachment spec.pdf / page 1"
        and chunk.parent_entity_id == "10"
    )
    assert process_raw_event(ev, "t", world.deps()).status == "skipped"  # no tools set
    ev2, bad = attachment_event("not base64!")
    world.reader.objects[ev2.object_key] = RawObject(bad, "v1")
    with pytest.raises(MalformedRawObject):
        process_raw_event(ev2, "t", deps)


def test_a_tool_that_fails_with_its_own_error_type_skips_the_file():
    class Odd(Exception):
        pass

    class Broken(FakePdf):
        def page_texts(self, data):
            raise Odd("library error")

    assert (
        extract_segments("application/pdf", b"x", AttachmentTools(pdf=Broken([]))) == []
    )
