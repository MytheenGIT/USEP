"""Access resolver: who may read a source object, and may its text leave for an external model.

The rules are those of the evidence pipeline (`pipeline/acl.py`, `classify.py` and `egress.py` in pull request 4), so that
both sides give the same answer for the same object. If they change there, change them here.

- A restriction the source states makes the access list *known* and gives principals: a Jira security level
  (`project:PAY:security_level:Finance`), Confluence read-restriction groups (`space:ENG:group:leads`), a GitLab
  project visibility (`project:g/r:visibility:private`). A restricted principal names its project or space, because
  the stores filter on principals alone; without one it stays unknown. Unlike pull request 4, which uses the bare
  names. Of GitLab visibilities only private counts as *restricted*; `visibility:internal` and `visibility:public` stay
  tenant-wide.
- A scope (`project:ABC`, `space:ENG`) governs access but never makes an access list known.
- Nothing is inferred: anything not stated stays unknown, and unknown means closed (no readers, owners only upstream).
- Sensitivity only goes up: it starts at the policy default, personal data raises it to confidential, a secret to restricted,
  a source restriction to confidential. The text may go to an external model only when sensitivity is at most the policy
  maximum, the access list is known and not restricted, and redaction found neither personal data nor a secret.

Input is `SourceItem.acl_hints`, using the names the connectors use for the access information they harvest:
`project_key` and `security_level` (Jira), `space_key` and `read_restriction_groups` (Confluence), `project_path` and
`visibility` (GitLab). Redaction counts say what the sensitive-data filter found in the item.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pipeline.domain.item import Access, SourceItem

# What this repository's sensitive-data filter finds. Any other kind of redaction is treated as a secret, so a new
# pattern added to the filter blocks external use until someone decides otherwise.
PERSONAL_DATA_KINDS = frozenset({"card_number", "ssn", "pan", "aadhaar"})


@dataclass(frozen=True)
class AccessPolicy:
    """The thresholds. Proposals until the data owners set them: relaxing them is a policy change, not a code change."""

    default_sensitivity: int = 1  # internal: the source is an enterprise system
    pii_floor: int = 2  # personal data found: at least confidential
    secret_floor: int = 3  # a secret found: restricted
    restricted_acl_floor: int = 2  # restricted at the source: at least confidential
    max_external_sensitivity: int = 1  # confidential and restricted stay inside
    allow_owners_only: bool = False  # unknown or restricted access may not leave


@dataclass(frozen=True)
class _Acl:
    known: bool
    restricted: bool
    principals: tuple[str, ...]
    scopes: tuple[str, ...]


def _acl_from_hints(source: str, hints: Mapping[str, Any]) -> _Acl:
    scopes: list[str] = []
    principals: list[str] = []
    known = restricted = False

    def scope(kind: str, value: Any) -> None:
        if value not in (None, ""):
            scopes.append(f"{kind}:{value}")

    def restrict(names: list[str]) -> None:
        # stores filter on principals alone, so a restricted principal names its project or space, or a reader of one
        # private project would read them all; with no project or space known, the list stays unknown (closed)
        nonlocal known, restricted
        restricted = True
        if scopes:
            principals.extend(f"{scopes[0]}:{name}" for name in names)
            known = True

    if source == "jira":
        scope("project", hints.get("project_key"))
        if hints.get("security_level"):
            restrict([f"security_level:{hints['security_level']}"])
    elif source == "confluence":
        scope("space", hints.get("space_key"))
        groups = [g for g in hints.get("read_restriction_groups") or [] if g]
        if groups:
            restrict([f"group:{g}" for g in groups])
    elif source == "gitlab":
        scope("project", hints.get("project_path"))
        visibility = hints.get("visibility")
        if visibility == "private":
            restrict(["visibility:private"])
        elif visibility in ("internal", "public"):
            principals.append(f"visibility:{visibility}")
            known = True
    return _Acl(known, restricted, tuple(principals), tuple(scopes))


class RuleAccessResolver:
    """Implements `pipeline.ports.AccessResolver` with the rules above."""

    def __init__(self, policy: AccessPolicy | None = None) -> None:
        self._policy = policy or AccessPolicy()

    def resolve(self, item: SourceItem, redactions: Mapping[str, int]) -> Access:
        policy = self._policy
        acl = _acl_from_hints(item.source, item.acl_hints)
        found = [kind for kind, count in redactions.items() if count]
        found_pii = any(kind in PERSONAL_DATA_KINDS for kind in found)
        found_secret = any(kind not in PERSONAL_DATA_KINDS for kind in found)

        sensitivity = policy.default_sensitivity
        if found_pii:
            sensitivity = max(sensitivity, policy.pii_floor)
        if found_secret:
            sensitivity = max(sensitivity, policy.secret_floor)
        if acl.restricted:
            sensitivity = max(sensitivity, policy.restricted_acl_floor)

        owners_only = not acl.known or acl.restricted
        reasons: list[str] = []
        if sensitivity > policy.max_external_sensitivity:
            reasons.append(f"sensitivity_{sensitivity}")
        if owners_only and not policy.allow_owners_only:
            reasons.append("owners_only")
        if found_secret:
            reasons.append("secret_found")
        if found_pii:
            reasons.append("pii_found")
        return Access(
            principals=acl.principals,
            scopes=acl.scopes,
            acl_known=acl.known,
            sensitivity=sensitivity,
            external_model_allowed=not reasons,
            reasons=tuple(reasons),
        )
