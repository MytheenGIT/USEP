"""Console sign-in accounts: one administrator and one user, both set from environment variables at start-up.

  INGESTION_ADMIN_USERNAME / INGESTION_ADMIN_PASSWORD   the administrator (required; the service will not start without them)
  INGESTION_USER_USERNAME / INGESTION_USER_PASSWORD     the user (optional; both or neither)

At every start the password from the environment is turned into a stored hash, so changing the variable and restarting
changes the password. The plain value is never stored.

The browser sends the SHA-256 hex digest of the password that was typed; the server never receives the typed password.
The stored value is a salted scrypt hash of that digest, and a login succeeds when the digest sent matches it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from uuid import UUID

from sqlalchemy import text

ACCOUNT_EMAIL_DOMAIN = "console.local"
ROLE_ADMIN = "ADMIN"  # groups.role_type in the seed
ROLE_USER = "USER"
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def account_email(username: str) -> str:
    return f"{username}@{ACCOUNT_EMAIL_DOMAIN}"


def sha256_hex(password: str) -> str:
    """The digest the browser sends. The same method is used at start-up, so the two always agree."""
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def is_sha256_hex(value: str) -> bool:
    return bool(_SHA256_HEX.match(value.lower()))


def hash_password(digest: str) -> str:
    """Salted scrypt over the SHA-256 digest of the password, as ``scrypt$<salt>$<hash>``."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(digest.encode("utf-8"), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${derived.hex()}"


def verify_password(digest: str, stored: str | None) -> bool:
    try:
        scheme, salt_hex, digest_hex = (stored or "").split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    derived = hashlib.scrypt(digest.encode("utf-8"), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(derived.hex(), digest_hex)


async def set_account(session_factory, tenant_id: UUID, username: str, role_type: str, password: str) -> None:
    """Create the account, or update its password and role, from the value in the environment."""
    async with session_factory() as session, session.begin():
        result = await session.execute(
            text(
                "INSERT INTO users (u_firstname, u_tenant_id, u_email, u_role, u_password) "
                "SELECT :first, :tenant, :email, g.id, :hash FROM groups g WHERE g.role_type = :role "
                "ON CONFLICT (u_email) DO UPDATE SET u_password = EXCLUDED.u_password, u_role = EXCLUDED.u_role"
            ),
            {
                "first": username, "tenant": tenant_id, "email": account_email(username), "role": role_type,
                "hash": hash_password(sha256_hex(password)),
            },
        )
        if result.rowcount != 1:
            raise RuntimeError(f"the role {role_type} is not in the groups table; the seed did not run")


async def set_startup_accounts(
    session_factory, tenant_id: UUID, admin_username: str, admin_password: str, user_username: str, user_password: str
) -> None:
    """Start-up step: store the admin and, when configured, the user from the environment. Refuses a half-set pair."""
    if not admin_username or not admin_password:
        raise RuntimeError("INGESTION_ADMIN_USERNAME and INGESTION_ADMIN_PASSWORD must both be set")
    if bool(user_username) != bool(user_password):
        raise RuntimeError("INGESTION_USER_USERNAME and INGESTION_USER_PASSWORD must both be set, or both left empty")
    if user_username and user_username.lower() == admin_username.lower():
        raise RuntimeError("INGESTION_USER_USERNAME must differ from INGESTION_ADMIN_USERNAME")
    await set_account(session_factory, tenant_id, admin_username, ROLE_ADMIN, admin_password)
    if user_username:
        await set_account(session_factory, tenant_id, user_username, ROLE_USER, user_password)


async def list_accounts(session_factory, tenant_id: UUID) -> list[dict]:
    """Every account of the tenant, for the Users table. Never includes a password or its hash."""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT u.u_firstname, u.u_lastname, u.u_email, g.role_type FROM users u "
                    "JOIN groups g ON g.id = u.u_role WHERE u.u_tenant_id = :tenant ORDER BY u.u_email"
                ),
                {"tenant": tenant_id},
            )
        ).all()
    return [
        {"first_name": r.u_firstname or "", "last_name": r.u_lastname, "email": r.u_email, "role": str(r.role_type).lower()}
        for r in rows
    ]


async def check_login(session_factory, tenant_id: UUID, username: str, digest: str) -> str | None:
    """The role ("admin" or "user") when the digest matches the account's stored hash, else None."""
    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT u.u_password, g.role_type FROM users u JOIN groups g ON g.id = u.u_role "
                    "WHERE u.u_email = :email AND u.u_tenant_id = :tenant"
                ),
                {"email": account_email(username), "tenant": tenant_id},
            )
        ).first()
    if row is None or not verify_password(digest.lower(), row.u_password):
        return None
    return str(row.role_type).lower()
