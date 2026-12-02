"""Manual-trigger sync endpoints. Scheduled syncs call the same SyncService.

``POST /sync/{source}`` is synchronous (the lead's accepted fallback for an async job queue): a sync usually
finishes in seconds to a few minutes, so rather than adding a background-run registry we keep the call simple
and instead make its outcome honest. A run whose every attempted scope failed answers 502, since that is almost
always an upstream problem (a dead API, an expired token, a timeout) and a 200 there would let a client's retry
race a second run. A PARTIAL run (some scopes ok, some not) still answers 200: read ``status`` in the body for
that case. A source already mid-run answers 409 instead of silently skipping every scope of the new request.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from api.deps import get_sync_service
from common.sync_models import SyncResponse, SyncStatus
from sync_service import SyncService, UnknownScopeError, UnknownSourceError

router = APIRouter(prefix="/sync", tags=["sync"])


def _apply_status(response: Response, result_status: SyncStatus) -> None:
    if result_status == SyncStatus.FAILED:
        response.status_code = status.HTTP_502_BAD_GATEWAY


@router.post("/all", response_model=list[SyncResponse])
async def sync_all(
    include_documents: bool = Query(False, description="Include every synced document in the response body."),
    sync_service: SyncService = Depends(get_sync_service),
) -> list[SyncResponse]:
    """Sync every configured source. One source failing never loses the others' results; read each
    entry's own ``status`` rather than relying on the (always 200) response code."""
    results = await sync_service.sync_all()
    return [SyncResponse.from_result(r, include_documents=include_documents) for r in results]


@router.get("/{source}/scopes", response_model=list[str])
async def list_scopes(source: str, sync_service: SyncService = Depends(get_sync_service)) -> list[str]:
    try:
        return sync_service.scopes(source)
    except UnknownSourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{source}", response_model=SyncResponse)
async def sync_one(
    source: str,
    response: Response,
    include_documents: bool = Query(False, description="Include every synced document in the response body."),
    scope: list[str] | None = Query(None, description="Limit the run to these configured scopes."),
    sync_service: SyncService = Depends(get_sync_service),
) -> SyncResponse:
    if (active := sync_service.active_run(source)) is not None:
        raise HTTPException(status_code=409, detail=f"A sync for '{source}' is already running (connector_activity_id={active}).")
    try:
        result = await sync_service.sync_source(source, scopes=scope or None)
    except UnknownSourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnknownScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _apply_status(response, result.status)
    return SyncResponse.from_result(result, include_documents=include_documents)
