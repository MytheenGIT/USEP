"""The three search lanes run at the same time, each on its own connection."""

import threading

from context_engine.domain.retrieval import normalize_query
from context_engine.service import EngineDeps, search_lanes

from usep.embeddings import EmbeddingProfile, LocalHashEmbedder, new_profile_id

PROFILE = EmbeddingProfile(
    new_profile_id("local-hash", "t", 8), "local-hash", "t", 8, active=True
)


class LaneRepo:
    """Each lane waits at a barrier of three: it only passes if all three lanes are running together."""

    def __init__(self, barrier, log):
        self.barrier, self.log = barrier, log

    def semantic_ids(self, profile, qvec, principals, limit, flt=None):
        self.barrier.wait(timeout=5)
        return ["s1"]

    def keyword_ids(self, query, principals, limit, flt=None):
        self.barrier.wait(timeout=5)
        return ["k1"]

    def code_ids(self, principals, terms, paths, refs, limit, flt=None):
        self.barrier.wait(timeout=5)
        return ["c1"]

    def close(self):
        self.log.append("closed")


def test_lanes_run_concurrently_and_each_connection_is_closed():
    barrier, log, tenants = threading.Barrier(3), [], []

    def factory(tenant_id):
        tenants.append(tenant_id)
        return LaneRepo(barrier, log)

    deps = EngineDeps(
        repo_factory=factory,
        audit_factory=None,
        top_k=2,
        embedder_for=lambda p: LocalHashEmbedder(p.dimension),
    )
    _, scope = normalize_query("where is fetch_items defined")
    result = search_lanes(
        deps, "tenant1", PROFILE, ["team-a"], "where is fetch_items defined", scope
    )
    assert result == (
        ["s1"],
        ["k1"],
        ["c1"],
        [],
    )  # no entity directory: the fourth lane does not run
    assert tenants == ["tenant1"] * 3 and log == ["closed"] * 3
