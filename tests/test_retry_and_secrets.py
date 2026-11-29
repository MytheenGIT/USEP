"""Retries on a busy service, the token limit by purpose, and secrets in the sensitive-data filter."""

import json

import httpx
import pytest
from context_engine.adapters.anthropic import AnthropicLLM

from usep.http_retry import MAX_WAIT_SECONDS, post_with_retry
from usep.pii import redact


def client_returning(calls, *statuses, retry_after=None):
    def handler(request):
        calls.append(1)
        status = statuses[min(len(calls) - 1, len(statuses) - 1)]
        headers = {"retry-after": retry_after} if retry_after else {}
        return httpx.Response(status, headers=headers)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_a_busy_service_is_retried_with_exponential_waits_until_it_answers():
    calls, waits = [], []
    client = client_returning(calls, 429, 503, 200)
    assert post_with_retry(client, "http://x", sleep=waits.append).status_code == 200
    assert len(calls) == 3 and waits == [1.0, 2.0]


def test_the_wait_follows_retry_after_but_never_exceeds_the_cap():
    calls, waits = [], []
    client = client_returning(calls, 429, 200, retry_after="7")
    post_with_retry(client, "http://x", sleep=waits.append)
    assert waits == [7.0]
    calls.clear()
    waits.clear()
    client = client_returning(calls, 500, retry_after="9999")
    assert post_with_retry(client, "http://x", sleep=waits.append).status_code == 500
    assert len(calls) == 3 and waits == [MAX_WAIT_SECONDS, MAX_WAIT_SECONDS]


def test_a_rejected_request_is_not_retried():
    calls = []
    client = client_returning(calls, 400)
    assert post_with_retry(client, "http://x", sleep=lambda s: None).status_code == 400
    assert len(calls) == 1


def test_a_dropped_connection_is_retried_and_then_raised():
    calls = []

    def drops(request):
        calls.append(1)
        raise httpx.ConnectError("down")

    client = httpx.Client(transport=httpx.MockTransport(drops))
    with pytest.raises(httpx.ConnectError):
        post_with_retry(client, "http://x", sleep=lambda s: None)
    assert len(calls) == 3


def test_a_claim_extraction_call_may_return_more_than_an_answer():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})

    llm = AnthropicLLM(
        "k", "m", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    llm.complete("p", "answer")
    llm.complete("p", "claim_extraction")
    assert seen == [4096, 8192]


def test_no_temperature_is_sent_and_a_cut_or_refused_reply_raises():
    from usep.ports.models import IncompleteReply

    bodies, replies = [], iter(["end_turn", "max_tokens", "refusal"])

    def handler(request):
        bodies.append(json.loads(request.content))
        body = {
            "content": [{"type": "text", "text": "x"}],
            "stop_reason": next(replies),
        }
        return httpx.Response(200, json=body)

    llm = AnthropicLLM(
        "k", "m", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert llm.complete("p", "answer") == "x"
    for _ in range(2):
        with pytest.raises(IncompleteReply):
            llm.complete("p", "answer")
    assert all("temperature" not in b for b in bodies)


def test_a_cut_reply_is_a_refusal_not_an_outage_and_never_a_judge_yes():
    from context_engine.domain.answer import Judge, generate_claims

    from usep.ports.models import IncompleteReply

    class Cut:
        model = "m"

        def complete(self, prompt, purpose):
            raise IncompleteReply(purpose)

    assert generate_claims(Cut(), "p") == (None, "")
    assert Judge(Cut(), Cut())("claim", "source") is False


# Fake secrets, built at run time so no line in this file looks like a real one to a secret scanner.
PEM_LABEL = "PRIVATE" + " KEY"
KEY = f"-----BEGIN RSA {PEM_LABEL}-----\nMIIabc\ndef\n-----END RSA {PEM_LABEL}-----"
AWS_KEY = "AK" + "IA" + "Q" * 16
GITLAB_TOKEN = "glp" + "at-" + "a" * 20
ATLASSIAN_TOKEN = "ATA" + "TT3" + "b" * 20
BEARER = "Bear" + "er " + "c" * 30


def test_each_kind_of_secret_is_redacted_whole_and_counted_by_kind():
    text = (
        f"aws {AWS_KEY} token {GITLAB_TOKEN} {KEY} "
        f"Authorization: {BEARER} {ATLASSIAN_TOKEN} fine text"
    )
    result = redact(text)
    assert result.counts == {
        "pem_private_key": 1,
        "aws_access_key": 1,
        "gitlab_token": 1,
        "atlassian_token": 1,
        "bearer_token": 1,
    }
    assert "MIIabc" not in result.text and "AKIA" not in result.text
    assert "fine text" in result.text


def test_a_lone_private_key_header_is_redacted_and_look_alikes_are_left_alone():
    assert redact(f"a lone -----BEGIN {PEM_LABEL}----- header").counts == {
        "pem_private_key": 1
    }
    assert redact("the AKIA prefix alone and Bearer short").counts == {}
