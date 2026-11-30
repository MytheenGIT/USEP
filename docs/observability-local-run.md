# Run the observability stack locally (Rancher Desktop)

Everything runs on your Mac: the PoC stack in containers, the audit jobs on the local Kubernetes cluster, and
the ServiceNow stand-in as a host process. Nothing leaves the machine.

## 0. Rancher Desktop settings (once)

- **Container engine:** `dockerd (moby)`. The cluster then uses the same image store as `docker`, so an image
  you build is visible to Kubernetes without pushing it. (Check: `kubectl get nodes -o wide` shows a
  `docker://` runtime.)
- **Kubernetes:** enabled. The context should be `rancher-desktop` (`kubectl config current-context`).
- **Resources:** 6 GB memory and 4 CPUs are enough for the stack.

## 1. Prerequisites

```bash
cd /Users/304497/Documents/KF/USEP
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev,postgres]"
```

If the company network inspects TLS (Zscaler here), create the CA bundle the image uses. Without this step the
image build fails with a certificate error:

```bash
mkdir -p platform-iac/images/observability/certs
cp "$(.venv/bin/python -c 'import certifi;print(certifi.where())')" platform-iac/images/observability/certs/ca-bundle.pem
```

Then add your company's root certificate to that file. The folder is git-ignored. Without a proxy the copy above
is enough.

## 2. Secrets (never committed)

```bash
mkdir -p platform-iac/profiles/poc/secrets
printf '%s' 'choose-a-local-password' > platform-iac/profiles/poc/secrets/grafana_admin_password
cp platform-iac/profiles/poc/servicenow.env.example platform-iac/profiles/poc/secrets/servicenow.env
(umask 077; openssl rand -hex 32 > platform-iac/profiles/poc/secrets/bridge_token)
```

Edit `platform-iac/profiles/poc/secrets/servicenow.env`:

| Variable | Demo value | Real value |
|---|---|---|
| `SERVICENOW_INSTANCE_URL` | `http://host.docker.internal:8099` | `https://<instance>.service-now.com` |
| `SERVICENOW_USER` | `demo-user` | the service account |
| `SERVICENOW_PASSWORD` | `demo-only-not-real` | from the secret store |
| `SERVICENOW_ASSIGNMENT_GROUP` | `Platform on-call` | the group name in ServiceNow |
| `BRIDGE_ALLOW_PLAIN_HTTP` | `1` | leave unset (plain HTTP is refused) |

`secrets/bridge_token` is the shared token. Alertmanager sends it, and the bridge refuses any request without it (401). It is created in the step above and is never committed.

## 3. Build the image and start the stack

```bash
# Behind the corporate proxy, pass the CA bundle as a build secret (it is not stored in the image):
docker build --secret id=ca_bundle,src=platform-iac/images/observability/certs/ca-bundle.pem \
  -f platform-iac/images/observability/Dockerfile -t usep-observability:0.1.0 .
# Without a proxy, omit the --secret option.
docker compose -f platform-iac/profiles/poc/docker-compose.yml up -d --build
docker compose -f platform-iac/profiles/poc/docker-compose.yml ps
```

Wait about 30 seconds for Loki and Tempo to become ready. Check: `curl -s http://localhost:3100/ready`.

## 4. Start the ServiceNow stand-in (demo only)

In a second terminal:

```bash
cd /Users/304497/Documents/KF/USEP
.venv/bin/python observability/tools/fake_servicenow.py --port 8099
```

It prints each incident it creates or closes. Stop it with Ctrl+C.

## 5. Where everything is

All URLs are on `localhost`. Every port is bound to 127.0.0.1 only.

| What | URL or address | Login | What you see there |
|---|---|---|---|
| **Grafana** | http://localhost:3000 | user `admin`, password from the file | Home: dashboards and datasources |
| SLO dashboard | http://localhost:3000/d/usep-slo/usep-slos | as above | Error ratios and budgets (empty until traffic arrives) |
| Ingestion dashboard | http://localhost:3000/d/usep-ingestion/usep-ingestion | as above | Attempts, retries, dead letters, quarantines, spend |
| Traffic dashboard | http://localhost:3000/d/usep-traffic/usep-traffic-and-success-rate | as above | Total requests, success rate, 2xx, 4xx and 5xx counts, requests per service, outcomes over time, latency. Needs traffic (below) |
| Explore, traces | Grafana, Explore, datasource **Tempo** | as above | Search by service name `usep-e2e` |
| Explore, logs | Grafana, Explore, datasource **Loki** | as above | Query `{service_name="usep-e2e"}`; the `trace_id` label links to Tempo |
| **Prometheus** | http://localhost:9090 | none | Graph and Alerts pages; **Status, Rules** shows the 39 loaded rules |
| **Alertmanager** | http://localhost:9093 | none | Alerts page; the active demo alert appears here |
| **Tempo** API | http://localhost:3200 | none | `/ready` returns `ready`; traces are read through Grafana |
| **Loki** API | http://localhost:3100 | none | `/ready` returns `ready`; queries go through Grafana |
| **ServiceNow bridge** | http://localhost:8088 | bearer token (`secrets/bridge_token`) | `POST /page` and `POST /ticket`, called by Alertmanager; 401 without the token |
| **ServiceNow stand-in** | http://localhost:8099/incidents | none | JSON list of the incidents the bridge created |
| OTLP intake (your apps) | `localhost:4317` (gRPC), `localhost:4318` (HTTP) | none | Send traces, metrics and logs here |
| Postgres audit store (test) | `127.0.0.1:55432`, database `usep_audit`, user `postgres` | password `usep-test-only` | Test data only |

Grafana's admin password is in `platform-iac/profiles/poc/secrets/grafana_admin_password`. Do not paste it
into a ticket or a chat.

## 6. Run the checks

```bash
# One trace, its log and its metric (prints PASS):
PYTHONPATH=src .venv/bin/python observability/tools/e2e_check.py

# Alerts, runbook links and routes (prints "all checks passed"):
.venv/bin/python observability/tools/check_observability.py

# Synthetic traffic for the traffic dashboard (test data only; run for 3 minutes):
PYTHONPATH=src .venv/bin/python observability/tools/traffic_generator.py --duration 180 --rps 20

# Alert threshold tests (prints SUCCESS):
docker run --rm -v "$PWD/observability/prometheus:/rules:ro" --entrypoint promtool prom/prometheus:v2.54.1 test rules /rules/tests/burn-rate_test.yaml

# Unit tests:
.venv/bin/python -m pytest tests/unit/observability -q

# Integration tests (need the test database from the next block):
USEP_TEST_POSTGRES_DSN=postgresql://postgres:usep-test-only@127.0.0.1:55432/usep_audit .venv/bin/python -m pytest tests/integration -q
```

Do not put `#` comments at the end of a command line: zsh (the default macOS shell) passes them to the program as
arguments, which breaks promtool and others. Keep comments on their own lines, as above.

The Postgres test database is a throwaway container. Start it if it exists, or create it once:

```bash
docker start usep-audit-test || docker run -d --name usep-audit-test -e POSTGRES_PASSWORD=usep-test-only -e POSTGRES_DB=usep_audit -p 127.0.0.1:55432:5432 postgres:16
```

## 7. Run the audit jobs on the local Kubernetes cluster

```bash
kubectl apply -k platform-iac/jobs
kubectl -n usep-observability create secret generic usep-audit-secrets \
  --from-literal=USEP_AUDIT_DSN='postgresql://postgres:usep-test-only@host.rancher-desktop.internal:55432/usep_audit' \
  --from-literal=USEP_CHECKPOINT_KEY="$(openssl rand -hex 32)"
# Replace REPLACE-WITH-TENANT-UUID with a real tenant id that has audit records (the test tenant is
# 94f537f1-34dd-4560-8bb6-af4d5103a195). The job fails at once on the placeholder, which is the correct behaviour.
kubectl -n usep-observability patch configmap usep-observability-config -p '{"data":{"USEP_TENANT_ID":"REPLACE-WITH-TENANT-UUID"}}'
kubectl -n usep-observability create job checkpoint-now --from=cronjob/usep-audit-checkpoint
kubectl -n usep-observability wait --for=condition=complete job/checkpoint-now --timeout=120s
kubectl -n usep-observability create job verify-now --from=cronjob/usep-audit-verify
kubectl -n usep-observability wait --for=condition=complete job/verify-now --timeout=120s
kubectl -n usep-observability logs job/verify-now
```

Running `kubectl apply -k platform-iac/jobs` again resets `USEP_TENANT_ID` to the placeholder, so set the tenant again after each apply.

The schedules are 01:00 UTC for the checkpoint and 02:00 UTC for the verify. The `*-now` jobs run them on
demand. The secret holds the database URL and the checkpoint key, so do not put either in a file in the repo.

To stop everything: `docker compose -f platform-iac/profiles/poc/docker-compose.yml down`, and
`kubectl delete -k platform-iac/jobs` for the jobs.

## 8. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Image build: `CERTIFICATE_VERIFY_FAILED` | Step 1: create `certs/ca-bundle.pem`, and add the company root if TLS is inspected. |
| Alertmanager still sends to an old receiver, or cannot read `bridge_token` | Changed files and volume mounts need a recreate. Run `docker compose -f platform-iac/profiles/poc/docker-compose.yml up -d alertmanager` (not `restart`). |
| `servicenow-bridge` exits at start | A `SERVICENOW_*` variable is missing. The log names it. |
| Bridge refuses the instance URL | Use `https`. Plain HTTP works only for the local demo, with `BRIDGE_ALLOW_PLAIN_HTTP=1` and `host.docker.internal`. |
| Loki or Tempo not ready | Wait 30 seconds after `up`. |
| Kubernetes pod cannot reach Postgres | Use `host.rancher-desktop.internal`, not `localhost`. |
| Job pod shows `Error`, log says `invalid UUID value` | The tenant placeholder was not replaced (section 7). Patch the ConfigMap, delete the failed job, and create it again. |
| `docker run` says the name `usep-audit-test` is in use | The container exists. Use `docker start usep-audit-test`. |
| `kubectl create secret` says it already exists | The secret is there already. Keep it, or `kubectl -n usep-observability delete secret usep-audit-secrets` and create it again. |
