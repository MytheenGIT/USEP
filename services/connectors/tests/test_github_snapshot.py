"""The whole-repository snapshot: the tarball reader, the GitHub tree reader, and the sync step that writes its files outside the documents."""

from __future__ import annotations

import base64
import io
import tarfile

from common.snapshot import RepoSnapshot, SnapshotFile, SnapshotSkip, iter_snapshot
from common.source_document import SourceType
from common.sync_models import SyncStatus
from sync_service import SyncService
from tests.conftest import FakeConnector, RecordingWriter, make_source_document


def _tarball(path, files: dict[str, bytes]) -> str:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            archive.addfile(info, io.BytesIO(data))
    return str(path)


def test_files_are_read_with_the_top_folder_removed(tmp_path) -> None:
    path = _tarball(tmp_path / "r.tar.gz", {"o-r-abc/src/app.py": b"print('hi')\n", "o-r-abc/README.md": b"# r\n"})
    items = list(iter_snapshot(path, max_file_bytes=1024))
    assert sorted((i.path, i.text) for i in items) == [("README.md", "# r\n"), ("src/app.py", "print('hi')\n")]


def test_binary_non_utf8_and_too_large_files_are_skipped_with_a_reason(tmp_path) -> None:
    path = _tarball(
        tmp_path / "r.tar.gz",
        {"o-r-abc/logo.png": b"\x89PNG\0\0\x1a", "o-r-abc/latin.txt": b"caf\xe9", "o-r-abc/big.txt": b"x" * 100, "o-r-abc/ok.txt": b"ok"},
    )
    items = {i.path: i for i in iter_snapshot(path, max_file_bytes=50)}
    assert items["logo.png"] == SnapshotSkip("logo.png", "binary")
    assert items["latin.txt"] == SnapshotSkip("latin.txt", "not-utf8")
    assert items["big.txt"] == SnapshotSkip("big.txt", "too-large")
    assert items["ok.txt"] == SnapshotFile("ok.txt", "ok", 2)


def test_a_name_that_would_leave_the_snapshot_is_ignored(tmp_path) -> None:
    path = _tarball(tmp_path / "r.tar.gz", {"o-r-abc/../escape.txt": b"no", "o-r-abc/a.txt": b"yes"})
    assert [i.path for i in iter_snapshot(path, max_file_bytes=1024)] == ["a.txt"]


class _SnapshotConnector(FakeConnector):
    """A connector with a snapshot: its documents are normal, its files come from ``snapshot``."""

    def __init__(self, source, documents, scopes, files, head: str = "head-1") -> None:
        super().__init__(source, documents, scopes=scopes)
        self.head, self.files, self.snapshot_calls = head, files, []

    async def snapshot(self, scope: str, cursor: str | None):
        self.snapshot_calls.append(cursor)
        if cursor == self.head:
            return None

        async def items():
            for item in self.files:
                yield item

        return RepoSnapshot(cursor=self.head, items=items())


async def test_snapshot_files_go_to_the_writer_not_the_documents(cursor_manager, raw_payload_writer, audit_writer, cursor_store) -> None:
    connector = _SnapshotConnector(SourceType.GITHUB, [make_source_document()], scopes=["o/r"], files=[
        SnapshotFile("src/app.py", "x = 1\n", 6), SnapshotSkip("logo.png", "binary"),
    ])
    service = SyncService(
        connectors={"github": connector},
        cursor_manager=cursor_manager,
        writer_factory=lambda _a, _b, **_kw: raw_payload_writer,
        audit_writer_factory=lambda _a: audit_writer,
    )

    result = await service.sync_source("github")

    assert result.status == SyncStatus.SUCCESS
    assert result.documents_count == 1  # the file is not counted as a document the console keeps
    file_writes = [w for w in raw_payload_writer.calls if w[1] == "src/app.py"]
    assert len(file_writes) == 1 and file_writes[0][2]["content"] == "x = 1\n"
    assert file_writes[0][2]["_usep"]["object_type"] == "file"
    assert await cursor_store.get_cursor("github:o/r#snapshot:live") == "head-1"


async def test_an_unchanged_head_writes_no_files_and_keeps_the_cursor(cursor_manager, raw_payload_writer, audit_writer, cursor_store) -> None:
    await cursor_store.set_cursor("github:o/r#snapshot:live", "head-1")
    connector = _SnapshotConnector(SourceType.GITHUB, [], scopes=["o/r"], files=[SnapshotFile("a.py", "a", 1)])
    service = SyncService(
        connectors={"github": connector},
        cursor_manager=cursor_manager,
        writer_factory=lambda _a, _b, **_kw: raw_payload_writer,
        audit_writer_factory=lambda _a: audit_writer,
    )

    await service.sync_source("github")

    assert connector.snapshot_calls == ["head-1"]
    assert [w for w in raw_payload_writer.calls if w[1] == "a.py"] == []


async def test_a_failed_file_keeps_the_snapshot_cursor_where_it_was(cursor_manager, audit_writer, cursor_store) -> None:
    class Failing(RecordingWriter):
        async def write(self, source, object_id, payload):
            if object_id == "bad.py":
                from usep.ingestion.raw.writer import Outcome, WriteResult
                return WriteResult(Outcome.FAILED, reason="disk full")
            return await super().write(source, object_id, payload)

    writer = Failing()
    connector = _SnapshotConnector(SourceType.GITHUB, [], scopes=["o/r"], files=[SnapshotFile("bad.py", "b", 1)])
    service = SyncService(
        connectors={"github": connector},
        cursor_manager=cursor_manager,
        writer_factory=lambda _a, _b, **_kw: writer,
        audit_writer_factory=lambda _a: audit_writer,
    )

    result = await service.sync_source("github")

    assert result.status != SyncStatus.SUCCESS
    assert await cursor_store.get_cursor("github:o/r#snapshot:live") is None


async def test_the_connector_reads_the_tree_and_blobs_through_the_api_once_per_new_head(tmp_path) -> None:
    import base64

    import httpx
    from github.client import GitHubClient
    from github.connector import GitHubConnector

    tree = [
        {"path": "app.py", "type": "blob", "mode": "100644", "size": 9, "sha": "b-app"},
        {"path": "big.bin", "type": "blob", "mode": "100644", "size": 5000, "sha": "b-big"},
        {"path": "link", "type": "blob", "mode": "120000", "size": 3, "sha": "b-link"},
        {"path": "src", "type": "tree", "mode": "040000", "sha": "t-src"},
    ]
    blobs = {"b-app": base64.b64encode(b"print(1)\n").decode() + "\n"}  # GitHub wraps base64 in newlines
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/o/r":
            return httpx.Response(200, json={"full_name": "o/r", "default_branch": "main"})
        if path == "/repos/o/r/commits/main":
            return httpx.Response(200, json={"sha": "head2"})
        if path == "/repos/o/r/git/trees/head2":
            return httpx.Response(200, json={"truncated": False, "tree": tree})
        if path.startswith("/repos/o/r/git/blobs/"):
            sha = path.rsplit("/", 1)[1]
            fetched.append(sha)
            return httpx.Response(200, json={"content": blobs[sha], "encoding": "base64"})
        return httpx.Response(404)

    client = GitHubClient("https://api.github.test", "tok", transport=httpx.MockTransport(handler))
    connector = GitHubConnector(client, repositories=["o/r"], snapshot_max_file_bytes=1024)

    snapshot = await connector.snapshot("o/r", cursor="head1")
    assert snapshot is not None and snapshot.cursor == "head2"
    items = [item async for item in snapshot.items]
    by_path = {item.path: item for item in items}
    assert sorted(by_path) == ["app.py", "big.bin"]
    assert isinstance(by_path["big.bin"], SnapshotSkip) and by_path["big.bin"].reason == "too-large"
    assert fetched == ["b-app"]  # the oversized file, the symlink and the folder are never fetched
    assert await connector.snapshot("o/r", cursor="head2") is None  # unchanged head: nothing read
    assert fetched == ["b-app"]


async def test_a_gitlab_project_snapshot_downloads_the_archive_once_per_new_head(tmp_path) -> None:
    import httpx
    from gitlab.client import GitLabClient
    from gitlab.connector import GitLabConnector

    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        payload = b"def main():\n    return 1\n"
        info = tarfile.TarInfo("proj-head2-abc/src/main.py")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    tarball = data.getvalue()
    archive_requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().split("?")[0]  # keep the %2F of "grp/proj" as sent
        if path == "/api/v4/projects/grp%2Fproj":
            return httpx.Response(200, json={"id": 42, "default_branch": "main"})
        if path == "/api/v4/projects/42/repository/branches/main":
            return httpx.Response(200, json={"commit": {"id": "head2"}})
        if path == "/api/v4/projects/42/repository/archive.tar.gz":
            archive_requests.append(request.url.params["sha"])
            return httpx.Response(302, headers={"Location": "https://files.example/proj.tar.gz"})
        if request.url.host == "files.example":
            assert "private-token" not in request.headers  # the token is not sent to the download host
            return httpx.Response(200, content=tarball)
        return httpx.Response(404)

    client = GitLabClient("https://gitlab.test", "tok", transport=httpx.MockTransport(handler))
    connector = GitLabConnector(client, project_ids=["grp/proj"], snapshot_max_file_bytes=1024)

    snapshot = await connector.snapshot("grp/proj", cursor="head1")
    assert snapshot is not None and snapshot.cursor == "head2"
    assert [item.path async for item in snapshot.items] == ["src/main.py"]
    assert await connector.snapshot("grp/proj", cursor="head2") is None
    assert archive_requests == ["head2"]


async def test_a_pull_request_file_carries_its_whole_text_and_says_why_it_has_none() -> None:
    import httpx
    from github.client import GitHubClient
    from github.connector import GitHubConnector

    blobs = {"b-src": b"def f():\n    return 1\n", "b-bin": b"\x00\x01binary"}

    def handler(request: httpx.Request) -> httpx.Response:
        sha = request.url.path.rsplit("/", 1)[1]
        if sha == "b-broken":
            return httpx.Response(403, json={"message": "too large"})
        return httpx.Response(200, json={"content": base64.b64encode(blobs[sha]).decode(), "encoding": "base64"})

    client = GitHubClient("https://api.github.test", "tok", transport=httpx.MockTransport(handler))
    connector = GitHubConnector(client, repositories=["o/r"])
    files = [
        {"filename": "src/app.py", "status": "modified", "patch": "@@ diff", "sha": "b-src"},
        {"filename": "img.png", "status": "added", "patch": "", "sha": "b-bin"},
        {"filename": "gone.py", "status": "removed", "patch": "", "sha": "b-gone"},
        {"filename": "huge.py", "status": "added", "patch": "", "sha": "b-broken"},
    ]
    out = {f["filename"]: f for f in await connector._file_contents("o/r", files)}

    assert out["src/app.py"]["content"] == "def f():\n    return 1\n"
    assert out["src/app.py"]["patch"] == "@@ diff"  # the diff stays next to the full text
    assert out["img.png"]["content_skipped"] == "binary" and "content" not in out["img.png"]
    assert out["gone.py"]["content_skipped"] == "removed"
    assert out["huge.py"]["content_skipped"].startswith("HTTPStatusError")



class _Cache:
    """A blob cache kept in a dict, as the console's on-disk one behaves."""

    def __init__(self, items: dict | None = None) -> None:
        self.items = dict(items or {})

    async def get(self, blob_sha):
        return self.items.get(blob_sha)

    async def put(self, blob_sha, record):
        self.items[blob_sha] = record


async def test_a_blob_read_once_is_not_asked_for_again() -> None:
    import httpx
    from github.client import GitHubClient
    from github.connector import GitHubConnector

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json={"content": base64.b64encode(b"x = 1\n").decode(), "encoding": "base64"})

    client = GitHubClient("https://api.github.test", "tok", transport=httpx.MockTransport(handler))
    file = {"filename": "a.py", "status": "added", "patch": "", "sha": "b-a"}

    cache = _Cache()
    connector = GitHubConnector(client, repositories=["o/r"], blob_cache=cache)
    first = await connector._one_file_content("o/r", file)
    second = await connector._one_file_content("o/r", file)
    assert first["content"] == second["content"] == "x = 1\n"
    assert calls == ["b-a"]  # the second file with this blob id came from the cache

    later = GitHubConnector(client, repositories=["o/r"], blob_cache=_Cache({"b-a": {"content": "old"}}))
    assert (await later._one_file_content("o/r", file))["content"] == "old"
    assert calls == ["b-a"]  # an earlier read supplied it: no call at all


async def test_a_failed_read_is_not_kept_so_a_later_run_retries_it() -> None:
    import httpx
    from github.client import GitHubClient
    from github.connector import GitHubConnector

    answers = [httpx.Response(403, json={"message": "busy"}), httpx.Response(200, json={"content": base64.b64encode(b"ok\n").decode(), "encoding": "base64"})]

    def handler(request: httpx.Request) -> httpx.Response:
        return answers.pop(0)

    client = GitHubClient("https://api.github.test", "tok", transport=httpx.MockTransport(handler))
    cache = _Cache()
    connector = GitHubConnector(client, repositories=["o/r"], blob_cache=cache)
    file = {"filename": "a.py", "status": "added", "patch": "", "sha": "b-x"}

    failed = await connector._one_file_content("o/r", file)
    assert failed["content_skipped"].startswith("HTTPStatusError")
    assert cache.items == {}  # the failure is not saved

    retried = await connector._one_file_content("o/r", file)
    assert retried["content"] == "ok\n"
    assert cache.items == {"b-x": {"content": "ok\n"}}
