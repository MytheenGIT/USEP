"""Reads a repository tarball (GitHub's ``/tarball``, GitLab's ``archive.tar.gz``) one file at a time, and stages
a download in a temporary folder that is removed when the files have been read.

Each regular file becomes a ``SnapshotFile`` (path and text). A file that is binary, not UTF-8, or larger than the
limit becomes a ``SnapshotSkip`` with the reason, so the caller can record it. Nothing is written to disk here: the
tarball is read as a stream and one file is held in memory at a time.
"""

from __future__ import annotations

import asyncio
import shutil
import tarfile
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True, slots=True)
class SnapshotFile:
    path: str  # repository-relative, for example "src/app.py"
    text: str
    size: int  # bytes as stored in the repository


@dataclass(frozen=True, slots=True)
class SnapshotSkip:
    path: str
    reason: str  # "binary", "not-utf8" or "too-large"


_BINARY_PROBE = 8192


def _relative_path(member_name: str) -> str | None:
    """GitHub puts every file under one top folder (``owner-repo-<sha>/``). Returns the path under it, or None for a
    name that would escape the snapshot."""
    parts = PurePosixPath(member_name).parts[1:]  # drop the top folder
    if not parts or any(part in ("..", "") for part in parts) or PurePosixPath(member_name).is_absolute():
        return None
    return "/".join(parts)


def iter_snapshot(tarball_path: str, max_file_bytes: int) -> Iterator[SnapshotFile | SnapshotSkip]:
    with tarfile.open(tarball_path, "r:gz") as archive:
        for member in archive:
            if not member.isfile():
                continue  # folders, links and devices carry no file content
            path = _relative_path(member.name)
            if path is None:
                continue
            if member.size > max_file_bytes:
                yield SnapshotSkip(path, "too-large")
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            yield classify(path, handle.read())


def classify(path: str, data: bytes) -> SnapshotFile | SnapshotSkip:
    """Text the caller can store, or a skip saying why not (binary or not UTF-8)."""
    if b"\0" in data[:_BINARY_PROBE]:
        return SnapshotSkip(path, "binary")
    try:
        return SnapshotFile(path, data.decode("utf-8"), len(data))
    except UnicodeDecodeError:
        return SnapshotSkip(path, "not-utf8")


@dataclass
class RepoSnapshot:
    cursor: str  # the head commit this snapshot is of; stored once every file is written
    items: AsyncIterator[SnapshotFile | SnapshotSkip]


async def stage_snapshot(
    download: Callable[[Path], Awaitable[None]], head: str, max_file_bytes: int
) -> RepoSnapshot:
    """Downloads the tarball with ``download`` into a fresh temporary folder, and returns the snapshot reading it. The
    folder is removed when the items are exhausted (or the snapshot is abandoned), and at once if the download fails."""
    folder = Path(tempfile.mkdtemp(prefix="usep-snapshot-"))
    tarball = folder / "repo.tar.gz"
    try:
        await download(tarball)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    async def items() -> AsyncIterator[SnapshotFile | SnapshotSkip]:
        try:
            reader = iter_snapshot(str(tarball), max_file_bytes)
            while (item := await asyncio.to_thread(next, reader, None)) is not None:
                yield item
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    return RepoSnapshot(cursor=head, items=items())
