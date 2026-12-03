from __future__ import annotations

import asyncio
import hashlib
import uuid

from console_api.auth import credentials_match, hash_password, verify_password
from container import _kek
from config import Settings
from usep.adapters.local_kek.key_store import LocalKeyEncryption


def test_password_hash_verifies_only_the_right_password() -> None:
    stored = hash_password("s3cret")
    assert "s3cret" not in stored
    assert "$" not in stored and ":" not in stored
    assert verify_password("s3cret", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("s3cret", "not-a-hash")


def test_credentials_match_needs_the_user_and_the_password() -> None:
    stored = hash_password("s3cret")
    assert credentials_match("admin", stored, "admin", "s3cret")
    assert not credentials_match("admin", stored, "admin", "nope")
    assert not credentials_match("admin", "", "admin", "s3cret")


def test_encryption_key_is_sha256_of_the_secret_and_wraps_round_trip() -> None:
    key = _kek(Settings(_env_file=None, encryption_secret="passphrase"))  # type: ignore[call-arg]
    assert key == hashlib.sha256(b"passphrase").digest()
    store = LocalKeyEncryption(key)
    tenant = uuid.uuid4()
    data_key = b"d" * 32
    wrapped, kek_id = asyncio.run(store.wrap(tenant, data_key))
    assert asyncio.run(store.unwrap(tenant, wrapped, kek_id)) == data_key
