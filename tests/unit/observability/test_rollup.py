from __future__ import annotations

import datetime as dt

from usep.observability.rollup import rows_for_day

DAY = dt.date(2026, 11, 29)


def test_non_finite_values_are_skipped_and_names_are_dropped() -> None:
    vectors = {
        "usep_quarantine_total": [
            {"metric": {"__name__": "x", "tenant": "t1", "reason": "Q-PII"}, "value": [0, "3"]},
            {"metric": {"tenant": "t1", "reason": "Q-SECRET"}, "value": [0, "NaN"]},
            {"metric": {"tenant": "t2", "reason": "Q-SCHEMA"}, "value": [0, "+Inf"]},
        ]
    }

    rows = rows_for_day(DAY, vectors)

    assert [(r.labels, r.value) for r in rows] == [({"tenant": "t1", "reason": "Q-PII"}, 3.0)]
