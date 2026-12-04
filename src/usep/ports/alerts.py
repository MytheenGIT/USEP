"""The data-protection alert interface. The implementation belongs to the audit and logging owner.

The sensitive-data filter writes only a count to the audit log. This tells a person: it is called when the filter
redacted something in a raw object or in a question. A sink is created per tenant. This module is an interface only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol


class DataProtectionAlerts(Protocol):
    def alert(self, trace_id: str, where: str, counts: Mapping[str, int]) -> None:
        """Something was redacted. `where` names the raw object key or says "question"; `counts` is by kind and never
        holds a matched value. The kinds card_number, ssn, pan and aadhaar are personal data; any other kind is a
        secret (a key or a token), and the owner of the leaked secret has to be told. Raise to fail the call: the
        raw-object message is retried, and the question is refused."""
        ...
