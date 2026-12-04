"""A Refetch reads from the connector's cursor, so it returns only what changed. It must add that to the saved
results, not replace them: replacing would shrink the graph to the last few changes."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

from common.source_document import SourceType
from common.sync_models import SyncResult, SyncStatus
from config import Settings
from console_api.documents import merge_documents
from console_api.graph import build_graph
from console_api.models import Configuration, ConnectorSummary
from console_api.processor import ConfigProcessor
from console_api.secrets_store import Credentials, SecretStore
from console_api.store import ConfigurationStore
from jira.models import JiraDocument

TENANT = str(uuid.uuid4())


def _issue(key: str, summary: str = "s") -> JiraDocument:
    return JiraDocument(
        source=SourceType.JIRA, source_type="issue", source_object_id=key, source_url=f"https://x/browse/{key}",
        retrieved_at=datetime.now(UTC), raw_payload={"key": key}, title=summary,
        issue_key=key, summary=summary, status="Open",
    )


def test_merge_swaps_a_changed_object_keeps_the_rest_and_adds_new_ones() -> None:
    merged = merge_documents([_issue("A", "old"), _issue("B")], [_issue("A", "new"), _issue("C")])

    assert [(d.source_object_id, d.title) for d in merged] == [("A", "new"), ("B", "s"), ("C", "s")]


class _Connector:
    scopes = ["PAY"]


class _Client:
    async def aclose(self) -> None:
        return None


class _Audit:
    async def record(self, event) -> None:
        return None


class _Service:
    """What a later read returns: only what changed."""

    def __init__(self, changed: list[JiraDocument]) -> None:
        self.changed = changed
        self.reads = 0

    async def refresh_scopes(self) -> dict:
        return {}

    async def sync_source(self, key: str, executed_by=None) -> SyncResult:
        self.reads += 1
        now = datetime.now(UTC)
        return SyncResult(source=SourceType.JIRA, status=SyncStatus.SUCCESS, started_at=now, finished_at=now, documents=self.changed)


def _processor(tmp_path, monkeypatch, service: _Service) -> tuple[ConfigProcessor, ConfigurationStore]:
    monkeypatch.setattr("console_api.processor.build_connector", lambda key, **kw: (_Connector(), _Client()))
    monkeypatch.setattr("console_api.processor.server_credentials", lambda settings, key: Credentials("a@b.c", "tok"))
    settings = Settings(tenant_id=uuid.uuid4(), dev_kek_b64="x", output_dir=str(tmp_path), json_sink_enabled=False)
    store = ConfigurationStore(str(tmp_path))
    return ConfigProcessor(settings, store, _Audit(), SecretStore(), lambda connectors, **kw: service), store


def _ready_config(store: ConfigurationStore, saved: list[JiraDocument] | None) -> Configuration:
    config = Configuration(
        id=str(uuid.uuid4()), tenant_id=TENANT, name="Payments", status="ready", created_at="2026-01-01T00:00:00Z", created_by="admin",
        connectors={"jira": ConnectorSummary(enabled=True, base_url="https://x.atlassian.net", targets=["PAY"], credentials="server")},
    )
    store.save(config)
    if saved is not None:
        store.save_documents(config.id, "jira", saved)
        store.save_graph(build_graph(config.id, saved))
    return config


async def test_a_refetch_adds_what_changed_to_what_was_saved_and_keeps_the_graph_whole(tmp_path, monkeypatch) -> None:
    service = _Service([_issue("A", "edited"), _issue("C")])
    processor, store = _processor(tmp_path, monkeypatch, service)
    config = _ready_config(store, [_issue("A", "old"), _issue("B")])

    await processor.refetch(config, "jira", "tester")

    saved = store.load_documents(config.id, "jira")
    assert [(d.source_object_id, d.title) for d in saved] == [("A", "edited"), ("B", "s"), ("C", "s")]
    assert {n.id for n in store.get_graph(config.id).nodes} >= {"jira:A", "jira:B", "jira:C"}
    assert config.status == "ready" and config.status_detail is None
    assert config.sources[0].documents_count == 3  # what the connector now holds, not only what changed


async def test_the_first_read_time_is_kept_and_the_last_one_moves_with_each_read(tmp_path, monkeypatch) -> None:
    service = _Service([_issue("A")])
    processor, store = _processor(tmp_path, monkeypatch, service)
    config = _ready_config(store, None)
    config.status = "submitted"

    await processor.run(config, "tester")  # the first read
    first = config.connectors["jira"]
    assert first.first_read_at and first.first_read_at == first.last_read_at
    first_seen = first.first_read_at

    await asyncio.sleep(0.01)
    await processor.refetch(config, "jira", "tester")  # a later read, by the button or by the schedule

    after = store.get(TENANT, config.id).connectors["jira"]  # what the UI is given
    assert after.first_read_at == first_seen
    assert after.last_read_at > first_seen


async def test_a_refetch_never_invents_a_first_read_time_for_an_older_configuration(tmp_path, monkeypatch) -> None:
    service = _Service([_issue("A")])
    processor, store = _processor(tmp_path, monkeypatch, service)
    config = _ready_config(store, [_issue("A")])  # read before read times were recorded: neither is set

    await processor.refetch(config, "jira", "tester")

    summary = store.get(TENANT, config.id).connectors["jira"]
    assert summary.last_read_at  # the refetch is known
    assert summary.first_read_at is None  # the original read is not, and is not replaced by this one


async def test_a_failed_read_does_not_change_either_time(tmp_path, monkeypatch) -> None:
    service = _Service([_issue("A")])
    processor, store = _processor(tmp_path, monkeypatch, service)
    config = _ready_config(store, [_issue("A")])
    config.connectors["jira"].first_read_at = config.connectors["jira"].last_read_at = "2026-01-01T00:00:00.000Z"

    async def broken(key):
        raise RuntimeError("source down")

    service.sync_source = broken
    await processor.refetch(config, "jira", "tester")

    summary = store.get(TENANT, config.id).connectors["jira"]
    assert (summary.first_read_at, summary.last_read_at) == ("2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z")


async def test_a_refetch_without_saved_results_reads_nothing_and_says_how_to_fix_it(tmp_path, monkeypatch) -> None:
    service = _Service([_issue("A")])
    processor, store = _processor(tmp_path, monkeypatch, service)
    config = _ready_config(store, None)

    await processor.refetch(config, "jira", "tester")

    assert service.reads == 0  # reading would move the cursor past changes with nowhere to put them
    assert config.status == "ready" and "Edit and resubmit" in config.status_detail
