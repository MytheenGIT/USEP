"""Connector for Azure DevOps: work items (with comments and attachments), pull requests (with their threads),
repositories, and optionally every text file of each repository's default branch."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from common.binary_store import BinaryStore
from common.client_base import PayloadTooLarge, error_detail
from common.connector_base import ObjectError, ScopeFetch, SourceCheck
from common.file_snapshot import decode_text
from common.source_document import SourceDocument, SourceType

from .client import AdoClient
from .models import AdoPullRequest, AdoRepository, AdoWorkItem

# The work items batch-get endpoint accepts at most this many ids per call.
_WORK_ITEM_BATCH = 200
_CONCURRENCY = 4


class AdoConnector:
    def __init__(
        self,
        client: AdoClient,
        base_url: str,
        project_names: list[str],
        page_size: int = 100,
        binary_store: BinaryStore | None = None,
        download_attachments: bool = True,
        attachment_max_bytes: int = 1_073_741_824,
        snapshot_enabled: bool = False,
        snapshot_max_file_bytes: int = 1_073_741_824,
    ) -> None:
        self.client = client
        self.base_url = base_url
        self._projects = project_names
        self.page_size = page_size
        self._binary_store = binary_store
        self._download_attachments = download_attachments
        self._attachment_max = attachment_max_bytes
        self._snapshot_enabled = snapshot_enabled
        self._snapshot_max = snapshot_max_file_bytes

    @property
    def scopes(self) -> list[str]:
        return self._projects

    async def check(self) -> SourceCheck:
        try:
            projects = await self.client.list_projects()
            project_names = {p["name"] for p in projects}
            missing = [p for p in self._projects if p not in project_names]
            if missing:
                return SourceCheck(ok=False, detail=f"Projects not found: {', '.join(missing)}")
            return SourceCheck(ok=True, detail=f"Found {len(self._projects)} project(s)")
        except Exception as exc:
            return SourceCheck(ok=False, detail=str(exc))

    async def refresh_scopes(self) -> None:
        """ADO scopes are project names and are static; nothing to refresh."""
        pass

    async def _attachments(self, scope: str, item_id: Any, relations: list[dict[str, Any]], errors: list[ObjectError]) -> list[dict[str, Any]]:
        """Metadata of each attached file, and the file itself when it is downloaded into the binary store."""
        out: list[dict[str, Any]] = []
        for rel in relations:
            if rel.get("rel") != "AttachedFile":
                continue
            attrs = rel.get("attributes") or {}
            meta: dict[str, Any] = {"url": rel.get("url", ""), "name": attrs.get("name", ""), "size": attrs.get("resourceSize")}
            if not self._download_attachments or self._binary_store is None or not meta["url"]:
                meta["skipped_reason"] = "disabled"
            elif meta["size"] is not None and int(meta["size"]) > self._attachment_max:
                meta["skipped_reason"] = "Q-SIZE"
            else:
                key = f"ado/{scope}/{item_id}/{meta['url'].rsplit('/', 1)[-1].split('?')[0]}/{meta['name']}"
                try:
                    existing = self._binary_store.exists(key)
                    if existing:
                        meta["stored_ref"] = existing
                    else:
                        data = await self.client.download_attachment(meta["url"], self._attachment_max)
                        meta["stored_ref"], meta["content_hash"] = self._binary_store.put(key, data)
                except PayloadTooLarge:
                    meta["skipped_reason"] = "Q-SIZE"
                except Exception as exc:  # noqa: BLE001 -- one file must not fail the work item
                    meta["skipped_reason"] = "download_failed"
                    errors.append(ObjectError(scope=scope, object_id=f"{item_id}/attachment/{meta['name']}", error=error_detail(exc)))
            out.append(meta)
        return out

    async def _work_item_document(self, scope: str, item: dict[str, Any], errors: list[ObjectError]) -> AdoWorkItem:
        item_id = item.get("id")
        fields = item.get("fields", {})
        try:
            comments = await self.client.list_work_item_comments(scope, item_id)
        except Exception as exc:  # noqa: BLE001 -- the work item itself still counts
            comments = []
            errors.append(ObjectError(scope=scope, object_id=f"{item_id}#comments", error=error_detail(exc)))
        attachments = await self._attachments(scope, item_id, item.get("relations") or [], errors)
        return AdoWorkItem(
            source=SourceType.ADO,
            source_type="work_item",
            source_object_id=str(item_id),
            source_url=f"{self.base_url}/{scope}/_workitems/edit/{item_id}",
            retrieved_at=datetime.now(UTC),
            raw_payload={**item, "comments_all": comments, "attachments": attachments},
            scope=scope,
            source_version=fields.get("System.ChangedDate", ""),
            acl={"project": scope},
            title=fields.get("System.Title", f"Work item {item_id}"),
            content=fields.get("System.Description", "") or "",
        )

    async def _snapshot(self, scope: str, repo: dict[str, Any], errors: list[ObjectError]) -> list[SourceDocument]:
        """Every text file of the repository's default branch. Binary files and files over the size limit are skipped.

        Snapshot files have no ``source_version``, so they never move a cursor.
        """
        repo_id, repo_name = str(repo["id"]), repo.get("name", str(repo["id"]))
        branch = (repo.get("defaultBranch") or "").removeprefix("refs/heads/")
        if not branch:
            return []
        items = await self.client.list_repo_items(scope, repo_id, branch)
        files = [i for i in items if not i.get("isFolder") and int(i.get("size") or 0) <= self._snapshot_max]
        semaphore = asyncio.Semaphore(_CONCURRENCY)

        async def one(entry: dict[str, Any]) -> SourceDocument | None:
            path = entry["path"].lstrip("/")
            async with semaphore:
                try:
                    data = await self.client.get_repo_file(scope, repo_id, branch, path, self._snapshot_max)
                except PayloadTooLarge:
                    return None
                except Exception as exc:  # noqa: BLE001 -- one file must not fail the snapshot
                    errors.append(ObjectError(scope=scope, object_id=f"{repo_name}:{path}", error=error_detail(exc)))
                    return None
            text = decode_text(data)
            if text is None:
                return None
            return SourceDocument(
                source=SourceType.ADO,
                source_type="repository_file",
                source_object_id=f"{repo_name}:{path}",
                source_url=f"{self.base_url}/{scope}/_git/{repo_name}?path=/{path}&version=GB{branch}",
                retrieved_at=datetime.now(UTC),
                raw_payload={"path": path, "object_id": entry.get("objectId"), "size": len(data), "text": text},
                scope=scope,
                acl={"project": scope},
                title=path,
                content=text,
            )

        results = await asyncio.gather(*(one(f) for f in files))
        return [r for r in results if r is not None]

    # shortcut: every run re-reads every work item, repository and pull request in the project; cursor is accepted
    # but not used for incremental filtering yet. Upgrade if a project's full size makes that too slow.
    async def fetch_scope(self, scope: str, cursor: str | None) -> ScopeFetch:
        documents: list[SourceDocument] = []
        errors: list[ObjectError] = []

        try:
            ids = await self.client.list_work_item_ids(scope)
        except Exception as exc:
            errors.append(ObjectError(scope=scope, object_id="work-items", error=str(exc)))
            ids = []

        for start in range(0, len(ids), _WORK_ITEM_BATCH):
            batch = ids[start : start + _WORK_ITEM_BATCH]
            try:
                items = await self.client.get_work_items_batch(scope, batch)
            except Exception as exc:
                errors.append(ObjectError(scope=scope, object_id=f"work-items[{start}:{start + len(batch)}]", error=str(exc)))
                continue
            for item in items:
                item_id = item.get("id")
                try:
                    documents.append(await self._work_item_document(scope, item, errors))
                except Exception as exc:
                    errors.append(ObjectError(scope=scope, object_id=str(item_id), error=str(exc)))

        try:
            repos = await self.client.list_repositories(scope)
        except Exception as exc:
            errors.append(ObjectError(scope=scope, object_id="repositories", error=str(exc)))
            repos = []

        for repo in repos:
            repo_id = repo.get("id")
            repo_name = repo.get("name", str(repo_id))
            try:
                documents.append(AdoRepository(
                    source=SourceType.ADO,
                    source_type="repository",
                    source_object_id=str(repo_id),
                    source_url=repo.get("webUrl", f"{self.base_url}/{scope}/_git/{repo_name}"),
                    retrieved_at=datetime.now(UTC),
                    raw_payload=repo,
                    scope=scope,
                    source_version=None,  # no change time in the list; a branch or commit id is not a cursor
                    acl={"project": scope},
                    title=repo_name,
                ))
            except Exception as exc:
                errors.append(ObjectError(scope=scope, object_id=f"repo:{repo_id}", error=str(exc)))

            if self._snapshot_enabled:
                try:
                    documents.extend(await self._snapshot(scope, repo, errors))
                except Exception as exc:  # noqa: BLE001 -- the repository list still counts
                    errors.append(ObjectError(scope=scope, object_id=f"repo:{repo_id}#files", error=error_detail(exc)))

            try:
                pulls = await self.client.list_pull_requests(scope, repo_id)
            except Exception as exc:
                errors.append(ObjectError(scope=scope, object_id=f"repo:{repo_id}#pulls", error=str(exc)))
                continue
            for pr in pulls:
                pr_id = pr.get("pullRequestId")
                try:
                    threads = await self.client.list_pr_threads(scope, repo_id, pr_id)
                    documents.append(AdoPullRequest(
                        source=SourceType.ADO,
                        source_type="pull_request",
                        source_object_id=str(pr_id),
                        source_url=f"{self.base_url}/{scope}/_git/{repo_name}/pullrequest/{pr_id}",
                        retrieved_at=datetime.now(UTC),
                        raw_payload={**pr, "threads_all": threads},
                        scope=scope,
                        source_version=None,  # a commit id is not a cursor: ADO re-reads everything each run
                        acl={"project": scope},
                        title=pr.get("title", f"Pull request {pr_id}"),
                        content=pr.get("description", "") or "",
                    ))
                except Exception as exc:
                    errors.append(ObjectError(scope=scope, object_id=f"repo:{repo_id}#pr:{pr_id}", error=str(exc)))

        return ScopeFetch(documents=documents, errors=errors)
