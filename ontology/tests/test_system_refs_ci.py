"""Pack CI checks for systems.yml `source_refs` and the organization pack's `system-scopes.yml` (OI-63; S5-40)."""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_ontology as co  # noqa: E402


def write_pack(base: Path, name: str, level: str, files: dict) -> Path:
    d = base / name
    d.mkdir(parents=True)
    mf = {"id": f"{level}.{name}", "level": co.LEVEL_NAME[level], "version": "0.1.0", "status": "draft", "signed": False,
          "owner_role": "x", "requires_core": ">=0.1.0", "additive_only": True}
    (d / "pack.yml").write_text(yaml.safe_dump(mf), encoding="utf-8")
    for fname, content in files.items():
        (d / fname).write_text(yaml.safe_dump(content), encoding="utf-8")
    return d


def check(tmp_path, *packs, level="app"):
    rep, core, seen = co.Report(), co.check_core(co.Report()), {}
    for i, systems in enumerate(packs):
        co.check_pack(rep, level, write_pack(tmp_path, f"p{i}", level, {"systems.yml": {"systems": systems}}), core, seen)
    return rep.errors


def row(sid, refs, source_systems=("git", "jira")):
    return {"system_id": sid, "core_type": "Service", "source_systems": list(source_systems), "source_refs": refs}


def test_clean_source_refs_pass(tmp_path):
    assert check(tmp_path, [row("a", [{"source_system": "git", "ref": "o/a"}]), row("b", [{"source_system": "jira", "ref": "B"}])]) == []


def test_a_ref_outside_the_systems_source_systems_fails(tmp_path):
    errors = check(tmp_path, [row("a", [{"source_system": "confluence", "ref": "A"}])])
    assert any("not one of its source_systems" in e for e in errors)


def test_a_malformed_ref_row_fails(tmp_path):
    assert any("is {source_system, ref}" in e for e in check(tmp_path, [row("a", [{"source_system": "git"}])]))


def test_one_ref_claimed_twice_at_one_level_fails_in_one_pack_and_across_packs(tmp_path):
    same_pack = check(tmp_path / "one", [row("a", [{"source_system": "git", "ref": "o/a"}]), row("b", [{"source_system": "git", "ref": "O/A"}])])
    across = check(tmp_path / "two", [row("a", [{"source_system": "jira", "ref": "K"}])], [row("b", [{"source_system": "jira", "ref": "K"}])])
    assert any("CC-16" in e for e in same_pack) and any("CC-16" in e for e in across)


def test_the_same_ref_for_another_source_system_is_not_a_conflict(tmp_path):
    assert check(tmp_path, [row("a", [{"source_system": "git", "ref": "K"}]), row("b", [{"source_system": "jira", "ref": "K"}])]) == []


def test_the_repository_system_scopes_pass_and_bad_rows_are_caught(tmp_path, monkeypatch):
    rep = co.Report()
    co.check_system_scopes(rep)
    assert rep.errors == []
    fake = tmp_path / "ontology"
    (fake / "packs" / "app" / "x").mkdir(parents=True)
    (fake / "packs" / "app" / "x" / "systems.yml").write_text(yaml.safe_dump({"systems": [row("a", [])]}), encoding="utf-8")
    (fake / "packs" / "industry" / "i").mkdir(parents=True)
    (fake / "packs" / "industry" / "i" / "vocabularies.yml").write_text(
        yaml.safe_dump({"extends": {"regulatory_scope": {"add": ["pci_dss"]}}}), encoding="utf-8")
    (fake / "packs" / "org" / "o").mkdir(parents=True)
    (fake / "packs" / "org" / "o" / "system-scopes.yml").write_text(yaml.safe_dump({"system_scopes": [
        {"system_id": "a", "add": ["pci_dss"]}, {"system_id": "ghost", "add": ["pci_dss"]},
        {"system_id": "a", "add": ["sox"]}, {"system_id": "a", "drop": ["pci_dss"]}]}), encoding="utf-8")
    (fake / "packs" / "app" / "x" / "system-scopes.yml").write_text(yaml.safe_dump({"system_scopes": []}), encoding="utf-8")
    monkeypatch.setattr(co, "ROOT", fake)
    rep = co.Report()
    co.check_system_scopes(rep)
    text = "\n".join(rep.errors)
    assert "'ghost' is not registered" in text and "scope sox is in no industry pack" in text
    assert "never removed" in text and "belongs to an organization pack" in text
    assert len(rep.errors) == 5          # the drop row also has no add list
