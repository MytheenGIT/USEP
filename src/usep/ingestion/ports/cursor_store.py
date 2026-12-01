"""`CursorStorePort`: saves and reads one sync cursor per key.

The key is opaque to the port. `CursorManager` builds it with `cursor_key` from the source, scope and lane, so
each scope of a source has its own cursor. The connectors branch's Protocol passes a source name instead, so this
port no longer matches it exactly.

`tenant_id` is bound at adapter construction, not passed per call.

No optimistic-version parameter: the exact Protocol has no room for one, so there is no
conflict detection. `set_cursor` is unconditional; callers must run one writer per source at a
time, or two overlapping runs can move the cursor backwards.
"""

from __future__ import annotations

from typing import Protocol


class CursorStorePort(Protocol):
    """Persists the sync cursor of each source."""

    async def get_cursor(self, key: str) -> str | None:
        """Return the last saved cursor for `key`, or `None` for a full sync.

        The cursor is read within this adapter's bound tenant.
        """
        ...

    async def set_cursor(self, key: str, cursor: str) -> None:
        """Persists the new cursor for `key` after a successful sync."""
        ...
