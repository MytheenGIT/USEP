import json
import os

import pytest
from cryptography.exceptions import InvalidTag

from usep.ingestion.raw.envelope import open_envelope, parse, seal


def test_envelope_is_json_and_opens_only_with_the_right_key_and_context() -> None:
    data_key, wrapped = os.urandom(32), os.urandom(60)
    secret_text = b'{"summary":"quarterly report"}'
    blob = seal(secret_text, data_key, wrapped, "local-dev-kek-v1", aad=b"activity-1")

    doc = json.loads(blob)  # the file is valid JSON
    assert set(doc) == {"version", "kek_id", "wrapped_key", "nonce", "ciphertext"}
    assert b"quarantine" not in blob

    envelope = parse(blob)
    assert envelope.kek_id == "local-dev-kek-v1"
    assert open_envelope(envelope, data_key, aad=b"activity-1") == secret_text
    with pytest.raises(InvalidTag):
        open_envelope(envelope, os.urandom(32), aad=b"activity-1")
    with pytest.raises(InvalidTag):
        open_envelope(envelope, data_key, aad=b"activity-2")
