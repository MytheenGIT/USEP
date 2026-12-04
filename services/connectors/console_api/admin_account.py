"""The console's admin password, kept in the users table as a salted scrypt hash.

The seed SQL (db/seed_usep_defaults.sql) creates the admin row. On every start the app sets that row's password from
INGESTION_ADMIN_PASSWORD, so the plain value is never stored. A login succeeds only when the username is the configured
admin and the password matches the stored hash.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from uuid import UUID

from sqlalchemy import text

ADMIN_EMAIL_DOMAIN = "console.local"
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def admin_email(username: str) -> str:
    return f"{username}@{ADMIN_EMAIL_DOMAIN}"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        scheme, salt_hex, digest_hex = (stored or "").split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), digest_hex)


async def set_admin_password(session_factory, tenant_id: UUID, username: str, password: str) -> None:
    """Start-up step: store the hash of INGESTION_ADMIN_PASSWORD on the admin row. Refuses to start without one."""
    if not username or not password:
        raise RuntimeError("INGESTION_ADMIN_USERNAME and INGESTION_ADMIN_PASSWORD must both be set")
    async with session_factory() as session, session.begin():
        result = await session.execute(
            text("UPDATE users SET u_password = :hash WHERE u_email = :email AND u_tenant_id = :tenant"),
            {"hash": hash_password(password), "email": admin_email(username), "tenant": tenant_id},
        )
        if result.rowcount != 1:
            raise RuntimeError(f"the admin user {admin_email(username)} is not in the users table; the seed did not run")


async def check_admin_login(session_factory, tenant_id: UUID, username: str, password: str) -> bool:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT u_password FROM users WHERE u_email = :email AND u_tenant_id = :tenant"),
                {"email": admin_email(username), "tenant": tenant_id},
            )
        ).first()
    return row is not None and verify_password(password, row.u_password)
