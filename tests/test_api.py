"""The gateway with fakes: login, the Ask endpoint, and the tenant reaching every store and audit writer."""

import dataclasses

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from gateway.api import create_app
from gateway.settings import Settings

TENANT_A = "0192f3a0-0000-7000-8000-00000000000a"
TENANT_B = "0192f3a0-0000-7000-8000-00000000000b"
SETTINGS = Settings(
    session_secret="test-secret",
    embedding_provider="local-hash",
    voyage_api_key="",
    default_embedding_model="m",
    llm_provider="none",
    anthropic_api_key="",
    llm_model="m",
    llm_judge_model="m",
    aws_region=None,
    cookie_secure=False,
)  # the test client speaks plain HTTP
HASH = PasswordHasher().hash("pw")


class Users:
    def __init__(self):
        self.rows = {
            "alice": (TENANT_A, "user-a", HASH, ["team-a"]),
            "bob": (TENANT_B, "user-b", HASH, ["team-b"]),
            "mallory": ("not-a-uuid", "user-m", HASH, ["team-m"]),
        }

    def user_by_username(self, username):
        return self.rows.get(username)

    def close(self):
        pass


class SearchStore:
    """Only what a refusal needs: the engine logs the query and commits."""

    def log_query(self, *args, **kwargs):
        pass

    def commit(self):
        pass

    def close(self):
        pass


class Audit:
    """Stands in for the audit writer, which another team owns."""

    def __init__(self):
        self.rows = []

    def factory(self, component, tenant_id):
        rows = self.rows

        class Writer:
            def record(self, trace_id, actor, action, object_type, object_id, **fields):
                row = {
                    "actor": actor,
                    "action": action,
                    "component": component,
                    "tenant_id": tenant_id,
                    **fields,
                }
                rows.append(row)
                return row

        return Writer()


class Alerts:
    """Stands in for the data-protection alerts, which another team owns."""

    def __init__(self):
        self.calls = []

    def factory(self, tenant_id):
        calls = self.calls

        class Sink:
            def alert(self, trace_id, where, counts):
                calls.append((tenant_id, where, dict(counts)))

        return Sink()


def make_client(settings=SETTINGS, alerts=None):
    audit, tenants = Audit(), []

    def search_store(tenant_id):
        tenants.append(tenant_id)
        return SearchStore()

    app = create_app(
        settings,
        user_store_factory=Users,
        search_store_factory=search_store,
        audit_factory=audit.factory,
        alert_factory=alerts.factory if alerts else None,
    )
    return TestClient(app), audit, tenants


def login(client, username):
    return client.post("/login", json={"username": username, "password": "pw"})


def test_session_tenant_reaches_the_search_store_and_every_audit_event():
    client, audit, tenants = make_client()
    assert login(client, "alice").status_code == 200
    answer = client.post("/query", json={"question": "who owns billing?"})
    assert (
        answer.status_code == 200 and answer.json()["refused"] is True
    )  # no LLM configured: a refusal, not a 500
    assert tenants and set(tenants) == {TENANT_A}
    assert all(row["tenant_id"] == TENANT_A for row in audit.rows)
    actions = [row["action"] for row in audit.rows]
    for expected in ("login", "question_asked", "refused"):
        assert expected in actions
    assert {row["component"] for row in audit.rows} == {"gateway", "context_engine"}


def test_each_user_gets_their_own_tenant():
    client, audit, tenants = make_client()
    login(client, "bob")
    client.post("/query", json={"question": "q"})
    assert set(tenants) == {TENANT_B} and all(row["tenant_id"] == TENANT_B for row in audit.rows)


def test_a_wrong_password_for_a_known_user_is_audited_without_the_password():
    client, audit, _ = make_client()
    wrong = {"username": "alice", "password": "not-the-password"}
    assert client.post("/login", json=wrong).status_code == 401
    failed = [row for row in audit.rows if row["action"] == "login_failed"]
    assert [(r["actor"], r["tenant_id"], r["component"]) for r in failed] == [("alice", TENANT_A, "gateway")]
    assert "not-the-password" not in str(audit.rows)
    nobody = {
        "username": "nobody",
        "password": "x",
    }  # no tenant to write under: refused, not audited, not a 500
    assert client.post("/login", json=nobody).status_code == 401
    assert len([r for r in audit.rows if r["action"] == "login_failed"]) == 1


def test_a_wrong_password_is_a_401_for_every_user_name_even_when_its_audit_event_cannot_be_written():
    class DownAudit(Audit):
        def factory(self, component, tenant_id):
            raise ConnectionError("audit store down")

    app = create_app(
        SETTINGS,
        user_store_factory=Users,
        search_store_factory=lambda tenant_id: SearchStore(),
        audit_factory=DownAudit().factory,
    )
    client = TestClient(app)
    for user in ("alice", "mallory", "nobody"):  # known, a tenant ID that is not UUID v7, unknown
        assert client.post("/login", json={"username": user, "password": "wrong"}).status_code == 401
    client, audit, _ = make_client()  # the audit store up: a bad tenant ID is a 401 here too, and not audited
    assert client.post("/login", json={"username": "mallory", "password": "wrong"}).status_code == 401
    assert audit.rows == []


def test_logout_audits_clears_the_cookie_and_refuses_the_old_session():
    client, audit, _ = make_client()
    assert login(client, "alice").status_code == 200
    token = client.cookies.get("ctx_session")
    assert client.post("/logout").status_code == 200
    assert [r["tenant_id"] for r in audit.rows if r["action"] == "logout"] == [TENANT_A]
    assert client.post("/query", json={"question": "q"}).status_code == 401  # the cookie is gone
    client.cookies.set("ctx_session", token)  # a copy of it, kept by someone else
    assert client.post("/query", json={"question": "q"}).status_code == 401
    client.cookies.clear()  # the test client would otherwise send both the copy and the new cookie
    assert login(client, "alice").status_code == 200  # a new login is a new session
    assert client.post("/query", json={"question": "q"}).status_code == 200


def test_a_question_with_sensitive_data_raises_a_data_protection_alert_with_counts_only():
    alerts = Alerts()
    client, _, _ = make_client(alerts=alerts)
    login(client, "alice")
    client.post("/query", json={"question": "who owns billing?"})
    assert alerts.calls == []  # nothing redacted, nothing to tell anyone
    client.post("/query", json={"question": "pay with 4111 1111 1111 1111"})
    assert alerts.calls == [(TENANT_A, "question", {"card_number": 1})]


def test_a_failing_alert_sink_refuses_the_question():
    class Down:
        def factory(self, tenant_id):
            class Sink:
                def alert(self, trace_id, where, counts):
                    raise ConnectionError("alerts down")

            return Sink()

    client, audit, _ = make_client(alerts=Down())
    login(client, "alice")
    assert client.post("/query", json={"question": "pay with 4111 1111 1111 1111"}).status_code == 503
    refused = [row for row in audit.rows if row["action"] == "refused"]
    assert [row["reason"] for row in refused] == ["service error"]
    assert (
        client.post("/query", json={"question": "who owns billing?"}).status_code == 200
    )  # nothing redacted


def test_no_session_secret_means_no_app():
    with pytest.raises(RuntimeError):
        make_client(dataclasses.replace(SETTINGS, session_secret=""))


def test_requests_without_a_valid_session_are_refused_and_nothing_is_opened():
    client, audit, tenants = make_client()
    assert client.post("/query", json={"question": "q"}).status_code == 401
    client.cookies.set("ctx_session", "tampered")
    assert client.post("/query", json={"question": "q"}).status_code == 401
    assert login(client, "alice").status_code == 200
    client.cookies.clear()
    client.cookies.set("ctx_session", "tampered")
    assert client.post("/query", json={"question": "q"}).status_code == 401
    assert tenants == []
    assert (
        login(client, "alice").status_code == 200
        and client.post("/login", json={"username": "alice", "password": "wrong"}).status_code == 401
    )
    assert client.post("/login", json={"username": "nobody", "password": "pw"}).status_code == 401


def test_a_tenant_that_is_not_uuid_v7_fails_closed_at_login():
    client, audit, tenants = make_client()
    with pytest.raises(ValueError):
        login(client, "mallory")
    assert audit.rows == []


def test_an_expired_session_is_refused_even_when_the_cookie_is_still_sent(monkeypatch):
    import time

    from gateway.api import SESSION_MAX_AGE_SECONDS
    from itsdangerous import URLSafeTimedSerializer

    client, _, tenants = make_client()
    signer = URLSafeTimedSerializer(SETTINGS.session_secret, salt="session")
    payload = {
        "tenant_id": TENANT_A,
        "id": "user-a",
        "username": "alice",
        "principals": ["team-a"],
    }
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now - 2 * SESSION_MAX_AGE_SECONDS)
    old = signer.dumps(payload)
    monkeypatch.undo()
    client.cookies.set("ctx_session", old)
    assert (
        client.post("/query", json={"question": "q"}).status_code == 401 and tenants == []
    )  # nothing was opened
    client.cookies.set("ctx_session", signer.dumps(payload))
    assert client.post("/query", json={"question": "q"}).status_code == 200


def test_the_session_cookie_is_http_only_strict_limited_in_time_and_secure_by_default():
    client, _, _ = make_client(dataclasses.replace(SETTINGS, cookie_secure=True))
    header = login(client, "alice").headers["set-cookie"].lower()
    assert (
        "httponly" in header
        and "samesite=strict" in header
        and "secure" in header
        and "max-age=3600" in header
    )


def test_repeated_wrong_passwords_lock_that_user_and_address_for_a_while_and_a_success_resets_the_count(
    monkeypatch,
):
    import time

    client, _, _ = make_client()
    wrong = {"username": "alice", "password": "nope"}
    for _ in range(4):
        assert client.post("/login", json=wrong).status_code == 401
    assert login(client, "alice").status_code == 200  # a success clears the count
    for _ in range(5):
        assert client.post("/login", json=wrong).status_code == 401
    assert client.post("/login", json=wrong).status_code == 429
    assert login(client, "alice").status_code == 429  # locked, even with the right password
    assert login(client, "bob").status_code == 200  # another user is not affected
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 1000)  # after the window
    assert login(client, "alice").status_code == 200


def test_an_unknown_user_costs_the_same_password_check_as_a_known_one(monkeypatch):
    calls = []
    original = PasswordHasher.verify
    monkeypatch.setattr(PasswordHasher, "verify", lambda self, *a: calls.append(a) or original(self, *a))
    client, _, _ = make_client()
    calls.clear()
    assert client.post("/login", json={"username": "nobody", "password": "pw"}).status_code == 401
    assert len(calls) == 1  # verified against a dummy hash, so the answer does not come back faster


def test_a_question_over_the_length_limit_is_rejected_before_anything_runs(monkeypatch):
    import gateway.api as gateway_api

    called = []
    monkeypatch.setattr(gateway_api.engine, "answer_question", lambda *a, **k: called.append(1))
    client, _, _ = make_client()
    login(client, "alice")
    assert (
        client.post("/query", json={"question": "x" * (gateway_api.MAX_QUESTION_CHARS + 1)}).status_code
        == 422
    )
    assert client.post("/login", json={"username": "alice", "password": "p" * 1001}).status_code == 422
    assert called == []


def test_a_failed_search_or_model_service_is_a_503_not_a_refusal(monkeypatch):
    import gateway.api as gateway_api
    from context_engine.service import Answer

    monkeypatch.setattr(
        gateway_api.engine,
        "answer_question",
        lambda *a, **k: Answer(
            trace_id="t-1",
            answer=[],
            refused=True,
            partially_supported=False,
            unsupported=[],
            sources=[],
            failed=True,
        ),
    )
    client, _, _ = make_client()
    login(client, "alice")
    response = client.post("/query", json={"question": "q"})
    assert response.status_code == 503 and "t-1" in response.json()["detail"]


def test_one_embedder_per_profile_is_reused_across_questions():
    from gateway.api import engine_deps

    deps = engine_deps(
        dataclasses.replace(SETTINGS, embedding_provider="voyage", voyage_api_key="k"),
        lambda tenant: None,
        Audit().factory,
    )
    assert deps.embedder_for(deps.active_profile) is deps.embedder_for(
        deps.active_profile
    )  # one HTTP client, not one per question


def test_settings_have_no_model_default_for_bedrock_and_fail_at_start_without_one(
    monkeypatch,
):
    from gateway.api import engine_deps
    from gateway.settings import load_settings

    for name in ("USEP_LLM_MODEL", "USEP_LLM_JUDGE_MODEL", "USEP_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USEP_LLM_PROVIDER", "anthropic")
    assert load_settings().llm_model == "claude-sonnet-5-5" and load_settings().cookie_secure is True
    monkeypatch.setenv("USEP_LLM_PROVIDER", "bedrock")
    settings = load_settings()
    assert settings.llm_model == "" and settings.llm_judge_model == ""
    with pytest.raises(ValueError, match="Bedrock model ID"):
        engine_deps(settings, lambda tenant: None, Audit().factory)
    monkeypatch.setenv("USEP_COOKIE_SECURE", "false")
    assert load_settings().cookie_secure is False


def test_query_filters_are_validated_and_passed_to_the_engine(monkeypatch):
    import gateway.api as gateway_api
    from context_engine.service import Answer

    from usep.search_filter import build_filter

    seen = {}

    def fake_answer(question, requester, principals, tenant_id, deps, flt=None):
        seen["flt"] = flt
        return Answer(
            trace_id="t",
            answer=[],
            refused=True,
            partially_supported=False,
            unsupported=[],
            sources=[],
        )

    monkeypatch.setattr(gateway_api.engine, "answer_question", fake_answer)
    client, _, _ = make_client()
    login(client, "alice")
    body = {
        "question": "q",
        "sources": ["git", "jira"],
        "repos": ["https://h/g/r.git"],
        "stories": ["PAY-1"],
    }
    assert client.post("/query", json=body).status_code == 200
    assert seen["flt"] == build_filter(sources=["gitlab", "jira"], repos=["g/r"], stories=["PAY-1"])
    assert client.post("/query", json={"question": "q"}).status_code == 200
    assert seen["flt"].is_empty()  # nothing sent: no restriction


def test_unknown_or_malformed_filter_values_are_rejected_not_ignored(monkeypatch):
    import gateway.api as gateway_api

    called = []
    monkeypatch.setattr(gateway_api.engine, "answer_question", lambda *a, **k: called.append(1))
    client, _, _ = make_client()
    login(client, "alice")
    for body in (
        {"question": "q", "sources": ["sharepoint"]},
        {"question": "q", "stories": ["pay-1"]},
        {"question": "q", "repos": ["a b"]},
        {"question": "q", "stories": [f"PAY-{i}" for i in range(21)]},
        {"question": "q", "repos": ["x" * 400]},
    ):
        response = client.post("/query", json=body)
        assert response.status_code == 422, body
    assert (
        client.post("/query", json={"question": "q", "sources": "jira"}).status_code == 422
    )  # a string, not a list
    assert called == []  # a rejected request never reaches the engine


def test_the_response_says_how_many_matches_were_withheld_from_the_model(monkeypatch):
    import gateway.api as gateway_api
    from context_engine.service import Answer

    monkeypatch.setattr(
        gateway_api.engine,
        "answer_question",
        lambda *a, **k: Answer(
            trace_id="t",
            answer=[],
            refused=True,
            partially_supported=False,
            unsupported=[],
            sources=[],
            withheld=2,
        ),
    )
    client, _, _ = make_client()
    login(client, "alice")
    body = client.post("/query", json={"question": "q"}).json()
    assert body["withheld"] == 2 and body["refused"] is True


def test_a_flood_of_new_user_names_does_not_unlock_a_locked_user(monkeypatch):
    import gateway.api

    monkeypatch.setattr(gateway.api, "MAX_TRACKED_LOGINS", 3)
    client, _, _ = make_client()
    for _ in range(5):
        client.post("/login", json={"username": "alice", "password": "nope"})
    for name in ("x1", "x2", "x3", "x4", "x5"):  # the table fills up and must make room
        client.post("/login", json={"username": name, "password": "nope"})
    assert login(client, "alice").status_code == 429


def test_questions_are_embedded_with_the_configured_model_and_size():
    from gateway.api import engine_deps

    deps = engine_deps(
        dataclasses.replace(
            SETTINGS,
            embedding_provider="openai",
            openai_api_key="k",
            default_embedding_model="text-embedding-3-small",
            embedding_dimension=512,
        ),
        lambda tenant: None,
        Audit().factory,
    )
    profile = deps.active_profile
    assert (profile.provider, profile.model, profile.dimension) == (
        "openai",
        "text-embedding-3-small",
        512,
    )
    assert type(deps.embedder_for(profile)).__name__ == "OpenAIEmbedder"


def test_wrong_passwords_sent_at_the_same_time_get_a_bounded_number_of_checks():
    from concurrent.futures import ThreadPoolExecutor

    from gateway.api import LOGIN_MAX_FAILURES, LOGIN_MAX_IN_FLIGHT

    app = make_client()[0].app
    wrong = {"username": "alice", "password": "nope"}

    def attempt(_):
        with TestClient(app) as own:  # one client per thread
            return own.post("/login", json=wrong).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = list(pool.map(attempt, range(20)))
    checked = codes.count(401)
    # A new check is admitted while failures are below the cap and fewer than LOGIN_MAX_IN_FLIGHT are running, and each
    # finished check frees a slot: at most LOGIN_MAX_IN_FLIGHT, plus one per failure that lands before the cap is reached.
    assert LOGIN_MAX_FAILURES <= checked <= LOGIN_MAX_IN_FLIGHT + LOGIN_MAX_FAILURES - 1  # not 20
    assert codes.count(429) == 20 - checked


def test_the_app_does_not_start_without_the_selected_embedding_providers_key():
    for provider in ("openai", "voyage"):
        with pytest.raises(RuntimeError, match="API_KEY"):
            make_client(dataclasses.replace(SETTINGS, embedding_provider=provider))
    make_client(
        dataclasses.replace(SETTINGS, embedding_provider="openai", openai_api_key="k")
    )  # with the key it starts


def test_attempts_that_fail_on_the_user_store_do_not_lock_the_user_out():
    down = {"on": True}

    def users():
        if down["on"]:
            raise ConnectionError("user store down")
        return Users()

    app = create_app(
        SETTINGS,
        user_store_factory=users,
        search_store_factory=lambda tenant: SearchStore(),
        audit_factory=Audit().factory,
    )
    client = TestClient(app, raise_server_exceptions=False)
    for _ in range(6):
        assert login(client, "alice").status_code == 500
    down["on"] = False
    assert login(client, "alice").status_code == 200  # the outage did not count against alice
