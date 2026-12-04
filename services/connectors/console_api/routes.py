"""The /api routes the UI calls (contract: ui/README.md)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from console_api.accounts import check_login, is_sha256_hex, list_accounts
from console_api.auth import Session, bearer_token, require_session
from console_api.connectivity import check_connection
from console_api.errors import ConsoleError
from console_api.ids import utc_now_iso, uuid7
from console_api.models import (
    Configuration,
    ConnectionCheck,
    ConnectorDefault,
    LoginBody,
    Organization,
    OrganizationUpdate,
    RepositoryList,
    SchedulerSettings,
    SessionOut,
    TenantGraphRef,
    UserRow,
)
from console_api.organization import get_organization, update_organization
from console_api.repositories import RepositoryListError, list_repositories
from console_api.scheduler_store import resolve_cron_settings
from console_api.secrets_store import Credentials
from console_api.validation import (
    FIGMA_DPIA_MESSAGE,
    SPECS,
    parse_config,
    parse_connector,
    server_base_url,
    server_credentials,
)
from db.connector_registry import SORT_COLUMNS
from fastapi import APIRouter, Depends, Request, Response

from usep.ingestion.ports.audit import AuditEvent

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/api", tags=["console"])


async def _audit(request: Request, action: str, status: str, actor: str, **details: Any) -> None:
    try:
        await request.app.state.audit.record(
            AuditEvent(source="console", action=action, status=status, at=datetime.now(UTC), details={
                "actor": actor, "request_id": getattr(request.state, "request_id", None),
                "client_ip": request.client.host if request.client else None, **details,
            })
        )
    except Exception as exc:  # noqa: BLE001 -- an audit store problem is logged, it does not break the admin's request
        logger.warning("console.audit_failed", action=action, error=type(exc).__name__)


def _client_key(request: Request, username: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{host}|{username.lower()}"


@router.post("/auth/login", response_model=SessionOut)
async def login(body: LoginBody, request: Request) -> SessionOut:
    """The form sends the SHA-256 hex digest of the typed password; it is compared with the stored hash."""
    state, settings = request.app.state, request.app.state.settings
    key = _client_key(request, body.username)
    state.throttle.check(key)
    role = None
    if is_sha256_hex(body.password):
        role = await check_login(state.session_factory, settings.tenant_id, body.username, body.password)
    if role is None:
        state.throttle.fail(key)
        await _audit(request, "auth.login", "denied", body.username[:64])
        raise ConsoleError(401, "invalid_credentials", "Invalid username or password")
    state.throttle.reset(key)
    session = state.sessions.create(body.username, role)
    await _audit(request, "auth.login", "success", body.username[:64], role=role)
    return SessionOut(token=session.token, username=session.username, role=session.role)


@router.get("/users", response_model=list[UserRow])
async def read_users(request: Request, session: Session = Depends(require_session)) -> list[UserRow]:
    rows = await list_accounts(request.app.state.session_factory, request.app.state.settings.tenant_id)
    return [UserRow(**row) for row in rows]


@router.get("/organization", response_model=Organization)
async def read_organization(request: Request, session: Session = Depends(require_session)) -> Organization:
    organization = await get_organization(request.app.state.session_factory, request.app.state.settings.tenant_id)
    if organization is None:
        raise ConsoleError(404, "not_found", "The organization is not set up; the seed did not run")
    return organization


@router.put("/organization", response_model=Organization)
async def save_organization(payload: OrganizationUpdate, request: Request, session: Session = Depends(require_session)) -> Organization:
    state = request.app.state
    if not await update_organization(state.session_factory, state.settings.tenant_id, payload):
        raise ConsoleError(404, "not_found", "The organization is not set up; the seed did not run")
    await _audit(request, "organization.save", "success", session.username)
    return await read_organization(request, session)


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, session: Session = Depends(require_session)) -> Response:
    token = bearer_token(request)
    if token:
        request.app.state.sessions.revoke(token)
    await _audit(request, "auth.logout", "success", session.username)
    return Response(status_code=204)


@router.get("/configurations", response_model=list[Configuration])
async def list_configurations(request: Request, session: Session = Depends(require_session)) -> list[Configuration]:
    return await request.app.state.store.list(str(request.app.state.settings.tenant_id))


@router.get("/connector-defaults", response_model=dict[str, ConnectorDefault])
async def connector_defaults(request: Request, session: Session = Depends(require_session)) -> dict[str, ConnectorDefault]:
    settings = request.app.state.settings
    return {
        key: ConnectorDefault(
            base_url=(server_base_url(settings, key) or None) if spec.needs_base_url else None,
            credentials_configured=server_credentials(settings, key) is not None,
            blocked_reason=FIGMA_DPIA_MESSAGE if key == "figma" and not settings.figma.dpia_approved else None,
            ssh_available=spec.supports_ssh,
        )
        for key, spec in SPECS.items()
    }


@router.post("/connectors/{source}/test", response_model=ConnectionCheck)
async def test_connector(
    source: str, payload: dict[str, Any], request: Request, session: Session = Depends(require_session)
) -> ConnectionCheck:
    spec = SPECS.get(source)
    if spec is None:
        raise ConsoleError(404, "not_found", "Unknown connector")
    settings = request.app.state.settings
    errors: dict[str, str] = {}
    parsed = await parse_connector(spec, payload, settings, errors, require_targets=False)
    if errors:
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", errors)
    result = await check_connection(spec, parsed, settings, request.app.state.runtime_for)
    await _audit(request, "connector.test", "success" if result.ok else "failed", session.username, connector=source)
    return result


@router.post("/connectors/{source}/repositories", response_model=RepositoryList)
async def connector_repositories(
    source: str, payload: dict[str, Any], request: Request, session: Session = Depends(require_session)
) -> RepositoryList:
    """The repositories the entered token can reach (GitHub and GitLab), for choosing from."""
    spec = SPECS.get(source)
    if spec is None or not spec.supports_all:
        raise ConsoleError(404, "not_found", "That connector has no repositories to choose from")
    errors: dict[str, str] = {}
    parsed = await parse_connector(spec, payload, request.app.state.settings, errors, require_targets=False)
    if errors:
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", errors)
    try:
        result = await list_repositories(spec, parsed, request.app.state.settings, request.app.state.runtime_for)
    except RepositoryListError as exc:
        await _audit(request, "connector.repositories", "failed", session.username, connector=source)
        raise ConsoleError(422, "repositories_unavailable", str(exc)) from exc
    await _audit(request, "connector.repositories", "success", session.username, connector=source, count=len(result.repositories))
    return result


@router.post("/configurations", response_model=Configuration, status_code=201)
async def create_configuration(
    payload: dict[str, Any], request: Request, session: Session = Depends(require_session)
) -> Configuration:
    state = request.app.state
    parsed, errors = await parse_config(payload, state.settings)
    if errors:
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", errors)
    config = Configuration(
        id=uuid7(), tenant_id=str(state.settings.tenant_id), name=parsed.name, status="submitted",
        created_at=utc_now_iso(), created_by=session.username,
        connectors={k: v.summary for k, v in parsed.connectors.items()},
    )
    for key, connector in parsed.connectors.items():
        if connector.credentials is not None:
            await state.secrets.put(config.id, key, Credentials(connector.credentials.email, connector.credentials.secret, connector.credentials.ssh_key))
    await state.store.save(config)
    await _audit(
        request, "configuration.create", "success", session.username, configuration_id=config.id,
        tenant_id=config.tenant_id, connectors=[k for k, v in config.connectors.items() if v.enabled],
    )
    task = asyncio.create_task(state.processor.run(config.model_copy(deep=True), session.username))
    state.background_tasks.add(task)
    task.add_done_callback(state.background_tasks.discard)
    return config


@router.post("/configurations/{config_id}/connectors", response_model=Configuration)
async def add_connectors(
    config_id: str, payload: dict[str, Any], request: Request, session: Session = Depends(require_session)
) -> Configuration:
    """Add connectors to a configuration that is ready. Only the new ones are read; the graph is rebuilt from saved results."""
    state = request.app.state
    config = await _get_or_404(request, config_id)
    if config.status != "ready":
        raise ConsoleError(409, "not_ready", "A connector can be added once the configuration is ready. Use Edit and resubmit instead.")
    sections = payload.get("connectors")
    sections = sections if isinstance(sections, dict) else {}
    errors: dict[str, str] = {}
    added: dict[str, Any] = {}
    already: list[str] = []
    for key, spec in SPECS.items():
        section = sections.get(key)
        if not isinstance(section, dict) or section.get("enabled") is not True:
            continue
        existing = config.connectors.get(key)
        if existing is not None and existing.enabled:
            already.append(spec.label)
            continue
        added[key] = await parse_connector(spec, section, state.settings, errors)
    if already:
        errors["connectors"] = f"{', '.join(already)} {'is' if len(already) == 1 else 'are'} already in this configuration"
    elif not added:
        errors["connectors"] = "Select at least one connector to add"
    if errors:
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", errors)
    for key, parsed in added.items():
        config.connectors[key] = parsed.summary
        if parsed.credentials is not None:
            await state.secrets.put(config.id, key, Credentials(parsed.credentials.email, parsed.credentials.secret, parsed.credentials.ssh_key))
    config.status, config.status_detail = "processing", None
    await state.store.save(config)
    await _audit(request, "configuration.add_connectors", "success", session.username, configuration_id=config.id, tenant_id=config.tenant_id, connectors=list(added))
    task = asyncio.create_task(state.processor.run_added(config.model_copy(deep=True), list(added), session.username))
    state.background_tasks.add(task)
    task.add_done_callback(state.background_tasks.discard)
    return config


@router.put("/configurations/{config_id}/connectors/{source}", response_model=Configuration, status_code=202)
async def update_connector(
    config_id: str, source: str, payload: dict[str, Any], request: Request, session: Session = Depends(require_session)
) -> Configuration:
    """Edit one connector of a ready configuration: its settings are updated in place (same configuration, same
    connector), and it is read again in full. Nothing else in the configuration is read."""
    state = request.app.state
    spec = SPECS.get(source)
    config = await _get_or_404(request, config_id)
    previous = config.connectors.get(source)
    if spec is None or previous is None or not previous.enabled:
        raise ConsoleError(404, "not_found", "That connector is not in this configuration")
    if config.status != "ready":
        raise ConsoleError(409, "not_ready", "A connector can be edited once the configuration is ready.")
    sections = payload.get("connectors")
    section = sections.get(source) if isinstance(sections, dict) else None
    if not isinstance(section, dict):
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", {"connectors": "Connector settings are required"})
    errors: dict[str, str] = {}
    parsed = await parse_connector(spec, {**section, "enabled": True}, state.settings, errors)
    if errors:
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", errors)
    if parsed.credentials is not None:
        await state.secrets.put(config.id, source, Credentials(parsed.credentials.email, parsed.credentials.secret, parsed.credentials.ssh_key))
    config.connectors[source] = parsed.summary
    config.status, config.status_detail = "processing", None
    await state.store.save(config)
    await _audit(request, "configuration.update_connector", "success", session.username, configuration_id=config.id, tenant_id=config.tenant_id, connector=source)
    task = asyncio.create_task(state.processor.update_connector(config.model_copy(deep=True), source, previous.model_copy(deep=True), session.username))
    state.background_tasks.add(task)
    task.add_done_callback(state.background_tasks.discard)
    return config


@router.post("/configurations/{config_id}/connectors/{source}/refresh", response_model=Configuration, status_code=202)
async def refetch_connector(
    config_id: str, source: str, request: Request, session: Session = Depends(require_session)
) -> Configuration:
    """Read one connector of a ready configuration again, now. The rest of the configuration is not read."""
    state = request.app.state
    config = await _get_or_404(request, config_id)
    summary = config.connectors.get(source)
    if summary is None or not summary.enabled:
        raise ConsoleError(404, "not_found", "That connector is not in this configuration")
    if config.status != "ready":  # no await from here to the save, so two clicks cannot both start a refetch
        raise ConsoleError(409, "not_ready", "A connector can be refetched once the configuration is ready.")
    config.status, config.status_detail = "processing", None
    await state.store.save(config)
    await _audit(request, "configuration.refetch_connector", "success", session.username, configuration_id=config.id, tenant_id=config.tenant_id, connector=source)
    task = asyncio.create_task(state.processor.refetch(config.model_copy(deep=True), source, session.username))
    state.background_tasks.add(task)
    task.add_done_callback(state.background_tasks.discard)
    return config


async def _get_or_404(request: Request, config_id: str) -> Configuration:
    config = await request.app.state.store.get(str(request.app.state.settings.tenant_id), config_id)
    if config is None:
        raise ConsoleError(404, "not_found", "Configuration not found")
    return config


@router.get("/configurations/{config_id}", response_model=Configuration)
async def get_configuration(config_id: str, request: Request, session: Session = Depends(require_session)) -> Configuration:
    return await _get_or_404(request, config_id)


@router.get("/settings/scheduler", response_model=SchedulerSettings)
async def get_scheduler_settings(request: Request, session: Session = Depends(require_session)) -> SchedulerSettings:
    settings = request.app.state.settings
    enabled, cron = await request.app.state.scheduler_settings.get(settings.tenant_id, list(SPECS))
    return SchedulerSettings(enabled=enabled, cron=cron)


@router.put("/settings/scheduler", response_model=SchedulerSettings)
async def save_scheduler_settings(
    payload: SchedulerSettings, request: Request, session: Session = Depends(require_session)
) -> SchedulerSettings:
    cron, errors = resolve_cron_settings(payload.enabled, payload.cron, list(SPECS))
    if errors:
        raise ConsoleError(422, "validation_failed", "Check the highlighted fields", errors)
    settings = request.app.state.settings
    await request.app.state.scheduler_settings.save(settings.tenant_id, payload.enabled, cron)
    request.app.state.console_scheduler.apply(payload.enabled, cron)  # takes effect now, no restart
    await _audit(request, "settings.scheduler.save", "success", session.username, enabled=payload.enabled)
    return SchedulerSettings(enabled=payload.enabled, cron=cron)


@router.get("/configurations/{config_id}/files/{blob_sha}")
async def get_file(config_id: str, blob_sha: str, request: Request, session: Session = Depends(require_session)) -> dict:
    """The whole text of one changed file, fetched when someone opens it in the graph (the graph itself holds only the diff)."""
    config = await _get_or_404(request, config_id)
    try:
        record = await request.app.state.store.load_blob(config.id, blob_sha)
    except KeyError:
        record = None
    if record is None:
        raise ConsoleError(404, "not_found", "That file's text is not stored")
    await _audit(request, "file.read", "success", session.username, configuration_id=config.id, blob_sha=blob_sha)
    return record


@router.get("/graph", response_model=TenantGraphRef | None)
async def read_tenant_graph(session: Session = Depends(require_session)) -> TenantGraphRef | None:
    """The organization's knowledge graph. Nothing generates one any more, so there is none yet (null) until the
    graph built by the team is read from the database here."""
    return None


# --- The new data model, read back for the Activity page. Rows are scoped to the server's tenant; a connector's
# --- token is never returned (only whether one is stored). Empty when the database is not Postgres.


def _json_rows(rows: list[dict]) -> list[dict]:
    return [{k: v.isoformat() if isinstance(v, datetime) else str(v) if isinstance(v, UUID) else v for k, v in row.items()} for row in rows]


@router.get("/data/connectors")
async def list_registered_connectors(request: Request, session: Session = Depends(require_session)) -> list[dict]:
    state = request.app.state
    return _json_rows(await state.connector_registry.list_connectors(state.settings.tenant_id))


@router.get("/data/activities")
async def list_connector_activities(request: Request, limit: int = 50, session: Session = Depends(require_session)) -> list[dict]:
    state = request.app.state
    return _json_rows(await state.connector_registry.list_activities(state.settings.tenant_id, max(1, min(limit, 200))))


@router.get("/data/statuses")
async def list_statuses(request: Request, session: Session = Depends(require_session)) -> list[dict]:
    """The states the Logs page's Status dropdown offers: the status table, as type (code) and name (label)."""
    return await request.app.state.connector_registry.list_statuses()


@router.get("/data/audit")
async def list_audit_log(
    request: Request, page: int = 1, page_size: int = 25, sort: str = "when", direction: str = "desc",
    connector: str | None = None, authentication: bool = False,
    when_from: str | None = None, when_to: str | None = None, event: str | None = None, status: str | None = None,
    created_by: str | None = None, details: str | None = None,
    session: Session = Depends(require_session),
) -> dict:
    """One page of the Logs table, sorted and filtered on the server. Dates are YYYY-MM-DD; text filters match anywhere."""
    state = request.app.state
    if sort not in SORT_COLUMNS:
        raise ConsoleError(422, "validation_failed", "Unknown column to sort by", {"sort": "Choose a column"})
    for name, value in (("when_from", when_from), ("when_to", when_to)):
        if value:
            try:
                datetime.fromisoformat(value)
            except ValueError as exc:
                raise ConsoleError(422, "validation_failed", "Dates are YYYY-MM-DD", {name: "Use YYYY-MM-DD"}) from exc
    texts = {"event": event, "status": status, "created_by": created_by, "details": details}
    filters = {k: v.strip()[:200] for k, v in texts.items() if v and v.strip()}
    if when_from:
        filters["when_from"] = when_from
    if when_to:
        filters["when_to"] = when_to
    if connector and connector.strip():
        filters["connector"] = connector.strip().lower()[:32]
    size = max(1, min(page_size, 100))
    result = await state.connector_registry.list_audit(
        state.settings.tenant_id, page=max(1, page), page_size=size, authentication=authentication,
        sort=sort, descending=direction.lower() != "asc", filters=filters,
    )
    return {**result, "items": _json_rows(result["items"])}
