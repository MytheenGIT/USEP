"""The entity lane: chunks tagged with ontology entities, found through the entity the question mentions and its neighbours."""

from context_engine.domain.retrieval import fuse_and_dedupe, normalize_query
from context_engine.service import (
    ENTITY_HOPS,
    EngineDeps,
    answer_question,
    search_lanes,
)
from pipeline.service import tag_entities

from tests.test_pipeline import PROFILE, Audit, deps_with, local_embedder
from tests.test_retrieval_filters import TEAM, CitingLLM, MemoryStore, text_store
from usep.chunk import Chunk
from usep.search_filter import build_filter

RESOLVES = {"PAY-123": ["PAY-123"], "payment service": ["svc-pay"]}
NEIGHBOURS = {"PAY-123": ["svc-pay"], "svc-pay": ["PAY-123"]}
ABOUT = {
    ("jira", "PAY-123"): ["PAY-123"],
    ("gitlab", "group/repo!3"): ["PAY-123", "svc-pay"],
}


class Directory:
    """Stands in for the entity and link resolver, which another owner builds."""

    version = "onto-1"

    def __init__(self):
        self.hops, self.lookups = [], []

    def entities_for(self, source_type, parent_entity_id):
        self.lookups.append((source_type, parent_entity_id))
        return ABOUT.get((source_type, parent_entity_id), [])

    def resolve(self, text):
        return [e for phrase, ids in RESOLVES.items() if phrase in text for e in ids]

    def neighbours(self, entity_ids, hops):
        self.hops.append(hops)
        return [n for e in entity_ids for n in NEIGHBOURS.get(e, [])]


def engine_deps(store, directory, **extra):
    return EngineDeps(
        repo_factory=lambda tenant: store,
        audit_factory=extra.pop("audit_factory", None),
        top_k=4,
        active_profile=PROFILE,
        embedder_for=local_embedder,
        text_store_factory=lambda t: text_store(),
        entity_directory_factory=(lambda tenant: directory) if directory else None,
        **extra,
    )


def entity_ids_for(question, directory=..., flt=None):
    # not given: the usual directory; None means no directory at all
    if directory is ...:
        directory = Directory()
    store = MemoryStore()
    _, scope = normalize_query(question)
    lanes = search_lanes(
        engine_deps(store, directory), "tenant-1", PROFILE, TEAM, question, scope, flt
    )
    return lanes[3], store


def test_a_mentioned_entity_finds_the_chunks_tagged_with_it_and_follows_one_hop():
    directory = Directory()
    ids, _ = entity_ids_for("which merge request implemented PAY-123?", directory)
    assert set(ids) == {"c-jira", "c-mr"} and directory.hops == [ENTITY_HOPS]
    ids, _ = entity_ids_for("who runs the payment service", directory)
    assert ids == [
        "c-mr",
        "c-jira",
    ]  # the chunk about the mentioned entity first, the related entity's chunk after


def test_the_entity_lane_gets_the_same_filter_and_the_same_access_as_the_other_lanes():
    flt = build_filter(sources=["git"])
    ids, store = entity_ids_for("PAY-123", flt=flt)
    assert ids == ["c-mr"]  # the Jira chunk is tagged with the entity but filtered out
    assert ("entity", flt) in store.calls
    store = MemoryStore()
    assert (
        store.entity_lane_ids(["team-b"], ["PAY-123"], ["PAY-123"], 10) == []
    )  # another principal sees nothing


def test_no_directory_or_no_entity_in_the_question_means_the_lane_is_not_asked():
    ids, store = entity_ids_for("invoice", Directory())
    assert ids == [] and all(lane != "entity" for lane, _ in store.calls)
    ids, store = entity_ids_for("PAY-123", directory=None)
    assert ids == [] and all(lane != "entity" for lane, _ in store.calls)


def test_a_chunk_found_by_the_entity_lane_and_another_lane_outranks_one_found_by_a_single_lane():
    parents = {"a": "pa", "b": "pb", "x": "px"}
    assert fuse_and_dedupe(["a", "b"], [], parents, 5, entity=["b"])[0][0] == "b"
    assert [c for c, _ in fuse_and_dedupe([], [], parents, 5, entity=["x"])] == [
        "x"
    ]  # entity lane alone still retrieves


def test_the_answer_cites_the_entity_chunk_and_the_audit_event_counts_the_matches():
    store, audit = MemoryStore(), Audit()
    deps = engine_deps(store, Directory(), audit_factory=audit.factory, llm=CitingLLM())
    answer = answer_question(
        "PAY-123", "alice", TEAM, "tenant-1", deps, build_filter(sources=["git"])
    )
    ids = [s["chunk_id"] for s in answer.sources]
    assert (
        ids[0] == "c-mr" and "c-jira" not in ids
    )  # found by the entity lane too, so it ranks first; the filter still applies
    assert (
        next(r for r in audit.rows if r["action"] == "retrieved")["entity_matches"] == 1
    )


# ---------- tagging at ingest ----------


def chunk(cid, source, parent):
    return Chunk(cid, source, "i", "raw/i", parent, 0, "t", "c", "h", 1)


def test_tag_entities_sets_ids_and_version_with_one_lookup_per_source_object():
    directory = Directory()
    chunks = [
        chunk("1", "jira", "PAY-123"),
        chunk("2", "jira", "PAY-123"),
        chunk("3", "gitlab", "group/repo!3"),
        chunk("4", "confluence", "unknown"),
    ]
    tenants = []
    tag_entities(
        chunks,
        "tenant-1",
        deps_with(
            None,
            Audit(),
            entity_directory_factory=lambda t: tenants.append(t) or directory,
        ),
    )
    assert [c.entity_ids for c in chunks] == [
        ["PAY-123"],
        ["PAY-123"],
        ["PAY-123", "svc-pay"],
        [],
    ]
    assert {c.ontology_version for c in chunks} == {"onto-1"} and tenants == [
        "tenant-1"
    ]
    assert len(directory.lookups) == 3  # PAY-123 asked once for its two chunks
    chunks[0].entity_ids.append("changed")
    assert chunks[1].entity_ids == ["PAY-123"]  # chunks do not share one list


def test_without_a_directory_chunks_stay_untagged_and_nothing_fails():
    chunks = [chunk("1", "jira", "PAY-123")]
    tag_entities(chunks, "tenant-1", deps_with(None, Audit()))
    assert chunks[0].entity_ids == [] and chunks[0].ontology_version == ""
