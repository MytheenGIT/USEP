"""Source webhooks: a source tells us something changed, and that scope is read at once.

GitLab calls ``POST /webhooks/gitlab`` (project settings, Webhooks; trigger on push, merge request and comment events)
and sends the secret it was given in ``X-Gitlab-Token``. That secret, not the API bearer token, is what authorizes the
call, because GitLab cannot send a bearer token. With no secret configured the route answers 503 (fails closed).

The call answers at once: GitLab gives up after a few seconds, and a sync takes longer. The interval job stays on as
the safety net for a webhook that was lost, or that arrived while the same scope was already being read.
"""

from __future__ import annotations

import secrets
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status

from api.deps import get_scheduler, get_sync_service
from gitlab.connector import project_ref_from_scope
from scheduler import IngestionScheduler
from sync_service import SyncService

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])

# The events that change what the GitLab connector reads: commits, merge requests and their comments.
_EVENTS = {"push", "merge_request", "note"}


def _matching_scope(scopes: list[str], project: dict[str, Any]) -> str | None:
    names = {str(project.get("id", "")), str(project.get("path_with_namespace", "")).lower()} - {""}
    return next((s for s in scopes if project_ref_from_scope(s).lower() in names), None)


@router.post("/gitlab", status_code=status.HTTP_202_ACCEPTED)
async def gitlab_webhook(
    request: Request,
    sync_service: SyncService = Depends(get_sync_service),
    scheduler: IngestionScheduler = Depends(get_scheduler),
) -> dict[str, str]:
    expected = request.app.state.settings.gitlab.webhook_secret
    if not expected:
        raise HTTPException(status_code=503, detail="The GitLab webhook is not configured.")
    sent = request.headers.get("X-Gitlab-Token", "")
    if not secrets.compare_digest(sent.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or invalid webhook token.")

    try:
        event = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="The body is not JSON.") from exc
    if not isinstance(event, dict) or event.get("object_kind") not in _EVENTS or not isinstance(event.get("project"), dict):
        return {"status": "ignored"}
    if "gitlab" not in sync_service.available_sources:
        return {"status": "ignored"}

    scope = _matching_scope(sync_service.scopes("gitlab"), event["project"])
    if scope is None:
        logger.info("webhook.gitlab_project_not_read", project=str(event["project"].get("path_with_namespace", ""))[:200])
        return {"status": "ignored"}
    scheduler.scope_changed("gitlab", scope)
    return {"status": "accepted"}
