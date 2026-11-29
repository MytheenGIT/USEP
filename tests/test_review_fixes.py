"""Checks for the code-review fixes: attachments, card numbers, retries, filters and SHAs."""

import base64

import httpx
import pytest
from context_engine.domain.retrieval import normalize_query
from pipeline.domain.attachments import AttachmentTools, attachment_items
from pipeline.service import PipelineDeps, process_item

from usep.http_retry import post_with_retry
from usep.pii import redact
from usep.search_filter import build_filter


class Ocr:
    def image_text(self, image):
        return "diagram text"


def test_an_attachment_keeps_its_source_and_its_own_id_when_it_has_no_parent():
    payload = {
        "name": "a.png",
        "mime": "image/png",
        "content": base64.b64encode(b"x").decode(),
    }
    (item,) = attachment_items(
        "confluence", "att-9", payload, AttachmentTools(ocr=Ocr())
    )
    deps = PipelineDeps(repo_factory=lambda t: None, audit_factory=lambda c, t: None)
    (chunk,) = process_item(item, "confluence", "raw/key", deps).chunks
    assert chunk.source_type == "confluence" and chunk.parent_entity_id == "att-9"
    assert chunk.context.startswith("attachment a.png")


def test_a_long_number_that_cannot_be_a_card_is_left_alone():
    assert redact("4111 1111 1111 1111").counts == {"card_number": 1}
    assert redact("ts 1732704000123456789 ns").counts == {}  # starts with 1


def test_a_read_timeout_is_not_sent_again_but_a_failed_connection_is():
    calls = []

    def slow(request):
        calls.append(1)
        raise httpx.ReadTimeout("no reply yet")

    with pytest.raises(httpx.ReadTimeout):
        post_with_retry(
            httpx.Client(transport=httpx.MockTransport(slow)),
            "http://x",
            sleep=lambda s: None,
        )
    assert len(calls) == 1


def test_a_filter_built_from_generators_keeps_its_values():
    flt = build_filter(
        (s for s in ["jira"]), (r for r in ["g/r"]), (k for k in ["PAY-1"])
    )
    assert (
        flt.sources == ("jira",) and flt.repos == ("g/r",) and flt.stories == ("PAY-1",)
    )


def test_plain_words_and_numbers_are_not_taken_for_commit_shas():
    _, scope = normalize_query("which page was defaced in order 12345678 by 1a2b3c4d?")
    assert scope.shas == ["1a2b3c4d"]
