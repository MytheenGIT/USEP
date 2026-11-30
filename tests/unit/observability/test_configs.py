from __future__ import annotations

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _checker():
    spec = importlib.util.spec_from_file_location(
        "check_observability", ROOT / "observability/tools/check_observability.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_every_alert_has_a_valid_severity_runbook_and_burn_threshold() -> None:
    errors, counts = _checker().run_checks()

    assert errors == []
    assert counts["alerts"] >= 20  # 9 burn-rate and 11 static alerts


def test_each_burn_rate_page_uses_the_14_4_and_6_factors() -> None:
    text = (ROOT / "observability/prometheus/slo-rules.yaml").read_text()

    assert "(14.4 * 0.001)" in text
    assert "(6 * 0.001)" in text
    assert "(1 * 0.001)" in text
