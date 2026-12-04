"""The audit writer interface. The implementation belongs to the audit and logging owner.

Every read, write, external call and model call emits one event (development standards, section 5). A writer is
created per component and tenant, so each event carries component and tenant ID; the implementation adds the timestamp
and the schema version. This module is an interface only.
"""

from __future__ import annotations

from typing import Any, Protocol


class AuditWriter(Protocol):
    def record(
        self,
        trace_id: str,
        actor: str,
        action: str,
        object_type: str,
        object_id: str,
        **fields: Any,
    ) -> dict[str, Any]: ...
