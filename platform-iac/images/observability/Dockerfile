# Image for the observability services and jobs: the ServiceNow bridge and the audit checkpoint and verify commands.
# Build from the repository root:
#   docker build -f platform-iac/images/observability/Dockerfile -t usep-observability:0.1.0 .
# Behind a TLS-inspecting proxy, pass the CA bundle as a build secret (it is not stored in any layer):
#   docker build --secret id=ca_bundle,src=platform-iac/images/observability/certs/ca-bundle.pem \
#     -f platform-iac/images/observability/Dockerfile -t usep-observability:0.1.0 .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN --mount=type=secret,id=ca_bundle,required=false \
    if [ -f /run/secrets/ca_bundle ]; then export PIP_CERT=/run/secrets/ca_bundle; fi \
 && pip install ".[postgres]" \
 && useradd --create-home --uid 10001 usep
USER 10001

# Default: the ServiceNow bridge. Jobs override the command (see platform-iac/jobs).
CMD ["python", "-m", "usep.observability.paging"]
