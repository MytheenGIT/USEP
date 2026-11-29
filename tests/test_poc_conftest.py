"""The root conftest: a missing PoC package stops a run that collects PoC tests, unless skipping was asked for."""

import importlib.util
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POC_TEST = ROOT / "tests" / "test_core.py"
OTHER_TEST = ROOT / "tests" / "unit" / "ingestion" / "test_raw_writer.py"


def load(monkeypatch, missing=(), skip=None):
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name in missing else real(name, *a),
    )
    if skip is None:
        monkeypatch.delenv("USEP_SKIP_POC_TESTS", raising=False)
    else:
        monkeypatch.setenv("USEP_SKIP_POC_TESTS", skip)
    return runpy.run_path(str(ROOT / "conftest.py"))


def test_collecting_a_poc_test_with_a_package_missing_stops_the_run_with_what_to_install(
    monkeypatch,
):
    conftest = load(monkeypatch, missing=("fastapi",))
    with pytest.raises(
        pytest.exit.Exception, match="fastapi.*requirements-poc-dev.txt"
    ):
        conftest["pytest_collect_file"](POC_TEST, None)
    assert conftest["collect_ignore_glob"] == []


def test_another_teams_tests_still_run_when_a_poc_package_is_missing(monkeypatch):
    conftest = load(monkeypatch, missing=("fastapi",))
    assert conftest["pytest_collect_file"](OTHER_TEST, None) is None


def test_skipping_on_purpose_leaves_the_poc_tests_out_and_says_so(monkeypatch):
    conftest = load(monkeypatch, missing=("fastapi",), skip="1")
    assert conftest["pytest_collect_file"](POC_TEST, None) is None
    assert conftest["collect_ignore_glob"] == ["tests/test_*.py"]
    assert "skipped on purpose" in conftest["pytest_report_header"](None)


def test_with_every_package_installed_nothing_is_skipped_or_reported(monkeypatch):
    conftest = load(monkeypatch, skip="1")
    assert conftest["pytest_collect_file"](POC_TEST, None) is None
    assert conftest["collect_ignore_glob"] == []
    assert conftest["pytest_report_header"](None) is None
