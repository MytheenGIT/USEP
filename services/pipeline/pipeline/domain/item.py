"""The input contract of the processing stages: one fetched source object.

The normalizer (`pipeline.domain.normalizer`) maps whatever the connectors write onto this; the stages never import
connector code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Access:
    """Who may read an object and whether its text may go to an external model.

    The default is closed on both counts: no reader, the highest sensitivity, not for an external model. Only an access
    resolver, built from the source's real permissions, opens it, so an object whose access nobody worked out cannot be
    retrieved by anyone and cannot be sent to a hosted model.
    """

    principals: tuple[
        str, ...
    ] = ()  # who may read it, for example group:leads or security_level:Finance
    scopes: tuple[str, ...] = ()  # project:ABC, space:ENG
    acl_known: bool = False  # a scope alone never makes an access list known
    sensitivity: int = 3  # 0 to 3; unknown counts as the most sensitive
    external_model_allowed: bool = False
    reasons: tuple[
        str, ...
    ] = ()  # why external use is blocked, for whoever reads the audit log


@dataclass
class SourceItem:
    source: str  # jira | confluence | gitlab | figma
    object_type: str  # issue | page | merge_request | commit | file
    object_id: str
    payload: dict[str, Any]
    # What the source says about who may read this object, named as the connectors name the access information they harvest:
    # project_key and security_level (Jira), space_key and read_restriction_groups (Confluence), project_path and
    # visibility (GitLab). The access resolver turns it into an Access.
    acl_hints: dict[str, Any] = field(default_factory=dict)
    # Closed until an access resolver says otherwise (see Access).
    access: Access = field(default_factory=Access)
