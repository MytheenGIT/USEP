"""The app starts OpenTelemetry only when a collector endpoint is configured."""

from __future__ import annotations

import importlib
import uuid

from console_api.auth import hash_password


def _app_module(tmp_path, monkeypatch, endpoint: str | None):
    """Import `main` with the settings it needs; the import builds the app once."""
    monkeypatch.setenv("INGESTION_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("INGESTION_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("TENANT_ID", str(uuid.uuid4()))
    monkeypatch.setenv("INGESTION_API_TOKEN", "service-token")
    monkeypatch.setenv("INGESTION_ENCRYPTION_SECRET", "test-encryption-secret")
    monkeypatch.setenv("INGESTION_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/ingest.db")
    monkeypatch.setenv("INGESTION_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("INGESTION_ADMIN_PASSWORD_HASH", hash_password("s3cret-test"))
    if endpoint is None:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    else:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
    return importlib.import_module("main")


def _spy(monkeypatch, main) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(main, "setup_telemetry", lambda **kwargs: calls.append(kwargs) or (lambda: None))
    return calls


def test_telemetry_is_off_without_an_endpoint(tmp_path, monkeypatch) -> None:
    main = _app_module(tmp_path, monkeypatch, endpoint=None)
    calls = _spy(monkeypatch, main)

    main.create_app()

    assert calls == []


def test_telemetry_starts_for_this_service_when_an_endpoint_is_set(tmp_path, monkeypatch) -> None:
    main = _app_module(tmp_path, monkeypatch, endpoint="http://127.0.0.1:4317")
    calls = _spy(monkeypatch, main)
    monkeypatch.setenv("DEPLOY_ENV", "poc")

    main.create_app()

    assert calls == [{"service": "usep-connectors", "version": main.APP_VERSION, "component": "C-01", "environment": "poc"}]
