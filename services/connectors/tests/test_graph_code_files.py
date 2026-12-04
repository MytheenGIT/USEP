"""The graph keeps the diff of each changed file and a pointer to its text, never the text itself."""

from __future__ import annotations

from datetime import UTC, datetime

from common.source_document import SourceType
from console_api.graph import build_graph
from console_api.store import ConfigurationStore
from github.models import GitHubCommit, GitHubDocument, GitHubFile

CONFIG_ID = "01a23f21-ba03-771a-8689-8abc48a1ad20"


def _pull_request() -> GitHubDocument:
    return GitHubDocument(
        source=SourceType.GITHUB, source_type="pull_request", source_object_id="o/r#1",
        source_url="https://github.com/o/r/pull/1", retrieved_at=datetime.now(UTC), raw_payload={},
        repository="o/r", pr_number="1", state="open", title="Add a file",
        commits=[GitHubCommit(sha="c0ffee1", author="ann", message="first", url="https://github.com/o/r/commit/c0ffee1", raw={})],
        files=[
            GitHubFile(filename="a.py", status="added", additions=1, patch="@@ +x", blob_sha="abc1234", content="print(1)\n"),
            GitHubFile(filename="big.bin", status="added", patch="", blob_sha="def5678", content_skipped="binary"),
        ],
    )


def test_a_changed_file_is_a_node_with_its_diff_and_a_pointer_not_its_text() -> None:
    graph = build_graph(CONFIG_ID, [_pull_request()])

    node = next(n for n in graph.nodes if n.id == "github:o/r#1#file:a.py")
    assert node.concept == "CodeFile"
    assert node.properties["blob_sha"] == "abc1234"
    assert node.properties["has_content"] is True
    assert node.properties["patch"] == "@@ +x"
    assert "content" not in node.properties  # the text stays in the stored file, not in the graph

    skipped = next(n for n in graph.nodes if n.id == "github:o/r#1#file:big.bin")
    assert skipped.properties["has_content"] is False and skipped.properties["content_skipped"] == "binary"

    assert any(e.source == "github:o/r#1" and e.target == node.id and e.relation == "changes" for e in graph.edges)


def test_the_pull_request_keeps_its_commits_in_the_graph() -> None:
    pr = next(n for n in build_graph(CONFIG_ID, [_pull_request()]).nodes if n.id == "github:o/r#1")
    assert pr.properties["commits"][0]["message"] == "first"


def test_a_stored_file_is_saved_once_and_read_back_and_a_bad_id_is_refused(tmp_path) -> None:
    store = ConfigurationStore(str(tmp_path))
    store.save_blob(CONFIG_ID, "abc1234", {"content": "print(1)\n"})

    assert store.load_blob(CONFIG_ID, "abc1234") == {"content": "print(1)\n"}
    assert store.load_blob(CONFIG_ID, "fff0000") is None
    try:
        store.load_blob(CONFIG_ID, "../../etc/passwd")
    except KeyError:
        pass
    else:
        raise AssertionError("a path-like id must be refused")
