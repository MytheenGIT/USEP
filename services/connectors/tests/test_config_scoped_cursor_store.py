from db.ports_sql import ConfigScopedCursorStore


class _FakeInnerStore:
    """A bare `CursorStorePort`: one shared dict, as `SqlCursorStore` would be for one tenant."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get_cursor(self, source: str) -> str | None:
        return self.values.get(source)

    async def set_cursor(self, source: str, cursor: str) -> None:
        self.values[source] = cursor


async def test_two_configurations_reading_the_same_scope_do_not_share_a_cursor():
    inner = _FakeInnerStore()
    config_a = ConfigScopedCursorStore(inner, "config-a")
    config_b = ConfigScopedCursorStore(inner, "config-b")

    await config_a.set_cursor("jira:project = PAY:live", "2026-01-01T00:00:00+00:00")

    assert await config_a.get_cursor("jira:project = PAY:live") == "2026-01-01T00:00:00+00:00"
    assert await config_b.get_cursor("jira:project = PAY:live") is None  # a different configuration: full read


async def test_the_same_configuration_reuses_its_own_cursor_on_a_later_refetch():
    inner = _FakeInnerStore()
    first_call = ConfigScopedCursorStore(inner, "config-a")  # a fresh instance, as every call builds a new one
    await first_call.set_cursor("jira:project = PAY:live", "2026-01-01T00:00:00+00:00")

    second_call = ConfigScopedCursorStore(inner, "config-a")  # the next press of Refetch
    assert await second_call.get_cursor("jira:project = PAY:live") == "2026-01-01T00:00:00+00:00"
