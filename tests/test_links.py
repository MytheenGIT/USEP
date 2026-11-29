"""The link resolver: story keys, files and modules, and page references, each with its evidence."""

from dataclasses import replace

from pipeline.domain.links import resolve_links
from pipeline.ports import RawObject
from pipeline.service import process_raw_event

from tests.test_normalizer import jira_raw
from tests.test_raw_event import TENANT_A, World, event

ROOTS = {"svc/pay": "payments", "svc": "services"}


def mr():
    return {
        "merge_request": {
            "iid": 1,
            "title": "PAY-1 Add retry",
            "source_branch": "feature/PAY-2-retry",
            "description": "Also touches PAY-1 and PAY-3.",
            "web_url": "https://gitlab.example/g/r/-/merge_requests/1",
        },
        "commits": [
            {"id": "a" * 40, "message": "Fix PAY-4\n\nbody"},
            {"message": "no id PAY-9"},
        ],
        "diffs": [
            {"new_path": "svc/pay/a.py"},
            {"new_path": "svc/pay/a.py"},
            {"new_path": "svc/other/b.py"},
            {"new_path": "README.md"},
        ],
    }


def links(payload=None, roots=ROOTS):
    return resolve_links("gitlab", "merge_request", "7!1", payload or mr(), roots)


def test_a_story_key_is_linked_from_the_field_where_it_is_most_explicit():
    refs = {
        link.to_ref: (link.method, link.confidence)
        for link in links()
        if link.from_ref == "gitlab/merge_request/7!1" and link.rel == "references"
    }
    assert refs == {
        "PAY-1": ("title", 1.0),
        "PAY-2": ("branch", 1.0),
        "PAY-3": ("description", 0.9),
    }


def test_a_commit_message_links_its_commit_and_a_commit_without_an_id_is_ignored():
    commit = [link for link in links() if link.method == "commit"]
    assert [(link.from_ref, link.to_ref) for link in commit] == [
        ("gitlab/merge_request/7!1@" + "a" * 40, "PAY-4")
    ]


def test_each_changed_file_is_linked_once_and_to_its_longest_matching_module_root():
    got = links()
    changed = [link.to_ref for link in got if link.rel == "changes"]
    assert changed == [
        "gitlab/file/g/r:svc/pay/a.py",
        "gitlab/file/g/r:svc/other/b.py",
        "gitlab/file/g/r:README.md",
    ]
    modules = {
        link.from_ref.split(":", 1)[1]: link.to_ref
        for link in got
        if link.rel == "belongs_to"
    }
    assert modules == {
        "svc/pay/a.py": "module:payments",
        "svc/other/b.py": "module:services",
    }


def test_without_module_roots_there_are_no_module_links():
    assert not [link for link in links(roots={}) if link.rel == "belongs_to"]


def test_story_and_page_targets_wait_for_the_entity_resolver_and_files_do_not():
    got = links()
    assert all(link.pending_resolution for link in got if link.rel == "references")
    assert not any(link.pending_resolution for link in got if link.rel != "references")


def test_a_page_links_the_stories_and_pages_in_its_body_but_not_itself():
    html = (
        '<p>See PAY-7 and <a href="https://x/wiki/spaces/ENG/pages/55/Design">design</a>, '
        'this <a href="/wiki/spaces/ENG/pages/10">page</a>, '
        '<a href="/pages/viewpage.action?pageId=66">old</a></p>'
    )
    got = resolve_links(
        "confluence",
        "page",
        "10",
        {"page": {"id": "10", "body": {"storage": {"value": html}}}},
    )
    assert [(link.to_ref, link.method) for link in got] == [
        ("PAY-7", "body"),
        ("confluence/page/55", "link"),
        ("confluence/page/66", "link"),
    ]


def test_other_types_and_malformed_payloads_give_no_links():
    assert resolve_links("jira", "issue", "PAY-1", {"fields": {}}) == []
    assert (
        resolve_links(
            "gitlab",
            "merge_request",
            "7!1",
            {"merge_request": 1, "commits": "x", "diffs": [1]},
        )
        == []
    )
    assert resolve_links("confluence", "page", "10", {"page": {"body": None}}) == []


class MemoryLinkStore:
    def __init__(self):
        self.by_origin, self.closed = {}, 0

    def replace_object_links(self, origin, links):
        self.by_origin[origin] = list(links)

    def commit(self):
        pass

    def close(self):
        self.closed += 1


def test_the_worker_replaces_an_objects_links_with_each_version_and_a_stale_version_changes_nothing():
    ev = event(object_id="7!1", source="gitlab", object_type="merge_request")
    store = MemoryLinkStore()
    first = RawObject(mr(), "v2")
    world = World({ev.object_key: first})
    deps = replace(world.deps(), link_store_factory=lambda t: store, module_roots=ROOTS)
    process_raw_event(ev, "t", deps)
    assert any(
        link.to_ref == "PAY-3" for link in store.by_origin["gitlab/merge_request/7!1"]
    )

    edited = mr()
    edited["merge_request"]["description"] = ""
    world.reader.objects[ev.object_key] = RawObject(edited, "v3")
    process_raw_event(ev, "t", deps)
    assert not any(
        link.to_ref == "PAY-3" for link in store.by_origin["gitlab/merge_request/7!1"]
    )

    world.reader.objects[ev.object_key] = RawObject(
        mr(), "v1"
    )  # an older version arrives late
    process_raw_event(ev, "t", deps)
    assert not any(
        link.to_ref == "PAY-3" for link in store.by_origin["gitlab/merge_request/7!1"]
    )
    assert TENANT_A and store.closed == 2


def test_version_numbers_and_standards_are_not_story_keys_and_configured_projects_decide_when_given():
    payload = mr()
    payload["merge_request"]["description"] = (
        "Use UTF-8 and SHA-256 (see ISO-8601), also OPS-5."
    )
    keys = {
        link.to_ref
        for link in links(payload)
        if link.rel == "references" and link.method == "description"
    }
    assert keys == {"OPS-5"}
    only_pay = resolve_links("gitlab", "merge_request", "7!1", payload, ROOTS, ("PAY",))
    assert {link.to_ref for link in only_pay if link.rel == "references"} == {
        "PAY-1",
        "PAY-2",
        "PAY-4",
    }


def test_an_object_type_with_no_link_rules_does_not_touch_the_link_store():
    ev = event()  # a Jira issue
    store = MemoryLinkStore()
    world = World({ev.object_key: RawObject(jira_raw(), "v1")})
    process_raw_event(
        ev, "t", replace(world.deps(), link_store_factory=lambda t: store)
    )
    assert store.by_origin == {} and store.closed == 0


def test_erasing_the_live_version_removes_its_links():
    ev = event(object_id="7!1", source="gitlab", object_type="merge_request")
    store = MemoryLinkStore()
    world = World({ev.object_key: RawObject(mr(), "v1")})
    deps = replace(world.deps(), link_store_factory=lambda t: store)
    process_raw_event(ev, "t", deps)
    assert store.by_origin["gitlab/merge_request/7!1"]
    world.reader.objects[ev.object_key] = None
    process_raw_event(ev, "t", deps)
    assert store.by_origin["gitlab/merge_request/7!1"] == []
