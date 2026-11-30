from __future__ import annotations

import json

import httpx
import pytest

from common.infisical import InfisicalClient, VaultError, VaultSettings, load_settings_into_environ
from console_api.errors import ConsoleError
from console_api.secrets_store import Credentials, VaultSecretStore

FOLDER = "/console"


class FakeInfisical:
    """Just enough of Infisical's API: Universal Auth login, and raw secrets keyed by (path, name)."""

    def __init__(self, folders: tuple[str, ...] = ("/", FOLDER)) -> None:
        self.secrets: dict[tuple[str, str], str] = {}
        self.folders = folders
        self.logins = 0
        self.calls: list[tuple[str, str]] = []
        self.expire_next_token = False
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/api/v1/auth/universal-auth/login":
            body = json.loads(request.content)
            if body["clientSecret"] != "good-secret":
                return httpx.Response(401, json={"message": "Invalid credentials"})
            self.logins += 1
            return httpx.Response(200, json={"accessToken": f"token-{self.logins}", "expiresIn": 3600})
        if request.headers["Authorization"] != f"Bearer token-{self.logins}":
            return httpx.Response(401, json={"message": "expired"})
        if self.expire_next_token:
            self.expire_next_token = False
            self.logins += 1  # the vault now only honours a newer token
            return httpx.Response(401, json={"message": "expired"})
        params = dict(request.url.params)
        body = json.loads(request.content) if request.content else {}
        secret_path = params.get("secretPath") or body.get("secretPath")
        if secret_path not in self.folders:
            return httpx.Response(404, json={"message": "Folder not found"})
        if path == "/api/v3/secrets/raw":
            return httpx.Response(200, json={"secrets": [{"secretKey": n, "secretValue": v} for (p, n), v in self.secrets.items()]})
        name = path.rsplit("/", 1)[1]
        key = (secret_path, name)
        if request.method == "GET":
            if key not in self.secrets:
                return httpx.Response(404, json={"message": "Secret not found"})
            return httpx.Response(200, json={"secret": {"secretKey": name, "secretValue": self.secrets[key]}})
        if request.method == "PATCH":
            if key not in self.secrets:
                return httpx.Response(404, json={"message": "Secret not found"})
        self.secrets[key] = body["secretValue"]
        return httpx.Response(200, json={"secret": {}})


def _vault(fake: FakeInfisical, **overrides) -> tuple[InfisicalClient, VaultSettings]:
    settings = VaultSettings(project_id="proj", client_id="id", client_secret="good-secret", **overrides)
    return InfisicalClient(settings, transport=httpx.MockTransport(fake)), settings


def test_reads_a_secret_and_logs_in_only_once() -> None:
    fake = FakeInfisical()
    fake.secrets[("/", "A")] = "1"
    client, _ = _vault(fake)

    assert client.get("A", "/") == "1"
    assert client.get("A", "/") == "1"
    assert fake.logins == 1


def test_a_missing_secret_is_none_not_an_error() -> None:
    client, _ = _vault(FakeInfisical())
    assert client.get("NOPE", "/") is None


def test_an_expired_token_is_renewed_once_and_the_call_retried() -> None:
    fake = FakeInfisical()
    fake.secrets[("/", "A")] = "1"
    client, _ = _vault(fake)
    client.get("A", "/")
    fake.expire_next_token = True

    assert client.get("A", "/") == "1"
    assert fake.logins == 3  # the first login, the vault's own bump, and the renewal


def test_a_rejected_login_says_why_without_a_secret() -> None:
    settings = VaultSettings(project_id="proj", client_id="id", client_secret="wrong")
    client = InfisicalClient(settings, transport=httpx.MockTransport(FakeInfisical()))
    with pytest.raises(VaultError, match="login failed.*401.*Invalid credentials") as raised:
        client.get("A", "/")
    assert "wrong" not in str(raised.value)


def test_put_creates_then_updates() -> None:
    fake = FakeInfisical()
    client, _ = _vault(fake)

    client.put("K", FOLDER, "v1")
    client.put("K", FOLDER, "v2")

    assert fake.secrets[(FOLDER, "K")] == "v2"
    assert [m for m, p in fake.calls if p.endswith("/K")] == ["PATCH", "POST", "PATCH"]


def test_put_into_a_missing_folder_fails_with_the_vaults_reason() -> None:
    client, _ = _vault(FakeInfisical(folders=("/",)))
    with pytest.raises(VaultError, match="Folder not found"):
        client.put("K", FOLDER, "v")


def test_an_unreachable_vault_is_a_vault_error() -> None:
    fake = FakeInfisical()
    fake.down = True
    client, _ = _vault(fake)
    with pytest.raises(VaultError, match="Cannot reach the vault"):
        client.get("A", "/")


def test_vault_values_fill_in_settings_but_the_environment_wins_and_only_known_names_are_taken(monkeypatch) -> None:
    fake = FakeInfisical()
    fake.secrets |= {
        ("/", "USEP_INGESTION_JIRA_API_TOKEN"): "from-vault",
        ("/", "USEP_INGESTION_JIRA_EMAIL"): "vault@example.test",
        ("/", "PATH"): "/evil",
        ("/", "LD_PRELOAD"): "/evil.so",
    }
    for name, value in {"INFISICAL_PROJECT_ID": "proj", "INFISICAL_CLIENT_ID": "id", "INFISICAL_CLIENT_SECRET": "good-secret"}.items():
        monkeypatch.setenv(name, value)
    environ = {"USEP_INGESTION_JIRA_EMAIL": "local@example.test"}

    filled = load_settings_into_environ(environ, transport=httpx.MockTransport(fake))

    assert filled == 1
    assert environ == {"USEP_INGESTION_JIRA_EMAIL": "local@example.test", "USEP_INGESTION_JIRA_API_TOKEN": "from-vault"}


def test_a_blank_line_in_env_does_not_block_the_vault_value(monkeypatch) -> None:
    fake = FakeInfisical()
    fake.secrets |= {("/", "USEP_INGESTION_JIRA_API_TOKEN"): "from-vault"}
    for name, value in {"INFISICAL_PROJECT_ID": "proj", "INFISICAL_CLIENT_ID": "id", "INFISICAL_CLIENT_SECRET": "good-secret"}.items():
        monkeypatch.setenv(name, value)
    environ = {"USEP_INGESTION_JIRA_API_TOKEN": ""}

    assert load_settings_into_environ(environ, transport=httpx.MockTransport(fake)) == 1
    assert environ["USEP_INGESTION_JIRA_API_TOKEN"] == "from-vault"


def test_nothing_is_called_when_the_vault_is_not_configured(monkeypatch) -> None:
    for name in ("INFISICAL_PROJECT_ID", "INFISICAL_CLIENT_ID", "INFISICAL_CLIENT_SECRET", "INFISICAL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    fake = FakeInfisical()

    assert load_settings_into_environ({}, transport=httpx.MockTransport(fake)) == 0
    assert fake.calls == []


def test_a_half_configured_vault_refuses_to_start(monkeypatch) -> None:
    for name in ("INFISICAL_CLIENT_ID", "INFISICAL_CLIENT_SECRET", "INFISICAL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INFISICAL_PROJECT_ID", "proj")
    with pytest.raises(VaultError, match="all required"):
        load_settings_into_environ({})


async def test_console_credentials_round_trip_through_the_vault() -> None:
    fake = FakeInfisical()
    client, _ = _vault(fake)
    store = VaultSecretStore(client, FOLDER)
    creds = Credentials(email="dev@example.test", secret="tok-123", ssh_key="")

    await store.put("0190-abc", "jira", creds)
    await store.release("0190-abc")  # a run finishing must not delete them

    assert await store.get("0190-abc", "jira") == creds
    assert await store.get("0190-abc", "github") is None
    assert list(fake.secrets) == [(FOLDER, "CFG_0190_ABC_JIRA")]


async def test_a_malformed_stored_secret_is_treated_as_not_available() -> None:
    fake = FakeInfisical()
    client, _ = _vault(fake)
    store = VaultSecretStore(client, FOLDER)
    fake.secrets[(FOLDER, "CFG_0190_ABC_JIRA")] = "not json"  # a hand-edited or corrupted value

    assert await store.get("0190-abc", "jira") is None  # same as "never saved": resubmit fixes it


async def test_a_vault_failure_surfaces_as_a_clean_503_that_leaks_nothing() -> None:
    fake = FakeInfisical()
    fake.down = True
    store = VaultSecretStore(_vault(fake)[0], FOLDER)

    with pytest.raises(ConsoleError) as raised:
        await store.put("c1", "jira", Credentials(secret="tok-123"))

    assert raised.value.status == 503 and raised.value.code == "vault_unavailable"
    assert "tok-123" not in raised.value.message
