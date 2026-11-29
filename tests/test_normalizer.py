"""The normalizer (P-001): the raw payloads the connectors write, through to chunks."""

import pytest
from pipeline.adapters.beautifulsoup import Bs4Sections
from pipeline.adapters.treesitter import TreeSitterSymbols
from pipeline.domain.normalizer import MalformedRawObject, normalize
from pipeline.service import PipelineDeps, process_item


def adf(text):
    return {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
    }


def chunks_of(items, key="raw/x.json"):
    deps = PipelineDeps(
        repo_factory=lambda t: None,
        audit_factory=None,
        html=Bs4Sections(),
        symbols=TreeSitterSymbols(),
    )
    return [
        c for item in items for c in process_item(item, item.source, key, deps).chunks
    ]


def jira_raw(comments=("first comment", "second comment"), embedded=1):
    return {
        "id": "1",
        "key": "PAY-1",
        "fields": {
            "summary": "Retry payments",
            "description": adf("Add retries."),
            "issuetype": {"name": "Story"},
            "status": {"name": "In Progress"},
            "priority": {"name": "High"},
            "labels": ["pay"],
            "components": [{"name": "billing"}],
            "fixVersions": [],
            "project": {"key": "PAY"},
            "security": {"name": "Internal"},
            "comment": {
                "comments": [{"body": adf(t)} for t in comments[:embedded]],
                "total": len(comments),
            },
        },
        "comments_all": [
            {"id": str(i), "body": adf(t)} for i, t in enumerate(comments)
        ],
        "changelog_all": [],
    }


def test_jira_uses_the_complete_comment_list_and_keeps_the_issue_facts():
    (item,) = normalize("jira", "issue", "PAY-1", jira_raw())
    assert (item.source, item.object_type, item.object_id) == ("jira", "issue", "PAY-1")
    texts = [c.text for c in chunks_of([item])]
    assert texts[0].startswith(
        "Retry payments\nType: Story | Status: In Progress | Priority: High | Labels: pay"
    )
    assert texts[1:] == [
        "first comment",
        "second comment",
    ]  # the second one was only in comments_all
    assert item.acl_hints == {"project_key": "PAY", "security_level": "Internal"}
    old = jira_raw()
    del old[
        "comments_all"
    ]  # a writer without comments_all: fall back to the embedded comments
    assert [c.text for c in chunks_of(normalize("jira", "issue", "PAY-1", old))][
        1:
    ] == ["first comment"]
    assert normalize("jira", "issue", "PAY-1", jira_raw(comments=()))[0].payload[
        "fields"
    ]["comment"] == {"comments": []}


def test_jira_does_not_modify_the_payload_it_was_given():
    raw = jira_raw()
    before = repr(raw)
    normalize("jira", "issue", "PAY-1", raw)
    assert repr(raw) == before


def confluence_raw(extra_page=None):
    page = {
        "id": "9",
        "title": "Runbook",
        "version": {"number": 4},
        "space": {"key": "ENG"},
        "body": {"storage": {"value": "<h1>Setup</h1><p>Install.</p>"}},
        "restrictions": {
            "read": {
                "restrictions": {
                    "group": {"results": [{"name": "team-b"}, {"name": "team-a"}]}
                }
            }
        },
        **(extra_page or {}),
    }
    return {"page": page, "children": [{"id": "10"}], "versions": []}


def test_confluence_page_is_unwrapped_and_its_read_restrictions_become_hints():
    (item,) = normalize("confluence", "page", "9", confluence_raw())
    chunks = chunks_of([item])
    assert (
        chunks
        and chunks[0].text.startswith("Setup")
        and chunks[0].context == "Runbook (v4)"
    )
    assert item.object_id == "9" and item.acl_hints == {
        "space_key": "ENG",
        "read_restriction_groups": ["team-a", "team-b"],
    }
    bare = confluence_raw()["page"]  # an unwrapped page is accepted too
    assert normalize("confluence", "page", "9", bare)[0].payload is bare
    assert (
        normalize("confluence", "page", "9", {"page": {"id": 9, "title": "t"}})[
            0
        ].object_id
        == "9"
    )


def gitlab_raw():
    return {
        "merge_request": {
            "iid": 45,
            "title": "Add retry",
            "description": "Adds retry. See PAY-1.",
            "web_url": "https://gitlab.example/g/r/-/merge_requests/45",
        },
        "commits": [
            {
                "id": "a" * 40,
                "message": "Retry on timeout\n\nDetails here",
                "web_url": "https://gitlab.example/g/r/-/commit/" + "a" * 40,
            },
            {"id": "b" * 40, "message": "Tidy"},
            {"message": "no id: skipped"},
        ],
        "notes": [{"id": 1, "body": "looks good", "system": False}],
        "approvals": {"approved_by": []},
        "diffs": [
            {
                "old_path": "a.py",
                "new_path": "svc/a.py",
                "diff": "@@ -1 +1,2 @@\n+def retry(x):\n+    return x\n",
            }
        ],
    }


def test_gitlab_merge_request_gives_the_request_and_one_item_per_commit():
    items = normalize("gitlab", "merge_request", "123!45", gitlab_raw())
    assert [(i.object_type, i.object_id) for i in items] == [
        ("merge_request", "123!45"),
        ("commit", "123!45@" + "a" * 40),
        ("commit", "123!45@" + "b" * 40),
    ]
    chunks = chunks_of(items)
    mr = [c for c in chunks if c.parent_entity_id == "https://gitlab.example/g/r!45"]
    assert (
        mr[0].text == "Adds retry. See PAY-1."
        and mr[1].paths == ["svc/a.py"]
        and mr[1].symbols == ["retry"]
    )
    assert all(c.repo == "g/r" for c in chunks)
    commit = next(c for c in chunks if c.parent_entity_id.endswith("@" + "a" * 40))
    assert commit.text.startswith("Retry on timeout") and commit.refs == sorted(
        {"a" * 40, "a" * 8}
    )
    other = next(c for c in chunks if c.parent_entity_id.endswith("@" + "b" * 40))
    assert other.parent_entity_id.startswith(
        "https://gitlab.example/g/r@"
    )  # no web_url on the commit: built from the request's project
    assert all(i.acl_hints == {"project_path": "g/r"} for i in items)


def test_an_object_type_nobody_maps_gives_nothing_and_a_wrong_shape_is_refused():
    assert (
        normalize("jira", "comment", "1", {"x": 1}) == []
        and normalize("figma", "file", "f", {"pages": []}) == []
    )
    assert normalize("gitlab", "pipeline", "p", {"path": "a.py"}) == []
    for source, kind, payload in (
        ("jira", "issue", {"fields": {}}),
        ("jira", "issue", [1]),
        ("confluence", "page", {"page": {}}),
        ("gitlab", "merge_request", {"merge_request": {"title": "x"}}),
        ("gitlab", "merge_request", {"merge_request": {"iid": 1}}),
        (
            "confluence",
            "page",
            {"page": {"id": "9", "body": {"storage": {"value": 5}}}},
        ),
    ):
        with pytest.raises(MalformedRawObject):
            normalize(source, kind, "x", payload)


def test_a_gitlab_file_becomes_a_code_item_with_its_project_and_a_bad_one_is_rejected():
    raw = {
        "project_url": "https://gitlab.example/g/r",
        "path": "svc/a.py",
        "ref": "main",
        "text": "def retry(x):\n    return x\n",
    }
    (item,) = normalize("gitlab", "file", "123:svc/a.py", raw)
    assert (item.object_type, item.acl_hints) == ("file", {"project_path": "g/r"})
    (chunk,) = chunks_of([item])
    assert chunk.repo == "g/r" and chunk.paths == ["svc/a.py"]
    assert chunk.symbols == ["retry"]
    for bad in ({**raw, "text": None}, {**raw, "path": ""}, {**raw, "project_url": ""}):
        with pytest.raises(MalformedRawObject):
            normalize("gitlab", "file", "x", bad)
