"""USEP standards, section 4 and 5: tenant IDs, audit event fields, filter before storage."""

import pytest

from usep.ids import check_tenant_id, new_id
from usep.pii import redact_payload

CARD = "4111 1111 1111 1111"  # a Luhn-valid test card number


def test_tenant_id_must_be_a_uuid_v7():
    tenant = str(new_id())
    assert check_tenant_id(tenant) == tenant
    assert check_tenant_id(
        "00000000-0000-7000-8000-000000000000"
    )  # the USEP .env.example value
    for bad in (
        "tenant1",
        "",
        "12345678-1234-4234-8234-123456789012",
    ):  # last one is a UUID v4
        with pytest.raises(ValueError):
            check_tenant_id(bad)


def test_payload_filter_cleans_free_text_and_leaves_identifiers_alone():
    payload = {
        "key": "P-1",
        "id": "123456789012",
        "web_url": "https://x.atlassian.net/wiki/pages/123456789012/T",
        "sha": "3f9c2ab4d5e6f708192a3b4c5d6e7f8091a2b3c4",
        "path": "src/charge_4111111111111111.py",
        "fields": {
            "summary": f"card {CARD} in logs",
            "description": {
                "type": "doc",
                "content": [{"type": "text", "text": f"pay with {CARD}"}],
            },
        },
        "changes": [{"diff": f"+card = '{CARD}'"}],
        "files": {"a.py": f"CARD = '{CARD}'"},
    }
    clean, counts = redact_payload(payload)
    assert counts == {"card_number": 4}
    assert CARD not in str(clean)
    for untouched in ("key", "id", "web_url", "sha", "path"):
        assert clean[untouched] == payload[untouched]
    assert payload["fields"]["summary"].startswith(
        "card 4111"
    )  # the input is not modified
