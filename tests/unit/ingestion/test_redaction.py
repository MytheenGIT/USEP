from __future__ import annotations

import pytest

from usep.ingestion.runtime.redaction import redact_headers, redact_text


def test_redact_headers_covers_every_listed_name_case_insensitively() -> None:
    headers = {
        "Authorization": "Bearer abc123",
        "PRIVATE-TOKEN": "glpat-xyz",  # SYNTHETIC
        "Cookie": "session=abc",
        "Set-Cookie": "session=abc; Path=/",
        "JOB-TOKEN": "xyz",
        "X-API-KEY": "xyz",
        "Proxy-Authorization": "Basic abc",
        "Accept": "application/json",
    }
    redacted = redact_headers(headers)
    for name in (
        "Authorization",
        "PRIVATE-TOKEN",
        "Cookie",
        "Set-Cookie",
        "JOB-TOKEN",
        "X-API-KEY",
        "Proxy-Authorization",
    ):
        assert redacted[name] == "<redacted>"
    assert redacted["Accept"] == "application/json"


def test_redact_headers_does_not_mutate_input() -> None:
    original = {"Authorization": "Bearer abc123"}
    redact_headers(original)
    assert original["Authorization"] == "Bearer abc123"


def test_redact_text_hides_bearer_token() -> None:
    text = "call failed: Bearer abcdefgh12345678 was rejected"
    redacted = redact_text(text)
    assert "abcdefgh12345678" not in redacted
    assert "Bearer <redacted>" in redacted


@pytest.mark.parametrize(
    "secret",
    [
        "glpat-" + "a" * 20,  # SYNTHETIC
        "ATATT3" + "x" * 25,  # SYNTHETIC
        "AKIA" + "Q" * 16,  # SYNTHETIC
        "-----BEGIN RSA PRIVATE KEY-----",
    ],
)
def test_redact_text_masks_every_secret_shape_the_detector_knows(secret: str) -> None:
    redacted = redact_text(f"request failed: PRIVATE-TOKEN: {secret} was rejected")

    assert secret not in redacted
    assert "<redacted>" in redacted


@pytest.mark.parametrize(
    "name", ["X-Gitlab-Token", "x-amz-security-token", "X-AUTH-TOKEN", "x-vault-token", "X-Atlassian-Token"]
)
def test_more_credential_headers_are_redacted(name: str) -> None:
    assert redact_headers({name: "secret-value", "Accept": "application/json"}) == {
        name: "<redacted>",
        "Accept": "application/json",
    }


def test_redact_text_removes_the_whole_private_key_not_only_its_header() -> None:
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAbase64bodyline1\nbase64bodyline2\n-----END RSA PRIVATE KEY-----"

    redacted = redact_text(f"could not load key: {key} (see log)")

    assert "base64body" not in redacted
    assert "END RSA" not in redacted
    assert redacted.startswith("could not load key: <redacted>")
    assert redacted.endswith("(see log)")


def test_redact_text_removes_a_private_key_that_was_cut_short() -> None:
    redacted = redact_text("error: -----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC")

    assert "MIIEvQ" not in redacted


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_bearer_tokens_are_redacted_whatever_the_case(scheme: str) -> None:
    redacted = redact_text(f"authorization: {scheme} abcdefghij0123456789klmnop")

    assert "abcdefghij" not in redacted


def test_bearer_token_with_base64_characters_is_redacted_whole() -> None:
    from usep.ingestion.runtime.redaction import redact_text

    text = "Authorization: Bearer abcd/efgh+ijklmnopqrstuvwxyz0123~tail failed"  # SYNTHETIC

    assert redact_text(text) == "Authorization: Bearer <redacted> failed"
