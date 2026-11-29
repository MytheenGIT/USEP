"""Model mixing: a cheap model checks claims first; only its rejections go to the main model."""

from context_engine.domain.answer import Judge
from context_engine.domain.validator import Claim, RetrievedChunk, validate
from gateway.settings import load_settings


class Scripted:
    def __init__(self, model, reply):
        self.model, self.reply, self.calls = model, reply, []

    def complete(self, prompt, purpose):
        self.calls.append(purpose)
        return self.reply


def test_cheap_yes_never_calls_the_main_model():
    fast, strong = Scripted("haiku", "YES"), Scripted("sonnet", "YES")
    assert Judge(fast, strong)("claim", "source") is True
    assert fast.calls == ["judge"] and strong.calls == []


def test_cheap_no_is_confirmed_by_the_main_model():
    fast, strong = Scripted("haiku", "NO"), Scripted("sonnet", "yes, it does")
    assert Judge(fast, strong)("claim", "source") is True
    assert strong.calls == ["judge_escalation"]
    assert (
        Judge(Scripted("haiku", "NO"), Scripted("sonnet", "NO"))("claim", "source")
        is False
    )


def test_without_a_main_model_a_cheap_no_stands():
    assert Judge(Scripted("haiku", "NO"))("claim", "source") is False


def test_judge_makes_a_numeric_claim_supported_instead_of_needs_judge():
    claim = Claim("The timeout is 30 seconds", ["c1"])
    chunk = {
        "c1": RetrievedChunk("c1", "The request timeout is 30 seconds.", {"team-a"})
    }
    assert validate([claim], chunk, {"team-a"})[0].status == "needs_judge"
    assert (
        validate([claim], chunk, {"team-a"}, judge=Judge(Scripted("haiku", "YES")))[
            0
        ].status
        == "supported"
    )


def test_judge_defaults_to_the_main_model_and_a_cheaper_one_is_opt_in(monkeypatch):
    monkeypatch.delenv("USEP_LLM_MODEL", raising=False)
    monkeypatch.delenv("USEP_LLM_JUDGE_MODEL", raising=False)
    settings = load_settings()
    assert (
        settings.llm_model == "claude-sonnet-5-5"
        and settings.llm_judge_model == "claude-sonnet-5-5"
    )
    monkeypatch.setenv("USEP_LLM_JUDGE_MODEL", "claude-haiku-5-5")
    assert load_settings().llm_judge_model == "claude-haiku-5-5"


def bedrock_client():
    import boto3

    return boto3.client(
        "bedrock-runtime",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )  # dummy values; no call leaves the machine


def test_bedrock_adapter_matches_the_converse_api_shape():
    """Checked offline against botocore's own service model, so a wrong parameter or response shape fails."""
    from botocore.stub import Stubber
    from context_engine.adapters.bedrock import BedrockLLM

    client = bedrock_client()
    reply = {
        "output": {
            "message": {"role": "assistant", "content": [{"text": '{"claims": []}'}]}
        },
        "stopReason": "end_turn",
        "usage": {"inputTokens": 3, "outputTokens": 2, "totalTokens": 5},
        "metrics": {"latencyMs": 1},
    }
    with Stubber(client) as stub:
        stub.add_response(
            "converse",
            reply,
            expected_params={
                "modelId": "test-model-id",
                "messages": [{"role": "user", "content": [{"text": "hello"}]}],
                "inferenceConfig": {"maxTokens": 4096},
            },
        )
        assert (
            BedrockLLM("test-model-id", client=client).complete("hello", "answer")
            == '{"claims": []}'
        )
        stub.assert_no_pending_responses()


def test_bedrock_needs_a_model_id_and_the_provider_is_selectable(monkeypatch):
    import dataclasses

    import pytest
    from context_engine.adapters.bedrock import BedrockLLM
    from gateway.api import engine_deps

    from tests.test_api import SETTINGS

    with pytest.raises(ValueError):
        BedrockLLM("", client=object())
    settings = dataclasses.replace(
        SETTINGS,
        llm_provider="bedrock",
        llm_model="test-model-id",
        llm_judge_model="test-model-id",
        aws_region="us-east-1",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    deps = engine_deps(
        settings, lambda tenant=None: None, lambda component, tenant: None
    )
    assert deps.llm.model == "test-model-id" and deps.judge is not None


def test_voyage_separates_a_rejected_input_from_an_outage():
    import httpx
    import pytest

    from usep.adapters.voyage import VoyageEmbedder
    from usep.embeddings import EmbeddingProfile
    from usep.ports.models import EmbeddingInputError

    profile = EmbeddingProfile("p", "voyage", "m", 3)

    def embedder(status):
        def handler(request):
            body = {"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}]}
            return httpx.Response(
                status, json=body if status == 200 else {"detail": "x"}
            )

        return VoyageEmbedder(
            "k",
            profile,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=lambda seconds: None,
        )

    assert embedder(200).embed(["a"]) == [[1.0, 0.0, 0.0]]
    for status in (
        400,
        413,
        422,
    ):  # the input is the problem: the worker may set this chunk aside
        with pytest.raises(EmbeddingInputError):
            embedder(status).embed(["a"])
    for status in (429, 500, 503):  # busy or down: never a reason to skip a chunk
        with pytest.raises(httpx.HTTPStatusError):
            embedder(status).embed(["a"])


def test_openai_embeds_with_the_profile_model_and_size_and_separates_rejects():
    import json

    import httpx
    import pytest

    from usep.adapters.openai import OpenAIEmbedder
    from usep.adapters.voyage import embedder_for
    from usep.embeddings import EmbeddingProfile
    from usep.ports.models import EmbeddingInputError

    profile = EmbeddingProfile("p", "openai", "text-embedding-3-small", 3, batch_size=2)
    sent = []

    def embedder(status):
        def handler(request):
            body = json.loads(request.content)
            sent.append(body)
            data = [
                {"index": i, "embedding": [float(i), 0.0, 0.0]}
                for i in reversed(range(len(body["input"])))
            ]
            return httpx.Response(status, json={"data": data} if status == 200 else {})

        return OpenAIEmbedder(
            "k",
            profile,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=lambda seconds: None,
        )

    assert embedder(200).embed(["a", "b", "c"]) == [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0],
    ]  # in input order, in batches of two
    assert sent[0] == {
        "input": ["a", "b"],
        "model": "text-embedding-3-small",
        "dimensions": 3,
        "encoding_format": "float",
    }
    with pytest.raises(EmbeddingInputError):
        embedder(400).embed(["a"])
    with pytest.raises(httpx.HTTPStatusError):
        embedder(500).embed(["a"])
    assert isinstance(embedder_for(profile, openai_api_key="k"), OpenAIEmbedder)


def test_the_default_embedding_is_text_embedding_3_small_at_512(monkeypatch):
    for name in ("PROVIDER", "MODEL", "DIMENSION"):
        monkeypatch.delenv(f"USEP_EMBEDDING_{name}", raising=False)
    settings = load_settings()
    assert (
        settings.embedding_provider,
        settings.default_embedding_model,
        settings.embedding_dimension,
    ) == ("openai", "text-embedding-3-small", 512)
    monkeypatch.setenv("USEP_EMBEDDING_PROVIDER", "voyage")
    assert load_settings().embedding_dimension == 1024


def test_openai_cuts_long_inputs_and_splits_batches_by_size():
    import json

    import httpx

    from usep.adapters.openai import MAX_INPUT_CHARS, MAX_REQUEST_CHARS, OpenAIEmbedder
    from usep.embeddings import EmbeddingProfile

    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body["input"])
        data = [{"index": i, "embedding": [0.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": data})

    embedder = OpenAIEmbedder(
        "k",
        EmbeddingProfile("p", "openai", "m", 1, batch_size=64),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    texts = ["x" * 20_000] * 60
    assert len(embedder.embed(texts)) == 60
    assert all(len(t) <= MAX_INPUT_CHARS for batch in sent for t in batch)
    assert len(sent) > 1 and all(sum(map(len, b)) <= MAX_REQUEST_CHARS for b in sent)


def test_bedrock_waits_for_a_long_reply_and_does_not_resend_it(monkeypatch):
    from context_engine.adapters.bedrock import BedrockLLM

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    config = BedrockLLM("test-model-id", region="us-east-1").client.meta.config
    assert config.read_timeout == 300 and config.retries["total_max_attempts"] == 1


def test_bedrock_retries_a_throttled_request_but_not_other_errors():
    import pytest
    from botocore.exceptions import ClientError
    from context_engine.adapters.bedrock import BedrockLLM

    def error(code):
        return ClientError({"Error": {"Code": code, "Message": "x"}}, "Converse")

    class Client:
        def __init__(self, *outcomes):
            self.outcomes, self.calls = list(outcomes), 0

        def converse(self, **kwargs):
            self.calls += 1
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    ok = {
        "output": {"message": {"content": [{"text": "hi"}]}},
        "stopReason": "end_turn",
    }
    busy = Client(error("ThrottlingException"), error("ThrottlingException"), ok)
    waits = []
    llm = BedrockLLM("m", client=busy, sleep=waits.append)
    assert (
        llm.complete("p", "answer") == "hi" and busy.calls == 3 and waits == [1.0, 2.0]
    )
    denied = Client(error("AccessDeniedException"))
    with pytest.raises(ClientError):
        BedrockLLM("m", client=denied, sleep=waits.append).complete("p", "answer")
    assert denied.calls == 1
