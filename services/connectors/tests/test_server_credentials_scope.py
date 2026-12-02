from config import JiraSettings, Settings
from console_api.validation import SPECS, parse_connector


def _public(host: str):
    async def resolve(_: str) -> list[str]:
        return ["93.184.216.34"]

    return resolve


def _settings() -> Settings:
    return Settings(jira=JiraSettings(enabled=True, base_url="https://own.atlassian.net", email="svc@own.test", api_token="SERVER-TOKEN"))


async def test_server_credentials_are_refused_for_a_typed_address_that_is_not_the_servers() -> None:
    errors: dict[str, str] = {}
    await parse_connector(SPECS["jira"], {"use_server_credentials": True, "base_url": "https://attacker.example.com", "project_keys": ["PAY"]},
                          _settings(), errors, resolver=_public("attacker.example.com"))
    assert "jira.base_url" in errors and "server's own address" in errors["jira.base_url"]


async def test_server_credentials_are_used_for_the_servers_own_address() -> None:
    errors: dict[str, str] = {}
    parsed = await parse_connector(SPECS["jira"], {"use_server_credentials": True, "base_url": "https://own.atlassian.net/browse/PAY", "project_keys": ["PAY"]},
                                   _settings(), errors, resolver=_public("own.atlassian.net"))
    assert errors == {} and parsed.summary.credentials == "server"  # resolved from the server at run time, never stored
