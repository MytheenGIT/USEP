# Build from the repo root so the image includes the shared code in src/usep:
#   docker build -f services/connectors/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# git and ssh: reading a repository with an SSH key the admin typed in (see common/git_ssh.py)
RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Corporate TLS inspection (Zscaler/UST root CAs): trust the bundle for pip and other HTTPS clients during the build.
# certs/corp-ca.pem is exported from the host keychain; see services/connectors/certs/README.md.
COPY services/connectors/certs/ /usr/local/share/corp-ca/
ENV PIP_CERT=/usr/local/share/corp-ca/corp-ca.pem \
    REQUESTS_CA_BUNDLE=/usr/local/share/corp-ca/corp-ca.pem \
    SSL_CERT_FILE=/usr/local/share/corp-ca/corp-ca.pem

COPY services/connectors/requirements.txt services/connectors/requirements.txt
RUN pip install --no-cache-dir -r services/connectors/requirements.txt

COPY pyproject.toml README.md ./
COPY src ./src
# usep.ingestion lives in services/connectors. Put it inside the installed usep package: otherwise the installed
# usep shadows the connector's folder and "usep.ingestion" cannot be imported.
COPY services/connectors/usep/ingestion ./src/usep/ingestion
RUN pip install --no-cache-dir ".[crypto,s3]"

COPY services/connectors ./services/connectors
WORKDIR /app/services/connectors

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
