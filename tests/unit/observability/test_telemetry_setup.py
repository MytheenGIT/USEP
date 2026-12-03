from __future__ import annotations

import logging

from usep.observability import telemetry


def test_a_second_setup_in_the_same_process_installs_nothing(monkeypatch) -> None:
    monkeypatch.setattr(telemetry, "_installed", lambda: None)  # as if setup had already run
    root = logging.getLogger()
    before = list(root.handlers)

    telemetry.setup(service="usep-test", version="0.0.1", component="C-01", environment="test")

    assert root.handlers == before
