from __future__ import annotations

import importlib.util
import json
import pathlib
import random

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_the_checked_in_traffic_dashboard_matches_its_generator() -> None:
    module = _load("gen_traffic", "observability/tools/gen_traffic_dashboard.py")
    checked_in = json.loads((ROOT / "observability/grafana/dashboards/usep-traffic.json").read_text())
    assert checked_in == module.build()


def test_success_is_ok_over_all_counted_outcomes() -> None:
    module = _load("gen_traffic", "observability/tools/gen_traffic_dashboard.py")
    stat = next(p for p in module.build()["panels"] if p["title"] == "% Success (period)")
    expr = stat["targets"][0]["expr"]
    assert 'outcome="ok"' in expr and 'outcome!="client_error"' in expr


def test_the_generator_mix_gives_the_configured_shares() -> None:
    gen = _load("traffic_gen", "observability/tools/traffic_generator.py")
    rng = random.Random(7)
    draws = [gen.pick_outcome(rng, "context-engine") for _ in range(20000)]
    ok_share = draws.count("ok") / len(draws)
    assert 0.90 < ok_share < 0.94  # the mix says 92%
    assert set(draws) == {"ok", "client_error", "error_5xx", "timeout"}
