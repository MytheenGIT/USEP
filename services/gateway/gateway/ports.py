"""What the gateway needs for login. The user table and its implementation belong to the storage owner."""

from __future__ import annotations

from typing import Protocol


class UserStore(Protocol):
    def user_by_username(self, username: str) -> tuple[str, str, str, list[str]] | None:
        """(tenant_id, user_id, argon2 password hash, principals), or None. The only lookup before the tenant is known."""
        ...

    def close(self) -> None: ...
