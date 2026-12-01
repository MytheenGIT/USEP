"""Credentials typed into the console.

By default they are held in memory only: never written to disk, logged or returned. They live from submit until the
configuration finishes processing, then are dropped. A restart loses them.

When the vault (Infisical) is configured they are kept there instead, one secret per configuration and source, so a
restart does not lose them and a re-read of the configuration can use them again.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

import structlog

from common.infisical import InfisicalClient, VaultError
from console_api.errors import ConsoleError

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Credentials:
    email: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)  # token, or the password for ServiceNow
    ssh_key: str = field(default="", repr=False)  # a private SSH key, for GitHub and GitLab when no token is given


class SecretStore:
    persistent = False  # dropped after a run, so a scheduled read cannot use what was typed

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Credentials]] = {}

    async def put(self, config_id: str, source: str, creds: Credentials) -> None:
        self._items.setdefault(config_id, {})[source] = creds

    async def get(self, config_id: str, source: str) -> Credentials | None:
        return self._items.get(config_id, {}).get(source)

    async def release(self, config_id: str) -> None:
        """The run is finished with them: in memory they are dropped."""
        self._items.pop(config_id, None)


class VaultSecretStore:
    persistent = True  # kept, so a scheduled read can use what was typed

    def __init__(self, client: InfisicalClient, path: str) -> None:
        self._client = client
        self._path = path

    @staticmethod
    def _name(config_id: str, source: str) -> str:
        return f"CFG_{config_id.replace('-', '_')}_{source}".upper()

    async def _call(self, fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except VaultError as exc:
            logger.error("vault.secret_store_failed", error=str(exc))
            raise ConsoleError(503, "vault_unavailable", "The secrets vault is not available. Nothing was saved.") from exc

    async def put(self, config_id: str, source: str, creds: Credentials) -> None:
        value = json.dumps({"email": creds.email, "secret": creds.secret, "ssh_key": creds.ssh_key})
        await self._call(self._client.put, self._name(config_id, source), self._path, value)

    async def get(self, config_id: str, source: str) -> Credentials | None:
        raw = await self._call(self._client.get, self._name(config_id, source), self._path)
        if raw is None:
            return None
        try:
            return Credentials(**json.loads(raw))
        except (json.JSONDecodeError, TypeError) as exc:
            # Treated the same as "never saved": the admin sees the existing "submit again" message,
            # which is also the fix for a hand-edited or corrupted value. Never logs the raw value.
            logger.error("vault.secret_malformed", name=self._name(config_id, source), error=str(exc))
            return None

    async def release(self, config_id: str) -> None:
        """The vault keeps them: a re-read of the configuration, or a scheduled one, needs them again."""
