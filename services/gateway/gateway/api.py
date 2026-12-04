"""Gateway (C-12, PoC): login, the Ask endpoint and the single-page UI. The composition root for my services.

Login is basic for the PoC (username and password, argon2). The auth layer is one function, `current_user`, so
OIDC can replace it without touching the routes. The user store, the search store and the audit writer belong to
other owners and are injected; there is no default, so nothing here guesses a database.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from context_engine import service as engine
from context_engine.ports import SearchStore
from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, Field

from gateway.ports import UserStore
from gateway.settings import Settings
from usep.adapters.voyage import embedder_for
from usep.embeddings import EmbeddingProfile, new_profile_id
from usep.ids import check_tenant_id, new_id
from usep.ports.alerts import DataProtectionAlerts
from usep.ports.audit import AuditWriter
from usep.ports.entities import EntityDirectory
from usep.ports.evidence import ChunkTextStore
from usep.ports.models import LLM, Embedder
from usep.search_filter import build_filter

log = logging.getLogger(__name__)

UI_FILE = Path(__file__).parent / "ui" / "index.html"
# a session, and the access list it carries, is trusted for one hour, then the user logs in again
SESSION_MAX_AGE_SECONDS = 3600
LOGIN_MAX_FAILURES = 5  # wrong passwords per address and user name within the window, then HTTP 429
LOGIN_MAX_IN_FLIGHT = 10  # password checks running at once per address and user name; more get HTTP 429
LOGIN_WINDOW_SECONDS = 900
MAX_TRACKED_LOGINS = 10_000
MAX_QUESTION_CHARS = 4000


class Login(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=1000)


class QueryIn(BaseModel):
    question: str = Field(max_length=MAX_QUESTION_CHARS)
    # optional restrictions; empty means none. Validated by usep.search_filter.build_filter (unknown values are rejected)
    sources: list[str] = Field(default_factory=list, max_length=100)
    repos: list[str] = Field(default_factory=list, max_length=100)
    stories: list[str] = Field(default_factory=list, max_length=100)


def create_app(
    settings: Settings,
    *,
    user_store_factory: Callable[[], UserStore],
    search_store_factory: Callable[[str], SearchStore],
    audit_factory: Callable[[str, str], AuditWriter],
    text_store_factory: Callable[[str], ChunkTextStore] | None = None,
    entity_directory_factory: Callable[[str], EntityDirectory] | None = None,
    alert_factory: Callable[[str], DataProtectionAlerts] | None = None,
) -> FastAPI:
    if (
        not settings.session_secret
    ):  # fail closed: a known default would let anyone forge a session and its tenant
        raise RuntimeError("USEP_SESSION_SECRET is not set")
    provider_key = {
        "openai": settings.openai_api_key,
        "voyage": settings.voyage_api_key,
    }.get(settings.embedding_provider)
    if provider_key == "":  # without it every question's embedding fails, so stop here instead
        raise RuntimeError(
            f"USEP_{settings.embedding_provider.upper()}_API_KEY is not set for the "
            f"{settings.embedding_provider} embedding provider"
        )
    signer = URLSafeTimedSerializer(settings.session_secret, salt="session")
    hasher = PasswordHasher()
    dummy_hash = hasher.hash(
        secrets.token_hex(16)
    )  # checked when the user name is unknown, so both cases take the same time
    failures: dict[
        str, list[float]
    ] = {}  # shortcut: per process, so with several workers the limit multiplies; share it when OIDC replaces login
    guard = (
        threading.Lock()
    )  # login runs on threadpool threads; every read and write of `failures` and `in_flight` holds it
    in_flight: dict[str, int] = {}  # password checks running now, per address and user name
    # Sessions signed out here, by session ID (`sid`), until the time the cookie would have expired anyway.
    # shortcut: per process, so with several workers a signed-out session still works on the others until it expires
    # (an hour); share it, or keep sessions in the user store, when OIDC replaces login.
    revoked: dict[str, float] = {}
    deps = engine_deps(
        settings,
        search_store_factory,
        audit_factory,
        text_store_factory,
        entity_directory_factory,
        alert_factory,
    )
    app = FastAPI(title="Context Layer (PoC gateway)")

    def recent_failures(key: str) -> int:
        now = time.time()
        kept = [t for t in failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
        if kept:
            failures[key] = kept
        else:
            failures.pop(key, None)
        return len(kept)

    def note_failure(key: str) -> None:
        if key not in failures and len(failures) >= MAX_TRACKED_LOGINS:
            # Keeps memory bounded when someone sprays user names. Forget the entry with the fewest recent failures
            # (a sprayed name), never the whole table, so a user who is locked out stays locked out.
            for known in list(failures):
                recent_failures(known)  # drops the entries whose failures are all outside the window
            if len(failures) >= MAX_TRACKED_LOGINS:
                failures.pop(min(failures, key=lambda k: (len(failures[k]), failures[k][-1])))
        failures.setdefault(key, []).append(time.time())

    def current_user(
        session: str | None = Cookie(default=None, alias="ctx_session"),
    ) -> dict[str, Any]:
        if not session:
            raise HTTPException(401, "login required")
        try:
            user: dict[str, Any] = signer.loads(
                session, max_age=SESSION_MAX_AGE_SECONDS
            )  # also raises for an expired session
        except BadSignature as exc:
            raise HTTPException(401, "invalid session") from exc
        with guard:
            if user.get("sid") in revoked:
                raise HTTPException(401, "invalid session")
        return user

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(UI_FILE)

    @app.post("/login")
    def login(body: Login, request: Request, response: Response) -> dict[str, str]:
        key = f"{request.client.host if request.client else ''}|{body.username.lower()}"
        with guard:
            # attempts still being checked count too, so requests sent at the same time cannot all pass; they have
            # their own, higher cap so a few correct logins sent at once (several tabs) are not refused
            if recent_failures(key) >= LOGIN_MAX_FAILURES or in_flight.get(key, 0) >= LOGIN_MAX_IN_FLIGHT:
                raise HTTPException(429, "too many failed attempts; try again later")
            in_flight[key] = in_flight.get(key, 0) + 1
        wrong = False
        try:
            store = user_store_factory()
            try:
                row = store.user_by_username(body.username)  # (tenant_id, id, password_hash, principals)
            finally:
                store.close()
            try:
                hasher.verify(row[2] if row else dummy_hash, body.password)
                wrong = row is None
            except VerifyMismatchError:
                wrong = True
        finally:
            # One locked step: the attempt stops being in flight and, if the password was wrong, becomes a failure.
            # Two steps would leave a gap where it counts as neither. A user-store outage is not a wrong password:
            # it leaves no failure behind.
            with guard:
                in_flight[key] -= 1
                if not in_flight[key]:
                    del in_flight[key]
                if wrong:
                    note_failure(key)
        if wrong or row is None:
            if row is not None:  # an unknown user name has no tenant to write the event under
                try:
                    audit_factory("gateway", check_tenant_id(row[0])).record(
                        str(new_id()), body.username, "login_failed", "user", row[1]
                    )
                except Exception:
                    # A wrong password is a 401 for every user name. If this write could turn it into a 500, the
                    # answer would tell a known name from an unknown one (the audit store down, a bad tenant ID).
                    log.exception("login_failed event not written")
            raise HTTPException(401, "bad credentials")
        with guard:
            failures.pop(key, None)
        tenant_id = check_tenant_id(row[0])  # tenant IDs are UUID v7; anything else fails closed
        audit_factory("gateway", tenant_id).record(str(new_id()), body.username, "login", "user", row[1])
        token = signer.dumps(
            {
                "sid": str(new_id()),  # one per login, so signing out ends this session and not the next
                "tenant_id": tenant_id,
                "id": row[1],
                "username": body.username,
                "principals": row[3],
            }
        )
        response.set_cookie(
            "ctx_session",
            token,
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            max_age=SESSION_MAX_AGE_SECONDS,
        )
        return {"status": "ok"}

    @app.post("/logout")
    def logout(
        response: Response,
        user: dict[str, Any] = Depends(current_user),  # noqa: B008 - FastAPI's own idiom
    ) -> dict[str, str]:
        now = time.time()
        with guard:
            for known in [k for k, until in revoked.items() if until <= now]:
                del revoked[known]  # keeps the table to the sessions that could still be used
            if user.get(
                "sid"
            ):  # a session issued before session IDs existed has none; it expires within the hour
                revoked[user["sid"]] = now + SESSION_MAX_AGE_SECONDS
        audit_factory("gateway", user["tenant_id"]).record(
            str(new_id()), user["username"], "logout", "user", user["id"]
        )
        response.delete_cookie("ctx_session", httponly=True, samesite="strict", secure=settings.cookie_secure)
        return {"status": "ok"}

    @app.post("/query")
    def query(
        body: QueryIn,
        user: dict[str, Any] = Depends(current_user),  # noqa: B008 - FastAPI's own idiom
    ) -> dict[str, Any]:
        try:
            flt = build_filter(body.sources, body.repos, body.stories)
        except ValueError as exc:  # an unknown source or a malformed value is rejected, never ignored
            raise HTTPException(422, str(exc)) from exc
        result = engine.answer_question(
            body.question,
            user["username"],
            user["principals"],
            user["tenant_id"],
            deps,
            flt,
        )
        if result.failed:  # a search or model service was down: an outage, not "no supported answer"
            raise HTTPException(
                503,
                f"a search or model service is unavailable; try again (trace {result.trace_id})",
            )
        return {
            "trace_id": result.trace_id,
            "refused": result.refused,
            "partially_supported": result.partially_supported,
            "answer": result.answer,
            "unsupported": result.unsupported,
            "sources": result.sources,
            "withheld": result.withheld,
        }

    return app


def engine_deps(
    settings: Settings,
    search_store_factory: Callable[[str], SearchStore],
    audit_factory: Callable[[str, str], AuditWriter],
    text_store_factory: Callable[[str], ChunkTextStore] | None = None,
    entity_directory_factory: Callable[[str], EntityDirectory] | None = None,
    alert_factory: Callable[[str], DataProtectionAlerts] | None = None,
) -> engine.EngineDeps:
    """Wires the model adapters to the context engine. Provider and model names come from settings only."""
    from context_engine.domain.answer import Judge

    profile_id = new_profile_id(
        settings.embedding_provider,
        settings.default_embedding_model,
        settings.embedding_dimension,
    )
    profile = EmbeddingProfile(
        profile_id=profile_id,
        provider=settings.embedding_provider,
        model=settings.default_embedding_model,
        dimension=settings.embedding_dimension,
        active=True,
        external=settings.embedding_provider != "local-hash",
    )

    def make_llm(model: str) -> LLM | None:
        if settings.llm_provider == "anthropic" and settings.anthropic_api_key:
            from context_engine.adapters.anthropic import AnthropicLLM

            return AnthropicLLM(settings.anthropic_api_key, model)
        if settings.llm_provider == "bedrock":  # ADR-022: Bedrock is the accepted gateway
            from context_engine.adapters.bedrock import BedrockLLM

            return BedrockLLM(model, settings.aws_region)
        return None

    llm = make_llm(settings.llm_model)
    judge = None
    if llm is not None:
        cheap = settings.llm_judge_model != settings.llm_model
        fast = (
            make_llm(settings.llm_judge_model) or llm
        )  # the same settings built llm, so this is only a type guard
        judge = Judge(fast, llm) if cheap else Judge(llm)
    embedders: dict[str, Embedder] = {}

    def shared_embedder(
        p: EmbeddingProfile,
    ) -> Embedder:  # one embedder, and so one HTTP client, per profile for the life of the app
        if p.profile_id not in embedders:
            embedders[p.profile_id] = embedder_for(p, settings.voyage_api_key, settings.openai_api_key)
        return embedders[p.profile_id]

    return engine.EngineDeps(
        repo_factory=search_store_factory,
        audit_factory=audit_factory,
        active_profile=profile,
        embedder_for=shared_embedder,
        text_store_factory=text_store_factory,
        entity_directory_factory=entity_directory_factory,
        alert_factory=alert_factory,
        llm=llm,
        judge=judge,
    )
