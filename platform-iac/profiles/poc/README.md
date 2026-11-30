# PoC observability profile

One host, the whole stack from `observability/`. Same images and configs as the pilot.

## Before the first run

1. Create the Grafana admin password file (it is git-ignored):

   ```bash
   mkdir -p platform-iac/profiles/poc/secrets
   printf '%s' 'choose-a-password' > platform-iac/profiles/poc/secrets/grafana_admin_password
   ```

2. Check the config without starting anything:

   ```bash
   docker compose -f platform-iac/profiles/poc/docker-compose.yml config --quiet
   ```

3. Start the stack:

   ```bash
   docker compose -f platform-iac/profiles/poc/docker-compose.yml up -d
   ```

Services send OTLP to `localhost:4317` (gRPC) or `localhost:4318` (HTTP).

## Not verified yet

- The image tags are pinned but have not been pulled here. Check each one in its registry on first run.
- Nothing has been loaded into Prometheus or the Collector from this machine. Run
  `observability/tools/check_observability.py` for the config checks.
- Grafana's `$${__value.raw}` escape in the Loki derived field must be checked in Grafana.
