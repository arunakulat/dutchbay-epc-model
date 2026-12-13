"""Adversarial evidence controls, no production secrets or privilege."""

import hashlib
import os
import subprocess

import camp_mqm as core
import camp_mqm_runtime_audit as audit
import pytest


def test_runtime_exact_inventory_and_symlink(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "acl_status", lambda *a: "ABSENT")
    root = (tmp_path / "runtime").resolve()
    root.mkdir(mode=0o700)
    (root / "module.py").write_bytes(b"synthetic")
    (root / "alias").symlink_to("module.py")
    rows = audit.snapshot_tree(root, os.getuid())
    assert [r["path"] for r in rows] == [".", "alias", "module.py"]
    assert rows[1]["resolved"] == "module.py"
    assert rows[2]["sha256"] == hashlib.sha256(b"synthetic").hexdigest()
    (root / "module.py").write_bytes(b"changed")
    assert rows != audit.snapshot_tree(root, os.getuid())
    (root / "alias").unlink()
    (root / "alias").symlink_to(tmp_path / "outside")
    (tmp_path / "outside").write_text("synthetic")
    with pytest.raises(ValueError, match="escapes"):
        audit.snapshot_tree(root, os.getuid())


@pytest.mark.parametrize("status", ["PRESENT", "UNKNOWN"])
def test_acl_never_defaults_to_absence(tmp_path, monkeypatch, status):
    monkeypatch.setattr(audit, "acl_status", lambda *a: status)
    with pytest.raises(ValueError, match="ACL"):
        audit.snapshot_tree(tmp_path.resolve(), os.getuid())


def test_runtime_writable_and_hardlink_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "acl_status", lambda *a: "ABSENT")
    root = tmp_path.resolve()
    f = root / "module.py"
    f.write_text("synthetic")
    f.chmod(0o666)
    with pytest.raises(ValueError, match="Unsealed"):
        audit.snapshot_tree(root, os.getuid())
    f.chmod(0o644)
    os.link(f, root / "other")
    with pytest.raises(ValueError, match="Unsealed"):
        audit.snapshot_tree(root, os.getuid())


def test_native_load_id_not_treated_as_dependency():
    raw = """Load command 1
      cmd LC_ID_DYLIB
     name @rpath/self (offset 24)
Load command 2
      cmd LC_LOAD_DYLIB
     name /usr/lib/libSystem.B.dylib (offset 24)
Load command 3
      cmd LC_RPATH
     path @loader_path/../lib (offset 12)
"""
    assert audit.parse_loads(raw) == (
        ["/usr/lib/libSystem.B.dylib"],
        ["@loader_path/../lib"],
    )
    with pytest.raises(ValueError, match="unavailable"):
        audit.parse_loads("cmd LC_ID_DYLIB\nname @rpath/self (offset 24)")


def test_native_dependency_resolution(tmp_path):
    root = tmp_path.resolve()
    exe = root / "bin" / "python"
    exe.parent.mkdir()
    exe.write_text("synthetic")
    (root / "Python3").write_text("synthetic")
    assert (
        audit.dependency(root, exe, "@executable_path/../Python3", {"Python3"}, exe)
        == "INVENTORIED_RUNTIME_FILE"
    )
    assert (
        audit.dependency(root, exe, "@rpath/unknown", {"Python3"}, exe) == "UNRESOLVED"
    )
    assert (
        audit.dependency(root, exe, "/usr/lib/libSystem.B.dylib", {"Python3"}, exe)
        == "SYSTEM_PATH_REQUIRES_INDEPENDENT_OS_TRUST"
    )


def test_share_census_checks_overlap_without_disclosing_paths(tmp_path):
    root = tmp_path.resolve()
    protected = root / "protected"
    protected.mkdir()
    other = root / "other"
    other.mkdir()

    def record(name, path):
        return (
            f"name: {name}\npath: {path}\n\tsmb:\t{{\n"
            f"\tname: {name}\n\tshared: 1\n\tguest access: 0\n"
            "\tread-only: 0\n\tsealed: 0\n\t}\n"
        )

    report = audit.share_observation(
        "List of Share Points\n" + record("one", root) + record("two", other),
        [protected],
    )
    assert report == {"status": "OBSERVED", "share_count": 2, "overlap_count": 1}
    assert audit.share_observation("name: broken", [protected])["status"] == "UNKNOWN"


def test_actual_ephemeral_signature_binds_every_release_pin(tmp_path, monkeypatch):
    key = tmp_path / "test_key"
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
    )
    anchor = tmp_path / "signers"
    anchor.write_text(core.OWNER_PRINCIPAL + " " + key.with_suffix(".pub").read_text())
    pin = hashlib.sha256(anchor.read_bytes()).hexdigest()
    monkeypatch.setattr(core, "owner_trust_anchor", lambda: anchor)
    monkeypatch.setattr(audit, "anchor_observation", lambda: {"sha256": pin})
    expected = {name: "1" * 64 for name in audit.PIN_FIELDS}
    expected["anchor_sha256"] = pin
    payload = {"schema": "camp-mqm.runtime-release.v1", **expected}
    sig = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", audit.NAMESPACE],
        input=("CAMP-MQM-RUNTIME-RELEASE-V1: " + core.digest(payload) + "\n").encode(),
        capture_output=True,
        check=True,
    )
    packet = {
        "payload": payload,
        "signature": {
            "principal": core.OWNER_PRINCIPAL,
            "signature": sig.stdout.decode(),
        },
    }
    result = audit.verify_release_attestation(packet, expected)
    assert result["status"] == "SIGNED_RELEASE_OBSERVATION_VERIFIED"
    assert result["launch_permitted"] is False
    for name in audit.PIN_FIELDS:
        bad = {**expected, name: "2" * 64}
        with pytest.raises(ValueError, match="pin mismatch"):
            audit.verify_release_attestation(packet, bad)
    changed = {**expected, "challenge": "2" * 64}
    with pytest.raises(core.Blocked, match="signature verification failed"):
        audit.verify_release_attestation(
            {**packet, "payload": {"schema": payload["schema"], **changed}}, changed
        )


def test_real_acl_observation_on_existing_object(tmp_path):
    import sys

    if sys.platform != "darwin":
        pytest.skip("Darwin extended ACL API")
    f = tmp_path / "test"
    f.write_text("synthetic")
    assert audit.acl_status(f) in {"ABSENT", "PRESENT", "UNKNOWN"}
    # An absent object must not be treated as a valid custody observation.
    with pytest.raises(OSError):
        audit.scan_node(tmp_path / "missing", tmp_path, os.getuid())


def test_incomplete_native_load_command_refused():
    with pytest.raises(ValueError, match="Incomplete"):
        audit.parse_loads(
            "cmd LC_LOAD_DYLIB\nname /usr/lib/a (offset 24)\ncmd LC_LOAD_DYLIB"
        )


@pytest.mark.parametrize(
    "raw",
    [
        "unknown output",
        "List of Share Points",
        "List of Share Points\nname: partial",
        "name: x\npath: /",
    ],
)
def test_share_unknown_never_affirmative(raw):
    assert audit.share_observation(raw, []) == {
        "status": "UNKNOWN",
        "share_count": None,
        "overlap_count": None,
    }


def test_release_manifest_covers_complete_review_subject():
    from pathlib import Path

    root = Path(__file__).parent
    assert set(core.release_manifest(root)) == {
        p.name
        for p in root.iterdir()
        if p.is_file() and p.suffix in {".py", ".md", ".c"}
    }


def test_signature_anchor_rotation_cannot_misattribute(tmp_path, monkeypatch):
    key = tmp_path / "rotation-key"
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
    )
    anchor = tmp_path / "signers"
    anchor.write_text("old unrelated anchor")
    old_digest = hashlib.sha256(anchor.read_bytes()).hexdigest()
    anchor.write_text(core.OWNER_PRINCIPAL + " " + key.with_suffix(".pub").read_text())
    monkeypatch.setattr(core, "owner_trust_anchor", lambda: anchor)
    monkeypatch.setattr(audit, "anchor_observation", lambda: {"sha256": old_digest})
    expected = {name: "1" * 64 for name in audit.PIN_FIELDS}
    expected["anchor_sha256"] = old_digest
    payload = {"schema": "camp-mqm.runtime-release.v1", **expected}
    sig = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", audit.NAMESPACE],
        input=("CAMP-MQM-RUNTIME-RELEASE-V1: " + core.digest(payload) + "\n").encode(),
        capture_output=True,
        check=True,
    )
    with pytest.raises(core.Blocked, match="anchor pin differs"):
        audit.verify_release_attestation(
            {
                "payload": payload,
                "signature": {
                    "principal": core.OWNER_PRINCIPAL,
                    "signature": sig.stdout.decode(),
                },
            },
            expected,
        )


def test_sharing_command_diagnostic_is_not_affirmative(tmp_path):
    raw = (
        "List of Share Points\nname: a\npath: "
        + str(tmp_path)
        + "\n\tsmb:\t{\n\tname: a\n\tshared: 1\n\tguest access: 0\n\tread-only: 0\n\tsealed: 0\n\t}\n"
    )
    assert (
        audit.sharing_command_observation(raw, "", 0, [tmp_path])["overlap_count"] == 1
    )
    assert (
        audit.sharing_command_observation(raw, "incomplete census", 0, [tmp_path])[
            "status"
        ]
        == "UNKNOWN"
    )
    assert (
        audit.sharing_command_observation(raw, "", 1, [tmp_path])["status"] == "UNKNOWN"
    )


def test_share_identity_alias_instead_of_spelling(tmp_path):
    actual = tmp_path / "protected"
    actual.mkdir()
    alias = tmp_path / "PROTECTED"
    if not alias.exists():
        alias.symlink_to(actual, target_is_directory=True)
    raw = (
        "List of Share Points\nname: a\npath: "
        + str(alias)
        + "\n\tsmb:\t{\n\tname: a\n\tshared: 1\n\tguest access: 0\n\tread-only: 0\n\tsealed: 0\n\t}\n"
    )
    assert audit.share_observation(raw, [actual])["overlap_count"] == 1


def test_signature_uses_captured_anchor_without_external_reopen(tmp_path, monkeypatch):
    key = tmp_path / "original"
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
    )
    anchor = tmp_path / "allowed_signers"
    raw = (core.OWNER_PRINCIPAL + " " + key.with_suffix(".pub").read_text()).encode()
    anchor.write_bytes(raw)
    message = b"exact payload"
    signed = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", audit.NAMESPACE],
        input=message,
        check=True,
        capture_output=True,
    ).stdout.decode()
    monkeypatch.setattr(core, "owner_trust_anchor", lambda: anchor)
    real = core.verify_ed25519_sshsig

    def rotate(captured, sig, msg, ns):
        anchor.write_text("rotated")
        assert captured == raw
        return real(captured, sig, msg, ns)

    monkeypatch.setattr(core, "verify_ed25519_sshsig", rotate)
    monkeypatch.setattr(
        core.subprocess,
        "run",
        lambda *a, **k: pytest.fail("external verifier reopened an anchor"),
    )
    result = core._verify_owner_signature(
        {"principal": core.OWNER_PRINCIPAL, "signature": signed},
        message,
        audit.NAMESPACE,
        expected_anchor_sha256=hashlib.sha256(raw).hexdigest(),
    )
    assert result["anchor_sha256"] == hashlib.sha256(raw).hexdigest()


def test_sharing_literal_suffix_is_not_normalized(tmp_path):
    ordinary = tmp_path / "export"
    ordinary.mkdir()
    protected = tmp_path / "export "
    protected.mkdir()
    raw = (
        "List of Share Points\nname: a\npath: "
        + str(protected)
        + "\n\tsmb:\t{\n\tname: a\n\tshared: 1\n\tguest access: 0\n\tread-only: 0\n\tsealed: 0\n\t}\n"
    )
    assert audit.share_observation(raw, [protected])["status"] == "UNKNOWN"
