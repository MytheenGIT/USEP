"""Release manifest, signing and offline verification (C-06, C-07; LLD 2.3 Table 3: never publish an unsigned version)."""
import base64
import hashlib
import json

import pytest

from helpers.registry_rig import make_rig, new_key
from usep.registry.adapters.ecdsa.keys import EcdsaVerifier
from usep.registry.adapters.kms.signer import KmsReleaseSigner
from usep.registry.manifest import build_release, canonical, check_manifest
from usep.registry.ports import ObjectExists, RegistryError
from usep.registry.trust import TrustStore, sign_manifest, trust_entry, verify_signatures


@pytest.fixture
def rig(tmp_path):
    return make_rig(tmp_path)


def test_the_manifest_is_deterministic_and_covers_the_loader_files(rig, tmp_path):
    a = build_release(rig.root, "core")
    b = build_release(rig.root, "core")
    assert a.manifest_bytes == b.manifest_bytes and a.manifest_bytes == canonical(json.loads(a.manifest_bytes))
    assert {"core/pack.yml", "core/concepts.yml"} <= set(a.files) and any(p.startswith("templates/") for p in a.files)
    assert all(p.startswith(("core/", "templates/", "shapes/")) for p in a.files)
    pack = build_release(rig.root, "app.app-reference")
    assert pack.manifest["kind"] == "pack" and pack.manifest["level"] == "application"
    assert all(p.startswith("packs/app/app-reference/") for p in pack.files)
    check_manifest(pack.manifest)


def test_crlf_and_lf_checkouts_give_the_same_release(rig):
    lf = build_release(rig.root, "core").manifest_bytes
    f = rig.root / "core" / "concepts.yml"
    f.write_bytes(f.read_bytes().replace(b"\n", b"\r\n"))
    assert build_release(rig.root, "core").manifest_bytes == lf


def test_a_signature_verifies_offline_and_a_changed_manifest_does_not(rig):
    release = build_release(rig.root, "core")
    doc = rig.sign(release)
    assert verify_signatures(release.ref, release.manifest_digest, [doc], rig.trust(), EcdsaVerifier(), rig.clock.time()) == "dev-1"
    other = hashlib.sha256(release.manifest_bytes + b" ").digest()
    with pytest.raises(RegistryError, match="covers another manifest"):
        verify_signatures(release.ref, other, [doc], rig.trust(), EcdsaVerifier(), rig.clock.time())


def test_a_forged_signature_value_is_refused(rig):
    release = build_release(rig.root, "core")
    doc = json.loads(rig.sign(release))
    forged_signer, _ = new_key(rig.tmp / "other", "dev-1")                      # same key id, a different private key
    doc["signature"] = base64.b64encode(forged_signer.sign_digest(release.manifest_digest)).decode()
    with pytest.raises(RegistryError, match="bad signature by dev-1"):
        verify_signatures(release.ref, release.manifest_digest, [json.dumps(doc).encode()], rig.trust(), EcdsaVerifier(),
                          rig.clock.time())


@pytest.mark.parametrize("change, reason", [
    (lambda rows: rows.clear(), "unknown key dev-1"),
    (lambda rows: rows[0].update(status="revoked"), "revoked"),
    (lambda rows: rows[0].update(not_after="2000-01-01T00:00:00.000Z"), "expired"),
])
def test_unknown_revoked_and_expired_keys_verify_nothing(rig, change, reason):
    release = build_release(rig.root, "core")
    doc = rig.sign(release)
    change(rig.rows)
    with pytest.raises(RegistryError, match=reason):
        verify_signatures(release.ref, release.manifest_digest, [doc], rig.trust(), EcdsaVerifier(), rig.clock.time())


def test_a_key_expires_at_not_after(tmp_path):
    rig = make_rig(tmp_path, not_after=1_700_000_100.0)
    release = build_release(rig.root, "core")
    doc = rig.sign(release)
    verify_signatures(release.ref, release.manifest_digest, [doc], rig.trust(), EcdsaVerifier(), rig.clock.time())
    rig.clock.advance(101)
    with pytest.raises(RegistryError, match="expired"):
        verify_signatures(release.ref, release.manifest_digest, [doc], rig.trust(), EcdsaVerifier(), rig.clock.time())


def test_publish_refuses_an_unsigned_or_untrusted_release(rig, tmp_path):
    release = build_release(rig.root, "core")
    with pytest.raises(RegistryError, match="no valid signature"):
        rig.registry.publish(release, [])
    stranger, _ = new_key(tmp_path / "stranger", "stranger-1")
    with pytest.raises(RegistryError, match="unknown key stranger-1"):
        rig.registry.publish(release, [rig.sign(release, stranger)])
    assert rig.store.objects == {}                                              # nothing written


def test_publish_refuses_files_that_do_not_match_the_manifest(rig):
    release = build_release(rig.root, "core")
    files = dict(release.files)
    files["core/concepts.yml"] += b"# extra\n"
    from usep.registry.manifest import Release
    with pytest.raises(RegistryError, match="does not match the manifest"):
        rig.registry.publish(Release(release.manifest, files), [rig.sign(release)])


def test_a_release_is_never_overwritten(rig):
    first = rig.publish("core")
    assert rig.registry.publish(first, [rig.sign(first)]) is False              # the same bytes: a repeat
    f = rig.root / "core" / "vocabularies.yml"
    f.write_text(f.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    changed = build_release(rig.root, "core")                                   # same version, other content
    with pytest.raises(ObjectExists, match="already published"):
        rig.registry.publish(changed, [rig.sign(changed)])
    assert rig.registry.list_versions("core") == ["0.3.0"]


def test_rotation_adds_a_counter_signature_and_revoking_the_old_key_keeps_the_release(rig):
    release = rig.publish("core")
    new_signer, public = new_key(rig.tmp / "keys", "dev-2")
    rig.rows.append(trust_entry("dev-2", public))
    rig.reload_trust()
    rig.registry.add_signature("core", "0.3.0", rig.sign(release, new_signer))
    rig.rows[0]["status"] = "revoked"
    rig.reload_trust()
    assert rig.registry.fetch("core", "0.3.0").key_id == "dev-2"


def test_the_trust_store_refuses_other_algorithms_and_the_committed_file_loads(rig):
    row = dict(rig.rows[0], algorithm="Ed25519")
    with pytest.raises(RegistryError, match="algorithm"):
        TrustStore.from_dict({"keys": [row]})
    from pathlib import Path
    committed = Path(__file__).resolve().parents[2] / "config" / "registry" / "ontology-trust-store.yaml"
    assert TrustStore.load(committed).keys == {}                                # no key yet: everything is refused


class FakeKms:
    """Stands in for a KMS client: an ECC_NIST_P256 key that signs a digest (MessageType DIGEST)."""

    def __init__(self, local_signer, public_pem: str) -> None:
        self.signer, self.public_pem, self.calls = local_signer, public_pem, []

    def sign(self, **kw):
        self.calls.append(kw)
        return {"Signature": self.signer.sign_digest(kw["Message"]), "SigningAlgorithm": "ECDSA_SHA_256"}

    def get_public_key(self, **kw):
        der = base64.b64decode("".join(l for l in self.public_pem.splitlines() if "-----" not in l))
        return {"PublicKey": der, "KeySpec": "ECC_NIST_P256", "KeyUsage": "SIGN_VERIFY", "SigningAlgorithms": ["ECDSA_SHA_256"]}


def test_the_kms_signer_signs_a_digest_that_verifies_offline(rig):
    kms = FakeKms(rig.signer, rig.rows[0]["public_key_pem"])
    signer = KmsReleaseSigner(kms, "alias/usep-ontology-release", key_id="kms-1")
    rig.rows.append(trust_entry("kms-1", signer.public_key_pem()))
    rig.reload_trust()
    release = build_release(rig.root, "core")
    rig.registry.publish(release, [sign_manifest(release.ref, release.manifest_digest, signer, rig.clock.iso())])
    assert kms.calls[0]["MessageType"] == "DIGEST" and kms.calls[0]["SigningAlgorithm"] == "ECDSA_SHA_256"
    assert kms.calls[0]["KeyId"] == "alias/usep-ontology-release"
    assert rig.registry.fetch("core", "0.3.0").key_id == "kms-1"


def test_the_kms_signer_refuses_a_key_of_the_wrong_spec(rig):
    class WrongKms(FakeKms):
        def get_public_key(self, **kw):
            return {**super().get_public_key(), "KeySpec": "RSA_2048"}
    with pytest.raises(RegistryError, match="ECC_NIST_P256"):
        KmsReleaseSigner(WrongKms(rig.signer, rig.rows[0]["public_key_pem"]), "alias/x").public_key_pem()


def test_no_sdk_is_imported_by_the_registry_domain():
    import sys
    import usep.registry.client, usep.registry.registry, usep.registry.adapters.kms.signer, usep.registry.adapters.s3.store  # noqa: F401,E401
    assert "boto3" not in sys.modules or all(
        "boto3" not in (getattr(m, "__file__", "") or "") for m in (usep.registry.client, usep.registry.registry))
    src = (__import__("pathlib").Path(usep.registry.client.__file__).parent)
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "import boto3" not in text and "import botocore" not in text, path
        if "adapters" not in path.parts:
            assert "cryptography" not in text, path                             # crypto library in adapters only
