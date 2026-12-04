from console_api.auth import LoginThrottle, SessionStore


def test_expired_sessions_are_removed_when_new_ones_are_made(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("console_api.auth.time.monotonic", lambda: clock[0])
    store = SessionStore(ttl_seconds=60)
    old = store.create("admin", "admin")
    clock[0] += 120  # the old session has expired, and nobody asked for it again
    store.create("admin", "admin")
    assert old.token not in store._sessions


def test_a_client_with_no_recent_failure_is_forgotten(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("console_api.auth.time.monotonic", lambda: clock[0])
    throttle = LoginThrottle(max_failures=3, window_seconds=300)
    for _ in range(3):
        throttle.fail("203.0.113.7|admin")
    clock[0] += 301  # its failures are all out of the window
    throttle.fail("198.51.100.2|admin")
    assert "203.0.113.7|admin" not in throttle._failures


def test_the_throttle_still_blocks_after_the_limit() -> None:
    import pytest

    from console_api.errors import ConsoleError

    throttle = LoginThrottle(max_failures=3, window_seconds=300)
    for _ in range(3):
        throttle.fail("203.0.113.7|admin")
    with pytest.raises(ConsoleError) as blocked:
        throttle.check("203.0.113.7|admin")
    assert blocked.value.status == 429
