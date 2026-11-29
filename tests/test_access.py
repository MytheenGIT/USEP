"""The access resolver: who may read an object, and may its text go to an external model."""

from dataclasses import replace

from pipeline.domain.access import AccessPolicy, RuleAccessResolver
from pipeline.domain.item import SourceItem
from pipeline.ports import RawObject

from tests.test_normalizer import gitlab_raw, jira_raw
from tests.test_raw_event import TENANT_A, World, event, run


def resolve(source, hints, redactions=None, policy=None):
    item = SourceItem(source, "x", "id-1", {}, acl_hints=hints)
    return RuleAccessResolver(policy).resolve(item, redactions or {})


def test_a_jira_security_level_makes_the_access_list_known_restricted_and_confidential():
    access = resolve("jira", {"project_key": "PAY", "security_level": "Finance"})
    assert access.principals == (
        "project:PAY:security_level:Finance",
    ) and access.scopes == ("project:PAY",)
    assert access.acl_known and access.sensitivity == 2
    assert not access.external_model_allowed and access.reasons == (
        "sensitivity_2",
        "owners_only",
    )


def test_a_scope_alone_never_makes_an_access_list_known_so_it_stays_closed():
    access = resolve("jira", {"project_key": "PAY", "security_level": ""})
    assert (
        access.scopes == ("project:PAY",)
        and access.principals == ()
        and not access.acl_known
    )
    assert (
        access.sensitivity == 1
        and not access.external_model_allowed
        and access.reasons == ("owners_only",)
    )
    assert (
        resolve("figma", {}).principals == () and not resolve("figma", {}).acl_known
    )  # nothing stated: closed


def test_confluence_read_restriction_groups_become_group_principals():
    access = resolve(
        "confluence",
        {"space_key": "ENG", "read_restriction_groups": ["team-b", "", "team-a"]},
    )
    assert access.principals == (
        "space:ENG:group:team-b",
        "space:ENG:group:team-a",
    ) and access.scopes == ("space:ENG",)
    assert (
        access.acl_known
        and access.sensitivity == 2
        and not access.external_model_allowed
    )
    assert not resolve(
        "confluence", {"space_key": "ENG", "read_restriction_groups": []}
    ).acl_known


def test_gitlab_visibility_is_known_and_only_a_private_project_is_restricted():
    internal = resolve("gitlab", {"project_path": "g/r", "visibility": "internal"})
    assert internal.principals == ("visibility:internal",) and internal.scopes == (
        "project:g/r",
    )
    assert (
        internal.acl_known
        and internal.sensitivity == 1
        and internal.external_model_allowed
        and not internal.reasons
    )
    assert resolve("gitlab", {"visibility": "public"}).external_model_allowed
    private = resolve("gitlab", {"project_path": "g/r", "visibility": "private"})
    assert (
        private.sensitivity == 2
        and not private.external_model_allowed
        and "owners_only" in private.reasons
    )
    unknown = resolve("gitlab", {"project_path": "g/r", "visibility": "secret-club"})
    assert (
        not unknown.acl_known and unknown.principals == ()
    )  # a value nobody defined says nothing


def test_what_redaction_found_raises_sensitivity_and_blocks_external_use_even_for_open_access():
    open_gitlab = {"visibility": "internal"}
    pii = resolve("gitlab", open_gitlab, {"card_number": 1})
    assert (
        pii.sensitivity == 2
        and pii.reasons == ("sensitivity_2", "pii_found")
        and not pii.external_model_allowed
    )
    secret = resolve(
        "gitlab", open_gitlab, {"api_key": 1}
    )  # a kind that is not personal data counts as a secret
    assert secret.sensitivity == 3 and secret.reasons == (
        "sensitivity_3",
        "secret_found",
    )
    assert resolve(
        "gitlab", open_gitlab, {"card_number": 0}
    ).external_model_allowed  # a zero count found nothing


def test_the_thresholds_are_policy_and_relaxing_them_is_configuration():
    policy = AccessPolicy(allow_owners_only=True, max_external_sensitivity=2)
    assert resolve(
        "jira", {"project_key": "PAY", "security_level": "Finance"}, policy=policy
    ).external_model_allowed
    assert resolve("jira", {"project_key": "PAY"}, policy=policy).external_model_allowed
    assert not resolve(
        "jira", {"project_key": "PAY"}, {"ssn": 1}, policy
    ).external_model_allowed  # personal data still blocks


def test_through_the_worker_a_restricted_issue_and_an_unknown_merge_request_stay_closed_to_external_models():
    jira, mr = (
        event(),
        event(object_id="123!45", source="gitlab", object_type="merge_request"),
    )
    world = World(
        {
            jira.object_key: RawObject(jira_raw(), "v1"),
            mr.object_key: RawObject(gitlab_raw(), "v1"),
        },
        resolver=RuleAccessResolver(),
    )
    run(world, jira)
    run(world, mr)
    issue = world.stores[TENANT_A].rows["jira/issue/PAY-1"][1]
    assert all(
        c.visible_principals == ["project:PAY:security_level:Internal"]
        and c.scopes == ["project:PAY"]
        for c in issue
    )
    assert all(c.sensitivity == 2 and not c.external_model_allowed for c in issue)
    request = world.stores[TENANT_A].rows["gitlab/merge_request/123!45"][1]
    assert all(
        c.visible_principals == [] and c.scopes == ["project:g/r"] for c in request
    )  # visibility not harvested


def test_the_acl_the_connector_harvested_on_the_event_opens_or_restricts_chunks():
    ev = replace(
        event(object_id="123!45", source="gitlab", object_type="merge_request"),
        source_acl={"project_path": "g/r", "visibility": "internal", "project_id": 7},
    )
    world = World(
        {ev.object_key: RawObject(gitlab_raw(), "v1")}, resolver=RuleAccessResolver()
    )
    run(world, ev)
    rows = world.stores[TENANT_A].rows["gitlab/merge_request/123!45"][1]
    assert rows and all(
        c.visible_principals == ["visibility:internal"] and c.external_model_allowed
        for c in rows
    )
    private = replace(
        ev, source_acl={"visibility": "private", "bad": {"x": 1}, "empty": ""}
    )
    run(world, private)
    rows = world.stores[TENANT_A].rows["gitlab/merge_request/123!45"][1]
    assert all(
        c.visible_principals == ["project:g/r:visibility:private"]
        and not c.external_model_allowed
        for c in rows
    )


def test_while_the_writer_says_owners_only_nothing_opens_whatever_the_source_acl_says():
    ev = replace(
        event(object_id="123!45", source="gitlab", object_type="merge_request"),
        acl_ref="owners-only",
        source_acl={"project_path": "g/r", "visibility": "internal"},
    )
    world = World(
        {ev.object_key: RawObject(gitlab_raw(), "v1")}, resolver=RuleAccessResolver()
    )
    run(world, ev)
    rows = world.stores[TENANT_A].rows["gitlab/merge_request/123!45"][1]
    assert rows and all(
        c.visible_principals == []
        and c.scopes == ["project:g/r"]
        and not c.external_model_allowed
        for c in rows
    )


def test_confluence_read_groups_on_the_event_become_group_readers_through_the_worker():
    ev = replace(
        event(object_id="10", source="confluence", object_type="page", scope="ENG"),
        source_acl={
            "space_key": "ENG",
            "read_restriction_groups": ["team-b", "team-a"],
        },
    )
    page = {
        "page": {
            "id": "10",
            "body": {"storage": {"value": "<p>Design notes for the retry worker.</p>"}},
        }
    }
    world = World({ev.object_key: RawObject(page, "v1")}, resolver=RuleAccessResolver())
    run(world, ev)
    rows = world.stores[TENANT_A].rows["confluence/page/10"][1]
    assert rows and all(
        c.visible_principals == ["space:ENG:group:team-b", "space:ENG:group:team-a"]
        and c.scopes == ["space:ENG"]
        and not c.external_model_allowed
        for c in rows
    )


def test_a_restricted_principal_names_its_project_so_one_grant_does_not_open_another():
    pay = resolve("gitlab", {"project_path": "team-a/pay", "visibility": "private"})
    hr = resolve("gitlab", {"project_path": "team-b/hr", "visibility": "private"})
    assert set(pay.principals).isdisjoint(hr.principals)
    unscoped = resolve("jira", {"security_level": "Finance"})
    assert unscoped.principals == () and not unscoped.acl_known  # no project: closed
    assert unscoped.sensitivity == 2
