"""`python -m usep.registry`: keygen, build, sign, publish, pin, verify and list in a temporary folder (local adapters)."""
import json
import shutil

import pytest
import yaml

from helpers.registry_rig import ONTOLOGY, TENANT
from usep.registry.cli import main


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "ontology"                                               # pack CI (tools, fixtures) runs on the copy
    shutil.copytree(ONTOLOGY, root, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    return tmp_path, root


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_happy_path(work, capsys):
    tmp, root = work
    key, trust = tmp / "keys" / "dev.pem", tmp / "trust.yaml"
    code, out, _ = run(capsys, "keygen", "--key", key, "--key-id", "dev-1")
    assert code == 0 and "BEGIN PUBLIC KEY" in out and "PRIVATE" not in out
    trust.write_text(out, encoding="utf-8")
    reg = ["--registry", tmp / "registry", "--trust-store", trust]
    for rid, extra in (("core", []), ("org.org-reference", ["--skip-ci"]), ("app.app-reference", ["--skip-ci"])):
        rel = tmp / "build" / rid
        code, out, err = run(capsys, "build", "--ontology", root, "--id", rid, "--out", rel, *extra)
        assert code == 0, err
        code, _, err = run(capsys, "publish", "--release", rel, *reg)
        assert code == 1 and "no valid signature" in err                      # never publish an unsigned version
        assert run(capsys, "sign", "--release", rel, "--key", key, "--key-id", "dev-1")[0] == 0
        code, out, err = run(capsys, "publish", "--release", rel, *reg)
        assert code == 0 and "published" in out, err
    assert run(capsys, "list", *reg, "--id", "core")[1].split() == ["0.3.0"]
    client = [*reg, "--cache", tmp / "cache", "--tenant", TENANT, "--allow-reference"]
    code, out, err = run(capsys, "pin", *client, "--core", "0", "--pack", "org.org-reference@0", "--pack", "app.app-reference@0.1.0")
    assert code == 0, err
    body = json.loads(out.splitlines()[-1])
    assert body["topic"] == "ontology.release" and body["core_version"] == "0.3.0" and len(body["digest"]) == 64
    code, out, err = run(capsys, "verify", *client)
    assert code == 0 and body["digest"] in out, err


def test_cli_build_refuses_when_pack_ci_fails(work, capsys):
    tmp, root = work
    f = root / "core" / "policies.yml"
    data = yaml.safe_load(f.read_text(encoding="utf-8"))
    data["default_decision"] = "allow"
    f.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    code, _, err = run(capsys, "build", "--ontology", root, "--id", "core", "--out", tmp / "out")
    assert code == 1 and "pack CI failed" in err and not (tmp / "out").exists()


def test_cli_verify_fails_closed_with_an_empty_trust_store(work, capsys):
    tmp, _ = work
    trust = tmp / "trust.yaml"
    trust.write_text("format: usep.registry.trust/1\nkeys: []\n", encoding="utf-8")
    code, _, err = run(capsys, "verify", "--registry", tmp / "registry", "--trust-store", trust, "--cache", tmp / "c",
                       "--tenant", TENANT)
    assert code == 1 and "refused" in err


def test_release_builds_signs_publishes_and_pins_in_one_step(work, capsys):
    tmp, root = work
    key, trust = tmp / "keys" / "dev.pem", tmp / "trust.yaml"
    code, out, _ = run(capsys, "keygen", "--key", key, "--key-id", "dev-1")
    trust.write_text(out, encoding="utf-8")
    args = ["release", "--ontology", root, "--registry", tmp / "registry", "--trust-store", trust, "--cache", tmp / "cache",
            "--tenant", TENANT, "--key", key, "--key-id", "dev-1", "--allow-reference",
            "--pack", "org.org-reference", "--pack", "app.app-reference"]
    code, out, err = run(capsys, *args)
    assert code == 0, err
    assert out.count("published ") >= 3 and f"pinned {TENANT}" in out
    code, out, err = run(capsys, "verify", "--registry", tmp / "registry", "--trust-store", trust, "--cache", tmp / "cache",
                         "--tenant", TENANT, "--allow-reference")
    assert code == 0 and "app.app-reference" in out, err
    code, out, _ = run(capsys, *args)                                          # a second run publishes nothing new
    assert code == 0 and "already published" in out
    other = tmp / "other.yaml"                                                 # a key the trust store does not hold
    code, out, _ = run(capsys, "keygen", "--key", tmp / "keys" / "x.pem", "--key-id", "dev-2")
    bad = [str(a) for a in args]
    bad[bad.index("--key") + 1] = str(tmp / "keys" / "x.pem")
    bad[bad.index("--key-id") + 1] = "dev-2"
    bad[bad.index("--registry") + 1] = str(tmp / "registry2")
    assert main(bad) == 1                                                      # unsigned by a trusted key: refused
