from collections import Counter

from usep.ingestion.normalize.classify import classify
from usep.ingestion.normalize.redact import mask_payload

FAKE_PAT = "glpat-" + "x" * 20


def test_secret_is_masked_and_counted_without_the_value() -> None:
    counts: Counter[str] = Counter()
    masked = mask_payload({"body": f"token {FAKE_PAT} here"}, counts)
    assert masked == {"body": "token [REDACTED:GITLAB_PAT] here"}
    assert counts == {"GITLAB_PAT": 1}


def test_email_and_name_are_kept() -> None:
    counts: Counter[str] = Counter()
    payload = {"assignee": "Ana Rao <ana@example.com>"}
    assert mask_payload(payload, counts) == payload
    assert classify(payload, {}, counts) == "INTERNAL"


def test_plain_text_is_untouched() -> None:
    counts: Counter[str] = Counter()
    payload = {"title": "Fix login", "tags": ["a", 3, None]}
    assert mask_payload(payload, counts) == payload
    assert not counts


def test_label_defaults_to_internal() -> None:
    assert classify({"title": "Fix login"}, {}, {}) == "INTERNAL"


def test_public_source_is_public_when_nothing_else_applies() -> None:
    assert classify({"title": "Release notes"}, {"visibility": "public"}, {}) == "PUBLIC"


def test_private_source_is_confidential() -> None:
    assert classify({"title": "x"}, {"visibility": "private"}, {}) == "CONFIDENTIAL"
    assert classify({"title": "x"}, {"private": True}, {}) == "CONFIDENTIAL"


def test_confidential_keyword_is_confidential() -> None:
    assert classify({"body": "This is CONFIDENTIAL, do not forward"}, {}, {}) == "CONFIDENTIAL"


def test_masked_secret_is_restricted_and_wins_over_public() -> None:
    counts = Counter({"GITLAB_PAT": 1})
    assert classify({"title": "x"}, {"visibility": "public"}, counts) == "RESTRICTED"
