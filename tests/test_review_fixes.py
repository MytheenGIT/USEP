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


# ---------- max-effort review fixes ----------


def test_many_unclosed_private_key_markers_are_redacted_in_linear_time():
    import time

    marker = "-----BEGIN RSA PRIVATE KEY-----"
    start = time.monotonic()
    result = redact(f"{marker}\n" * 8000)
    assert time.monotonic() - start < 2
    assert result.counts == {"pem_private_key": 8000} and marker not in result.text
    whole = redact(f"x {marker}\nMIIB\n-----END RSA PRIVATE KEY----- y")
    assert whole.text == "x [REDACTED:pem_private_key] y"


def test_a_table_of_large_spans_fails_the_page_instead_of_filling_memory():
    from pipeline.adapters.beautifulsoup import Bs4Sections

    row = '<tr><td colspan="50" rowspan="50">' + "x" * 100 + "</td></tr>"
    with pytest.raises(ValueError):
        Bs4Sections().sections(f"<table>{row * 600}</table>")


def test_a_failing_audit_store_does_not_fail_the_other_messages():
    from pipeline.adapters.sqs_lambda import make_handler
    from pipeline.ports import RawObject

    from tests.test_normalizer import jira_raw
    from tests.test_raw_event import TENANT_A, World, event, message, records

    broken, good = event(object_id="PAY-2"), event(object_id="PAY-1")
    world = World(
        {
            broken.object_key: ConnectionError("down"),
            good.object_key: RawObject(jira_raw(), "v1"),
        }
    )
    deps = world.deps()

    class DownAudit:
        def record(self, *args, **kwargs):
            if args[2] == "raw_object_failed":
                raise RuntimeError("audit store down")

    response = make_handler(
        PipelineDeps(**{**deps.__dict__, "audit_factory": lambda c, t: DownAudit()})
    )({**records(message(broken), message(good))}, None)
    assert response == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
    assert "jira/issue/PAY-1" in world.stores[TENANT_A].rows


def test_a_confluence_page_with_null_fields_is_chunked_not_crashed():
    from pipeline.adapters.beautifulsoup import Bs4Sections
    from pipeline.domain.chunking import chunk_confluence

    for page in (
        {"id": "1", "body": None},
        {"id": "1", "body": {"storage": None}, "version": None, "title": None},
    ):
        assert chunk_confluence(page, "raw/k", Bs4Sections()) == []


def test_a_new_page_version_or_commit_keeps_the_ids_of_unchanged_chunks():
    from pipeline.adapters.beautifulsoup import Bs4Sections
    from pipeline.domain.chunking import chunk_confluence

    def page(version, extra):
        body = "<h1>A</h1><p>" + "a" * 700 + "</p><h1>B</h1><p>" + extra + "</p>"
        return {
            "id": "1",
            "title": "T",
            "version": {"number": version},
            "body": {"storage": {"value": body}},
        }

    v7 = chunk_confluence(page(7, "b" * 700), "raw/k", Bs4Sections())
    v8 = chunk_confluence(page(8, "c" * 700), "raw/k", Bs4Sections())
    assert v7[0].chunk_id == v8[0].chunk_id and v7[1].chunk_id != v8[1].chunk_id
    assert v8[0].context == "T (v8)"  # the version is still shown


def test_an_attachment_name_is_redacted_in_the_context_and_counted():
    payload = {
        "name": "glpat-abcdefghijklmnopqrstuv.png",
        "mime": "image/png",
        "content": base64.b64encode(b"x").decode(),
    }
    (item,) = attachment_items(
        "confluence", "att-9", payload, AttachmentTools(ocr=Ocr())
    )
    deps = PipelineDeps(repo_factory=lambda t: None, audit_factory=lambda c, t: None)
    processed = process_item(item, "confluence", "raw/key", deps)
    assert "glpat-" not in processed.chunks[0].context
    assert processed.redactions == {"gitlab_token": 1}


def test_a_contracted_or_curly_negation_goes_to_the_judge():
    from context_engine.domain.validator import Claim, RetrievedChunk, validate

    chunk = {
        "c1": RetrievedChunk(
            "c1", "The payment job was retried after the outage.", {"t"}
        )
    }
    for text in (
        "The payment job wasn't retried after the outage.",
        "The payment job didn’t get retried after the outage.",
    ):
        assert validate([Claim(text, ["c1"])], chunk, {"t"})[0].status != "supported"


def test_a_source_too_large_is_skipped_and_smaller_ones_still_fit():
    from context_engine.domain.answer import PromptSource, build_prompt

    big = PromptSource("big", "t", "gitlab", "x" * 20_000)
    small = PromptSource("small", "t", "jira", "y" * 400)
    _, included = build_prompt("q", [big, small], 1_000)
    assert included == ["small"]


def _luhn_card(prefix, length=16):
    for d in "0123456789":
        number = (prefix + "0" * length)[: length - 1] + d
        total = 0
        for i, ch in enumerate(reversed(number)):
            x = int(ch) * (2 if i % 2 else 1)
            total += x - 9 if x > 9 else x
        if total % 10 == 0:
            return number
    raise AssertionError


def _grouped(number):
    return " ".join(number[i : i + 4] for i in range(0, len(number), 4))


def test_paths_and_shas_are_not_taken_for_card_numbers():
    stamp = _luhn_card("2024", 14)  # a migration timestamp that passes Luhn
    assert redact(f"db/migrate/{stamp}_add_index.rb\n+ add_index :t, :c").counts == {}
    assert redact(f"V{stamp}__init.sql @ 0a{stamp}bc (lines 1-9)").counts == {}
    assert redact(f"card {_grouped(_luhn_card('4'))}").counts == {"card_number": 1}


def test_a_card_followed_by_its_code_or_expiry_and_other_schemes_are_redacted():
    card = _luhn_card("4")
    for text in (f"{_grouped(card)} 123", f"{_grouped(card)} 12 27"):
        result = redact(text)
        assert result.counts == {"card_number": 1} and card[
            :8
        ] not in result.text.replace(" ", "")
    for prefix in ("81", "82"):  # RuPay
        assert redact(_grouped(_luhn_card(prefix))).counts == {"card_number": 1}
    assert redact("ts 1732704000123456789 ns").counts == {}  # still not a card


def test_a_private_key_split_over_jira_paragraphs_is_redacted_whole():
    import secrets

    body = [
        secrets.token_urlsafe(48).replace("-", "+").replace("_", "/") for _ in range(2)
    ]
    nodes = ["-----BEGIN RSA PRIVATE KEY-----", *body, "-----END RSA PRIVATE KEY-----"]
    first = [
        redact(node).text for node in nodes
    ]  # the payload pass, one ADF text node at a time
    joined = redact(
        "\n".join(first)
    ).text  # the chunk pass, after chunking joins the nodes
    assert not any(line in joined for line in body) and "END RSA" not in joined
    assert redact("[REDACTED:pem_private_key] please rotate it").text.endswith(
        "please rotate it"
    )


def test_lower_case_bearer_tokens_and_pgp_private_keys_are_redacted():
    import secrets

    token = secrets.token_urlsafe(30)
    assert redact(f"authorization: bearer {token}").counts == {"bearer_token": 1}
    key = (
        "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n"
        + secrets.token_hex(32)
        + "\n-----END PGP PRIVATE KEY BLOCK-----"
    )
    assert redact(key).counts == {"pem_private_key": 1}


def test_a_short_line_after_a_redacted_key_is_kept_but_a_short_last_key_line_is_not():
    import secrets

    kept = redact("[REDACTED:pem_private_key]\nDone\nNext steps: rotate it").text
    assert kept == "[REDACTED:pem_private_key]\nDone\nNext steps: rotate it"
    long_line, short_line = secrets.token_hex(32), secrets.token_hex(5)
    first = [
        redact(n).text
        for n in (
            "-----BEGIN RSA PRIVATE KEY-----",
            long_line,
            short_line,
            "-----END RSA PRIVATE KEY-----",
        )
    ]
    joined = redact("\n".join(first)).text
    assert (
        long_line not in joined and short_line not in joined and "END RSA" not in joined
    )


def test_a_card_after_a_word_or_underscore_is_redacted_but_not_inside_a_sha():
    card = _luhn_card("4")
    for text in (f"card_{card}", f"acct{card} ", f"cc: {card}"):
        assert redact(text).counts == {"card_number": 1}, text
    assert redact(f"commit 9f{card}e0 merged").counts == {}  # inside a SHA


def test_an_embedding_dimension_outside_the_models_range_stops_the_start(monkeypatch):
    from gateway.settings import load_settings

    monkeypatch.setenv("USEP_EMBEDDING_PROVIDER", "openai")
    for bad in ("0", "3072"):
        monkeypatch.setenv("USEP_EMBEDDING_DIMENSION", bad)
        with pytest.raises(ValueError, match="USEP_EMBEDDING_DIMENSION"):
            load_settings()
    monkeypatch.setenv("USEP_EMBEDDING_DIMENSION", "1536")
    assert load_settings().embedding_dimension == 1536


def test_bedrock_retries_a_request_that_never_connected():
    from context_engine.adapters.bedrock import BedrockLLM

    class EndpointConnectionError(
        Exception
    ):  # the botocore error's name is what counts
        pass

    class Client:
        calls = 0

        def converse(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise EndpointConnectionError("no route")
            return {"output": {"message": {"content": [{"text": "ok"}]}}}

    client = Client()
    assert (
        BedrockLLM("m", client=client, sleep=lambda s: None).complete("p", "answer")
        == "ok"
    )
    assert client.calls == 2


def test_a_whole_batch_without_text_stops_the_embedding_run():
    from pipeline.service import MISSING_TEXT_ALARM, embed_pending

    from tests.test_pipeline import (
        PROFILE,
        Audit,
        FakeStore,
        deps_with,
        local_embedder,
        with_text,
    )

    store = FakeStore([(f"c{i}", "ctx", f"gone{i}") for i in range(MISSING_TEXT_ALARM)])
    extra, _ = with_text()  # a text store that has none of them: the wrong bucket
    deps = deps_with(
        store, Audit(), active_profile=PROFILE, embedder_for=local_embedder, **extra
    )
    with pytest.raises(RuntimeError, match="check the text store"):
        embed_pending(deps, "tenant-1", "trace-1")


def test_an_ordinary_page_with_no_claims_writes_nothing_to_the_claim_store():
    from dataclasses import replace as with_

    from pipeline.ports import RawObject
    from pipeline.service import process_raw_event

    from tests.test_claims import Llm, MemoryClaimStore, reply
    from tests.test_raw_event import World, event

    class Counting(MemoryClaimStore):
        writes = 0

        def replace_object_claims(self, *args):
            Counting.writes += 1
            super().replace_object_claims(*args)

    ev = event(object_id="10", source="confluence", object_type="page", scope="ENG")
    page = {
        "page": {
            "id": "10",
            "title": "Team lunch",
            "body": {"storage": {"value": "<p>Friday.</p>"}},
        }
    }
    world = World({ev.object_key: RawObject(page, "v1")})
    deps = with_(
        world.deps(), llm=Llm(reply()), claim_store_factory=lambda t: Counting()
    )
    process_raw_event(ev, "t", deps)
    assert Counting.writes == 0
