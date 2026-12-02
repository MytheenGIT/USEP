"""Alertmanager to ServiceNow: one incident per alert, closed when the alert resolves (OBS 9.3, OI-93).

ServiceNow is already in USEP's scope as a source (HLD 3, Roadmap), so incidents go to the same instance.
The bridge runs as a small HTTP service. Alertmanager's routes decide which alerts go to `/page` (sev1, and
sev2 in business hours) and which go to `/ticket` (every alert). The bridge creates the incident the same way
for both routes; urgency comes from the severity label.

Idempotent: the alert fingerprint is stored as `correlation_id`. A repeated firing finds the open incident
and does nothing. A resolved alert closes it. A ServiceNow error returns HTTP 502, so Alertmanager retries.

Configuration (environment only; credentials are never written to a file):
    SERVICENOW_INSTANCE_URL   e.g. https://<instance>.service-now.com
    SERVICENOW_USER           service account name
    SERVICENOW_PASSWORD       service account password (a secret; load it from the secret store)
    SERVICENOW_ASSIGNMENT_GROUP  optional group name (sys_id or name)
    BRIDGE_PORT               default 8088
    BRIDGE_ALLOW_PLAIN_HTTP   set to 1 for the local demo only; plain HTTP is otherwise refused
    BRIDGE_TOKEN_FILE         file holding the shared bearer token Alertmanager sends (at least 32 characters)
    BRIDGE_TOKEN              the same token, from the environment, if no file is used

Every request must carry `Authorization: Bearer <token>`. Without a valid token the bridge answers 401, so
a workload that can reach the port cannot open or close incidents. The bridge will not start without a token.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SEVERITY_URGENCY: Mapping[str, str] = {"sev1": "1", "sev2": "2", "sev3": "3", "sev4": "3"}
RESOLVED_STATE = "6"  # ServiceNow incident state: Resolved
TABLE = "incident"
DEFAULT_PORT = 8088
MAX_BODY_BYTES = 1024 * 1024  # an Alertmanager webhook is a few KB; 1 MiB is generous


class PagingError(Exception):
    """ServiceNow refused or could not be reached. The message holds no credential."""


@dataclass(frozen=True, slots=True)
class ServiceNowConfig:
    instance_url: str
    user: str
    password: str = field(repr=False)  # never shown by repr(), so a debug print cannot leak it
    assignment_group: str | None = None

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> ServiceNowConfig:
        """Read the configuration. Names the missing variable, never a value."""
        for name in ("SERVICENOW_INSTANCE_URL", "SERVICENOW_USER", "SERVICENOW_PASSWORD"):
            if not environ.get(name):
                raise PagingError(f"{name} is not set")
        url = environ["SERVICENOW_INSTANCE_URL"].rstrip("/")
        allow_plain = environ.get("BRIDGE_ALLOW_PLAIN_HTTP") == "1"
        if not _secure_enough(url, allow_plain_http=allow_plain):
            raise PagingError(
                "SERVICENOW_INSTANCE_URL must use https (plain HTTP needs BRIDGE_ALLOW_PLAIN_HTTP=1)"
            )
        return cls(
            url,
            environ["SERVICENOW_USER"],
            environ["SERVICENOW_PASSWORD"],
            environ.get("SERVICENOW_ASSIGNMENT_GROUP"),
        )


MIN_TOKEN_CHARS = 32


def load_bridge_token(environ: Mapping[str, str]) -> str:
    """The shared bearer token, from a file (preferred) or the environment. Refuses a missing or short token."""
    path = environ.get("BRIDGE_TOKEN_FILE")
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                token = handle.read().strip()
        except OSError as exc:
            raise PagingError(f"BRIDGE_TOKEN_FILE cannot be read: {type(exc).__name__}") from exc
    else:
        token = environ.get("BRIDGE_TOKEN", "").strip()
    if len(token) < MIN_TOKEN_CHARS:
        raise PagingError(
            f"the bridge token must be at least {MIN_TOKEN_CHARS} characters (BRIDGE_TOKEN_FILE or BRIDGE_TOKEN)"
        )
    return token


def token_matches(presented: str | None, expected: str) -> bool:
    """Constant-time comparison, so the response time does not reveal how much of the token matched."""
    if not presented or not presented.startswith("Bearer "):
        return False
    return hmac.compare_digest(presented[len("Bearer ") :].encode(), expected.encode())


LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "host.docker.internal", "host.rancher-desktop.internal"})


def _secure_enough(url: str, *, allow_plain_http: bool) -> bool:
    """HTTPS for every instance. Plain HTTP only when explicitly allowed, and only to a local development host."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or (
        allow_plain_http and parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
    )


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect could send the credentials to another host. Report it instead of following it."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_OPENER = urllib.request.build_opener(_RefuseRedirects)


def build_incident(alert: Mapping[str, Any], config: ServiceNowConfig) -> dict[str, str]:
    """The incident fields for one firing alert."""
    labels = alert.get("labels", {})
    annotations = alert.get("annotations", {})
    severity = labels.get("severity", "sev3")
    summary = annotations.get("summary", "")
    fields = {
        "short_description": f"[{severity}] {labels.get('alertname', 'alert')}: {summary}"[:160],
        "description": "\n".join(
            [
                f"Alert: {labels.get('alertname', '')}",
                f"Severity: {severity}",
                f"Summary: {summary}",
                f"Runbook: {annotations.get('runbook_url', 'none')}",
                f"Tenant: {labels.get('tenant', 'unknown')}",
            ]
        ),
        "urgency": SEVERITY_URGENCY.get(severity, "3"),
        "impact": SEVERITY_URGENCY.get(severity, "3"),
        "correlation_id": str(alert.get("fingerprint", "")),
        "category": "software",
    }
    if config.assignment_group:
        fields["assignment_group"] = config.assignment_group
    return fields


class ServiceNowClient:
    """Minimal Table API client: find open incidents, create one, close one."""

    def __init__(self, config: ServiceNowConfig, *, timeout: float = 10.0) -> None:
        self._config = config
        self._timeout = timeout

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"{self._config.instance_url}{path}", data=data, method=method)
        token = base64.b64encode(f"{self._config.user}:{self._config.password}".encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with _OPENER.open(request, timeout=self._timeout) as response:  # noqa: S310 - configured instance
                parsed: dict[str, Any] = json.loads(response.read() or b"{}")
                return parsed
        except urllib.error.HTTPError as exc:
            # The status code tells a credential problem (401, 403) from an outage. The body is not shown.
            raise PagingError(f"ServiceNow answered HTTP {exc.code}") from exc
        except OSError as exc:
            raise PagingError(f"ServiceNow request failed: {type(exc).__name__}") from exc
        except ValueError as exc:
            raise PagingError("ServiceNow answer was not JSON") from exc

    def open_incident_for(self, correlation_id: str) -> str | None:
        """The sys_id of an open incident with this correlation id, or None."""
        query = urllib.parse.quote(f"correlation_id={correlation_id}^active=true")
        result = self._request("GET", f"/api/now/table/{TABLE}?sysparm_query={query}&sysparm_fields=sys_id")
        rows = result.get("result", [])
        return rows[0]["sys_id"] if rows else None

    def create(self, fields: Mapping[str, str]) -> str:
        result = self._request("POST", f"/api/now/table/{TABLE}", dict(fields))
        try:
            return str(result["result"]["sys_id"])
        except (KeyError, TypeError) as exc:
            raise PagingError("ServiceNow created no incident id") from exc

    def resolve(self, sys_id: str, note: str) -> None:
        self._request(
            "PATCH",
            f"/api/now/table/{TABLE}/{sys_id}",
            {"state": RESOLVED_STATE, "close_notes": note, "close_code": "Resolved by alert"},
        )


_LOCK = threading.Lock()  # find-then-create must not interleave between two webhooks for one alert


def handle_payload(
    payload: Mapping[str, Any], client: ServiceNowClient, config: ServiceNowConfig
) -> list[str]:
    """Process one webhook under a lock. Limit: one bridge process; several replicas need a shared store."""
    with _LOCK:
        return _handle_payload(payload, client, config)


def _handle_payload(
    payload: Mapping[str, Any], client: ServiceNowClient, config: ServiceNowConfig
) -> list[str]:
    """Process one Alertmanager webhook. Returns one action per alert (created, exists, resolved, skipped)."""
    actions: list[str] = []
    for alert in payload.get("alerts", []):
        fingerprint = alert.get("fingerprint", "")
        if not _valid_fingerprint(fingerprint):
            actions.append("refused")  # never queried: a bad value must not reach the ServiceNow query
            continue
        if not fingerprint:
            actions.append("skipped")
            continue
        open_id = client.open_incident_for(fingerprint)
        if alert.get("status") == "resolved":
            if open_id:
                client.resolve(open_id, "Alert resolved in Prometheus")
                actions.append("resolved")
            else:
                actions.append("skipped")
        elif open_id:
            actions.append("exists")
        else:
            client.create(build_incident(alert, config))
            actions.append("created")
    return actions


_FINGERPRINT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # no ServiceNow query operators (^, =) or spaces


def _is_alertmanager_payload(payload: object) -> bool:
    """An object whose `alerts` is a list of objects, as Alertmanager sends. Each fingerprint is checked alert by
    alert in `_handle_payload`, so one bad alert does not drop the others."""
    if not isinstance(payload, dict):
        return False
    alerts = payload.get("alerts", [])
    return isinstance(alerts, list) and all(isinstance(alert, dict) for alert in alerts)


def _valid_fingerprint(fingerprint: object) -> bool:
    """An absent (read as "") or empty fingerprint is skipped later. Any other value must be a plain token,
    so a null, 0 or [] is refused here rather than turned into the string "None" or "0" later."""
    return fingerprint == "" or (
        isinstance(fingerprint, str) and _FINGERPRINT.fullmatch(fingerprint) is not None
    )


def make_handler(
    config: ServiceNowConfig, client: ServiceNowClient, token: str
) -> type[BaseHTTPRequestHandler]:
    """The HTTP handler. `/page` and `/ticket` take the same payload; Alertmanager's routes decide which is used."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a client that promises a body and stops sending must not hold a thread forever

        def do_POST(self) -> None:  # noqa: N802 - the stdlib's name
            if not token_matches(self.headers.get("Authorization"), token):
                self._reply(401, {"error": "missing or invalid bearer token"})
                return
            if self.path not in ("/page", "/ticket"):
                self._reply(404, {"error": "unknown route"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._reply(400, {"error": "Content-Length is not a number"})
                return
            if length < 0:
                self._reply(400, {"error": "Content-Length is not valid"})
                return
            if length > MAX_BODY_BYTES:
                self._reply(413, {"error": "request body is too large"})
                return
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._reply(400, {"error": "payload is not JSON"})
                return
            if not _is_alertmanager_payload(payload):
                self._reply(400, {"error": "payload is not an Alertmanager webhook"})
                return
            try:
                actions = handle_payload(payload, client, config)
            except PagingError as exc:
                self._reply(502, {"error": str(exc)})  # Alertmanager retries on 5xx
                return
            self._reply(200, {"actions": actions})

        def _reply(self, status: int, body: Mapping[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            return  # the bridge logs its own outcomes; request lines would repeat the payload path

    return Handler


def serve(environ: Mapping[str, str] | None = None) -> None:
    """Run the bridge until stopped."""
    env = os.environ if environ is None else environ
    config = ServiceNowConfig.from_environ(env)
    token = load_bridge_token(env)
    server = ThreadingHTTPServer(
        ("0.0.0.0", int(env.get("BRIDGE_PORT", DEFAULT_PORT))),  # noqa: S104 - in a pod; the NetworkPolicy limits callers
        make_handler(config, ServiceNowClient(config), token),
    )
    server.serve_forever()


if __name__ == "__main__":
    serve()
