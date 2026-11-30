"""A local stand-in for the ServiceNow Table API, for the demo only.

It answers the three calls the bridge makes (find open incident, create, close) and adds one extra route,
`GET /incidents`, that lists what it received so the demo can show it. It is not a ServiceNow instance and
it keeps nothing after it stops. Never point production at it.

    python observability/tools/fake_servicenow.py --port 8099
"""

from __future__ import annotations

import argparse
import itertools
import json
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_ids = itertools.count(1)
INCIDENTS: dict[str, dict[str, Any]] = {}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: Any) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/incidents":
            self._send(200, {"incidents": list(INCIDENTS.values())})
            return
        if parsed.path == "/api/now/table/incident":
            query = urllib.parse.parse_qs(parsed.query).get("sysparm_query", [""])[0]
            correlation = query.split("^")[0].split("=", 1)[1] if "correlation_id=" in query else ""
            rows = [
                {"sys_id": sid}
                for sid, inc in INCIDENTS.items()
                if inc.get("correlation_id") == correlation and inc.get("state") != "6"
            ]
            self._send(200, {"result": rows})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/now/table/incident":
            self._send(404, {"error": "not found"})
            return
        sys_id = f"sys-{next(_ids):04d}"
        INCIDENTS[sys_id] = {**self._body(), "sys_id": sys_id, "state": "1"}
        print(f"created {sys_id}: {INCIDENTS[sys_id]['short_description']}", flush=True)  # noqa: T201
        self._send(201, {"result": {"sys_id": sys_id}})

    def do_PATCH(self) -> None:  # noqa: N802
        sys_id = self.path.rsplit("/", 1)[-1]
        if sys_id not in INCIDENTS:
            self._send(404, {"error": "no such incident"})
            return
        INCIDENTS[sys_id].update(self._body())
        print(f"updated {sys_id}: state {INCIDENTS[sys_id]['state']}", flush=True)  # noqa: T201
        self._send(200, {"result": {}})

    def log_message(self, *args: Any) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="Local ServiceNow stand-in for the demo.")
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    print(f"fake ServiceNow on 127.0.0.1:{args.port} (demo only)", flush=True)  # noqa: T201
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
