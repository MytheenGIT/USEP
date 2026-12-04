"""Access scope and the visibility rule (ADR-06: ABAC inside retrieval, never an output filter;
ADR-10: tenant in every query; ADR-14: fail closed on uncertainty).

An AccessScope is the data form of the template placeholder `{{access_predicate}}`. The policy
decision point produces it; every graph query receives it and applies `node_visible` (or a native
equivalent) while it searches. An adapter for another engine must render the same rule, and the
graph contract suite checks both give the same answers.

Rule [P] (the sources give the attributes, not the combination):
  A node is visible iff
    - its sensitivity is at or below the requester's clearance, and
    - it has at least one acl_ref, and the requester holds EVERY acl_ref on it.
  No acl_ref means the permission is unknown: invisible (HLD 5.4: unknown permissions are
  visible to owners only; owners hold the "owners-only" group). Several acl_refs on one node
  (assertions from sources with different ACLs) combine as most restrictive: the requester needs all.
  The all-of choice is open for the data governance lead (OI-53).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from usep.core.models import GraphNode

MAX_SENSITIVITY = 3  # restricted


@dataclass(frozen=True, slots=True)
class AccessScope:
    tenant_id: str
    groups: frozenset[str]
    clearance: int = 0           # 0 public, 1 internal, 2 confidential, 3 restricted

    def cache_key(self) -> tuple:
        """Everything about the requester that changes what ABAC allows (for the package cache key)."""
        return (self.tenant_id, tuple(sorted(self.groups)), self.clearance)


def node_visible(scope: AccessScope, node: GraphNode) -> bool:
    if node.tenant_id != scope.tenant_id:
        return False
    if node.sensitivity > scope.clearance:
        return False
    if not node.acl_refs:
        return False
    return all(ref in scope.groups for ref in node.acl_refs)


@dataclass(frozen=True, slots=True)
class Requester:
    """The token's claims. tenant_id comes from the token, never from the request body (CC-33)."""

    tenant_id: str
    subject: str
    role: str


@dataclass(frozen=True, slots=True)
class Decision:
    allow: bool
    reason: str = ""
    scope: AccessScope | None = None
    policy_version: str = ""
