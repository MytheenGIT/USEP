"""Infisical, the secrets vault, over its REST API.

One synchronous client: startup reads settings with it before any event loop exists, and async callers run it with
``asyncio.to_thread``. Secret values are never logged and never put in an error message.

Login is Universal Auth (client id and secret, swapped for a short-lived token that is renewed before it expires), or a
static access token if one is given. The bootstrap credentials come from the environment: they are the one thing that
cannot live in the vault itself.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import MutableMapping
from urllib.parse import quote

import httpx
import structlog
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.client_base import system_trust

logger = structlog.get_logger(__name__)

# The vault may fill in only these names, so a stray secret cannot overwrite PATH, LD_PRELOAD or the like.
_ENV_PREFIXES = ("USEP_INGESTION_", "AWS_")


class VaultError(Exception):
    """The vault could not be reached, refused the login, or refused the request. Never carries a secret value."""


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INFISICAL_", extra="ignore")

    url: str = "https://app.infisical.com"
    project_id: str = ""
    environment: str = "dev"
    client_id: str = ""
    client_secret: str = ""
    token: str = ""  # a static access token, instead of a client id and secret
    settings_path: str = "/"  # folder holding the USEP_INGESTION_* settings; subfolders are read too
    console_path: str = "/console"  # folder for credentials typed into the console; must exist

    @property
    def enabled(self) -> bool:
        return bool(self.project_id and (self.token or (self.client_id and self.client_secret)))

    def problem(self) -> str | None:
        """Some vault setting is given but not enough to log in: refuse to start rather than quietly ignore the vault."""
        given = any((self.project_id, self.client_id, self.client_secret, self.token))
        if given and not self.enabled:
            return "INFISICAL_PROJECT_ID and either INFISICAL_TOKEN or INFISICAL_CLIENT_ID with INFISICAL_CLIENT_SECRET are all required"
        return None


class InfisicalClient:
    def __init__(self, settings: VaultSettings, transport: httpx.BaseTransport | None = None) -> None:
        self._s = settings
        self._http = httpx.Client(base_url=settings.url.rstrip("/"), timeout=15.0, verify=system_trust(), transport=transport)
        self._lock = threading.Lock()
        self._token = settings.token
        self._expires = float("inf") if settings.token else 0.0

    def _bearer(self, renew: bool = False) -> str:
        with self._lock:
            if self._s.token:
                return self._s.token
            if renew or time.monotonic() >= self._expires - 60:
                response = self._send("POST", "/api/v1/auth/universal-auth/login", json={"clientId": self._s.client_id, "clientSecret": self._s.client_secret})
                if response.status_code != 200:
                    raise VaultError(f"Vault login failed{_why(response)}")
                body = response.json()
                self._token = body["accessToken"]
                self._expires = time.monotonic() + int(body.get("expiresIn", 3600))
            return self._token

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise VaultError(f"Cannot reach the vault ({type(exc).__name__})") from exc

    def _call(self, method: str, path: str, *, params: dict | None = None, json: dict | None = None) -> httpx.Response:
        response = None
        for renew in (False, True):  # a 401 once means the token expired early: log in again and retry
            headers = {"Authorization": f"Bearer {self._bearer(renew)}", "Accept": "application/json"}
            response = self._send(method, path, params=params, json=json, headers=headers)
            if response.status_code != 401 or self._s.token:
                break
        return response  # type: ignore[return-value]

    def _scope(self, path: str) -> dict:
        return {"workspaceId": self._s.project_id, "environment": self._s.environment, "secretPath": path}

    def get(self, name: str, path: str) -> str | None:
        response = self._call("GET", f"/api/v3/secrets/raw/{quote(name, safe='')}", params=self._scope(path))
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise VaultError(f"Vault read of '{name}' failed{_why(response)}")
        return response.json()["secret"]["secretValue"]

    def list(self, path: str, recursive: bool = False) -> dict[str, str]:
        params = self._scope(path) | ({"recursive": "true"} if recursive else {})
        response = self._call("GET", "/api/v3/secrets/raw", params=params)
        if response.status_code != 200:
            raise VaultError(f"Vault listing of '{path}' failed{_why(response)}")
        return {item["secretKey"]: item["secretValue"] for item in response.json().get("secrets", [])}

    def put(self, name: str, path: str, value: str) -> None:
        body = self._scope(path) | {"secretValue": value, "type": "shared"}
        route = f"/api/v3/secrets/raw/{quote(name, safe='')}"
        response = self._call("PATCH", route, json=body)
        if response.status_code == 404:  # a new secret (a missing folder fails here too, and says so)
            response = self._call("POST", route, json=body)
        if response.status_code not in (200, 201):
            raise VaultError(f"Vault write of '{name}' failed{_why(response)}")


def _why(response: httpx.Response) -> str:
    """HTTP status plus the vault's own message, which names the problem (a wrong project, a missing folder, a blocked IP)."""
    try:
        message = str(response.json().get("message", ""))[:200]
    except ValueError:
        message = ""
    return f" (HTTP {response.status_code}{': ' + message if message else ''})"


def load_settings_into_environ(environ: MutableMapping[str, str] | None = None, transport: httpx.BaseTransport | None = None) -> int:
    """Fill in USEP_INGESTION_* settings from the vault. A non-empty value already in the environment wins, so a
    developer can override one locally; an empty one (a blank line in .env) does not. Returns how many were filled in;
    does nothing when the vault is not configured."""
    environ = os.environ if environ is None else environ
    vault = VaultSettings()
    if problem := vault.problem():
        raise VaultError(problem)
    if not vault.enabled:
        return 0
    secrets = InfisicalClient(vault, transport).list(vault.settings_path, recursive=True)
    filled = 0
    for name, value in secrets.items():
        if name.startswith(_ENV_PREFIXES) and not environ.get(name):
            environ[name] = value
            filled += 1
    logger.info("vault.settings_loaded", filled=filled, environment=vault.environment, path=vault.settings_path)
    return filled
