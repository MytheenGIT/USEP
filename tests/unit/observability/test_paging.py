from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from usep.observability.paging import (
    PagingError,
    ServiceNowClient,
    ServiceNowConfig,
    build_incident,
    handle_payload,
    load_bridge_token,
    make_handler,
    token_matches,
)

PASSWORD = "bridge-test-password"  # SYNTHETIC, never a real credential
TOKEN = "t" * 40  # SYNTHETIC bridge token


class FakeServiceNow:
    """Stands in for the ServiceNow Table API. `open_ids` maps correlation id to sys_id."""

    def __init__(self, *, fail: bool = False) -> None:
        self.open_ids: dict[str, str] = {}
        self.created: list[dict[str, Any]] = []
        self.resolved: list[tuple[str, dict[str, Any]]] = []
        self.auth_seen: list[str] = []
        self.fail = fail
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _check(self) -> bool:
                owner.auth_seen.append(self.headers.get("Authorization", ""))
                if owner.fail:
                    self._send(500, {"error": "down"})
                    return False
                return True

            def do_GET(self) -> None:  # noqa: N802
                if not self._check():
                    return
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)["sysparm_query"][0]
                correlation = query.split("^")[0].split("=", 1)[1]
                sys_id = owner.open_ids.get(correlation)
                self._send(200, {"result": [{"sys_id": sys_id}] if sys_id else []})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check():
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.created.append(body)
                self._send(201, {"result": {"sys_id": f"sys-{len(owner.created)}"}})

            def do_PATCH(self) -> None:  # noqa: N802
                if not self._check():
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.resolved.append((self.path.rsplit("/", 1)[1], body))
                self._send(200, {"result": {}})

            def log_message(self, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()


@pytest.fixture
def now() -> FakeServiceNow:
    fake = FakeServiceNow()
    yield fake
    fake.stop()


@pytest.fixture
def config(now: FakeServiceNow) -> ServiceNowConfig:
    return ServiceNowConfig(now.url, "svc-usep", PASSWORD, "Platform on-call")


def _alert(status: str = "firing", severity: str = "sev1", fingerprint: str = "fp-1") -> dict[str, Any]:
    return {
        "status": status,
        "fingerprint": fingerprint,
        "labels": {"alertname": "ContextApiAvailabilityFastBurn", "severity": severity, "tenant": "t1"},
        "annotations": {
            "summary": "Context API burning error budget 14.4x",
            "runbook_url": "runbooks/observability.md#context-api-availability-fast-burn",
        },
    }


def test_a_firing_alert_opens_one_incident_with_urgency_from_severity(now, config) -> None:
    client = ServiceNowClient(config)

    actions = handle_payload({"alerts": [_alert()]}, client, config)

    assert actions == ["created"]
    (incident,) = now.created
    assert incident["urgency"] == "1"
    assert incident["correlation_id"] == "fp-1"
    assert incident["assignment_group"] == "Platform on-call"
    assert "runbooks/observability.md" in incident["description"]


def test_a_repeated_firing_alert_does_not_open_a_second_incident(now, config) -> None:
    now.open_ids["fp-1"] = "sys-existing"

    assert handle_payload({"alerts": [_alert()]}, ServiceNowClient(config), config) == ["exists"]
    assert now.created == []


def test_a_resolved_alert_closes_its_open_incident(now, config) -> None:
    now.open_ids["fp-1"] = "sys-existing"

    assert handle_payload({"alerts": [_alert(status="resolved")]}, ServiceNowClient(config), config) == [
        "resolved"
    ]
    (sys_id, body) = now.resolved[0]
    assert sys_id == "sys-existing" and body["state"] == "6"


def test_a_resolved_alert_with_no_incident_is_skipped(now, config) -> None:
    assert handle_payload({"alerts": [_alert(status="resolved")]}, ServiceNowClient(config), config) == [
        "skipped"
    ]


def test_severity_maps_to_urgency() -> None:
    config = ServiceNowConfig("https://x.example", "u", "p")
    assert build_incident(_alert(severity="sev2"), config)["urgency"] == "2"
    assert build_incident(_alert(severity="sev4"), config)["urgency"] == "3"


def test_a_servicenow_failure_is_a_paging_error_without_the_password(config) -> None:
    fake = FakeServiceNow(fail=True)
    try:
        bad = ServiceNowConfig(fake.url, config.user, PASSWORD)
        with pytest.raises(PagingError) as info:
            handle_payload({"alerts": [_alert()]}, ServiceNowClient(bad), bad)
    finally:
        fake.stop()
    assert PASSWORD not in str(info.value)


def test_plain_http_needs_the_demo_flag_and_a_local_host() -> None:
    env = {"SERVICENOW_USER": "u", "SERVICENOW_PASSWORD": "p"}
    local = "http://host.docker.internal:8099"
    with pytest.raises(PagingError, match="must use https"):
        ServiceNowConfig.from_environ({**env, "SERVICENOW_INSTANCE_URL": local})
    assert ServiceNowConfig.from_environ(
        {**env, "SERVICENOW_INSTANCE_URL": local, "BRIDGE_ALLOW_PLAIN_HTTP": "1"}
    )
    with pytest.raises(PagingError, match="must use https"):
        ServiceNowConfig.from_environ(
            {
                **env,
                "SERVICENOW_INSTANCE_URL": "http://servicenow.example.com",
                "BRIDGE_ALLOW_PLAIN_HTTP": "1",
            }
        )


def test_the_password_never_appears_in_the_config_repr() -> None:
    config = ServiceNowConfig("https://x.example", "u", PASSWORD)
    assert PASSWORD not in repr(config)


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_a_redirect_is_not_followed_so_credentials_stay_put() -> None:
    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", "http://elsewhere.example/steal")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            return

    server = _serve(Redirect)
    try:
        bad = ServiceNowConfig(f"http://127.0.0.1:{server.server_address[1]}", "u", PASSWORD)
        with pytest.raises(PagingError, match="HTTP 302"):
            ServiceNowClient(bad).open_incident_for("fp-x")
    finally:
        server.shutdown()


def test_an_authorisation_failure_reports_its_status_code() -> None:
    class Denied(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            return

    server = _serve(Denied)
    try:
        bad = ServiceNowConfig(f"http://127.0.0.1:{server.server_address[1]}", "u", PASSWORD)
        with pytest.raises(PagingError, match="HTTP 401"):
            ServiceNowClient(bad).open_incident_for("fp-x")
    finally:
        server.shutdown()


def test_the_configuration_names_a_missing_variable_and_needs_https() -> None:
    with pytest.raises(PagingError, match="SERVICENOW_USER is not set"):
        ServiceNowConfig.from_environ({"SERVICENOW_INSTANCE_URL": "https://x", "SERVICENOW_PASSWORD": "p"})
    with pytest.raises(PagingError, match="must use https"):
        ServiceNowConfig.from_environ(
            {
                "SERVICENOW_INSTANCE_URL": "http://example.com",
                "SERVICENOW_USER": "u",
                "SERVICENOW_PASSWORD": "p",
            }
        )


def test_the_http_bridge_accepts_a_webhook_and_answers_with_actions(now, config) -> None:
    bridge = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(config, ServiceNowClient(config), TOKEN))
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    try:
        body = json.dumps({"alerts": [_alert(fingerprint="fp-http")]}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{bridge.server_address[1]}/page",
            data=body,
            method="POST",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            answer = json.loads(response.read())
    finally:
        bridge.shutdown()
    assert answer == {"actions": ["created"]}
    assert now.auth_seen and now.auth_seen[0].startswith("Basic ")


def _post(port: int, token: str | None) -> int:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps({"alerts": [_alert(fingerprint="fp-auth")]}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/page", data=body, method="POST", headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return exc.code


@pytest.mark.parametrize("token", [None, "wrong-" + "w" * 40])
def test_the_bridge_refuses_requests_without_the_shared_token(now, config, token) -> None:
    bridge = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(config, ServiceNowClient(config), TOKEN))
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    try:
        assert _post(bridge.server_address[1], token) == 401
    finally:
        bridge.shutdown()
    assert now.created == []  # nothing reached ServiceNow


def test_a_token_is_loaded_from_a_file_or_refused_when_short(tmp_path) -> None:
    token_file = tmp_path / "bridge_token"
    token_file.write_text(TOKEN + "\n")
    assert load_bridge_token({"BRIDGE_TOKEN_FILE": str(token_file)}) == TOKEN
    with pytest.raises(PagingError, match="at least 32"):
        load_bridge_token({"BRIDGE_TOKEN": "short"})
    with pytest.raises(PagingError, match="at least 32"):
        load_bridge_token({})


def test_the_token_comparison_needs_the_bearer_scheme() -> None:
    assert token_matches(f"Bearer {TOKEN}", TOKEN)
    assert not token_matches(TOKEN, TOKEN)
    assert not token_matches(None, TOKEN)
