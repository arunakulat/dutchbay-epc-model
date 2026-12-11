"""Actual ephemeral-key signatures and adversarial boundary probes."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import subprocess
from pathlib import Path

import camp_mqm as core
import camp_mqm_boundary as b
import camp_mqm_sealed_probe as probe
import pytest

SUBJECT = "1" * 64
CHALLENGE = "2" * 64


@pytest.fixture
def signed_chain(tmp_path, monkeypatch):
    key = tmp_path / "test_key"
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
    )
    anchor = tmp_path / "signers"
    anchor.write_text(core.OWNER_PRINCIPAL + " " + key.with_suffix(".pub").read_text())
    monkeypatch.setattr(core, "owner_trust_anchor", lambda: anchor)

    def sign(p, namespace, prefix):
        r = subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace],
            input=(prefix + core.digest(p) + "\n").encode(),
            capture_output=True,
            check=True,
            timeout=10,
        )
        return {
            "payload": p,
            "signature": {
                "principal": core.OWNER_PRINCIPAL,
                "signature": r.stdout.decode(),
            },
        }

    now = dt.datetime.now(dt.timezone.utc)
    first = {
        "schema": "camp-mqm.checkpoint.v1",
        "sequence": 1,
        "previous": b.ZERO,
        "subject": SUBJECT,
        "ledger_sha256": "3" * 64,
        "created_at": (now - dt.timedelta(minutes=3)).isoformat(),
    }
    second = {
        **first,
        "sequence": 2,
        "previous": core.digest(first),
        "ledger_sha256": "4" * 64,
        "created_at": (now - dt.timedelta(minutes=2)).isoformat(),
    }
    fresh = {
        "schema": "camp-mqm.freshness.v1",
        "tip": core.digest(second),
        "challenge": CHALLENGE,
        "subject": SUBJECT,
        "sequence": 2,
        "issued_at": (now - dt.timedelta(minutes=1)).isoformat(),
        "expires_at": (now + dt.timedelta(minutes=1)).isoformat(),
    }
    packet = {
        "chain": [
            sign(p, b.CHECKPOINT_NAMESPACE, "CAMP-MQM-CHECKPOINT-V1: ")
            for p in (first, second)
        ],
        "freshness": sign(fresh, b.FRESHNESS_NAMESPACE, "CAMP-MQM-FRESHNESS-V1: "),
    }
    return packet, core.digest(second), sign


def test_actual_signatures_and_external_tip(signed_chain):
    packet, tip, _ = signed_chain
    r = b.verify_checkpoint_chain(packet, tip, CHALLENGE, SUBJECT)
    assert r["sequence"] == 2 and r["ledger_sha256"] == "4" * 64
    assert not r["independent_tip_custody_proven"] and not r["action_permitted"]


@pytest.mark.parametrize(
    "defect",
    [
        "rollback",
        "altered_ledger",
        "wrong_subject",
        "wrong_challenge",
        "wrong_tip",
        "reordered",
        "bad_signature",
        "expired_signed",
        "future_signed",
        "wrong_namespace",
        "boolean_sequence",
    ],
)
def test_checkpoint_refuses_adverse(signed_chain, defect):
    packet, tip, sign = signed_chain
    p = copy.deepcopy(packet)
    challenge, subject = CHALLENGE, SUBJECT
    if defect == "rollback":
        p["chain"].pop()
    elif defect == "altered_ledger":
        p["chain"][1]["payload"]["ledger_sha256"] = "5" * 64
    elif defect == "wrong_subject":
        subject = "6" * 64
    elif defect == "wrong_challenge":
        challenge = "7" * 64
    elif defect == "wrong_tip":
        tip = "8" * 64
    elif defect == "reordered":
        p["chain"].reverse()
    elif defect == "bad_signature":
        p["chain"][1]["signature"] = p["chain"][0]["signature"]
    elif defect in ("expired_signed", "future_signed", "wrong_namespace"):
        f = p["freshness"]["payload"]
        if defect == "expired_signed":
            f["expires_at"] = f["issued_at"]
        if defect == "future_signed":
            f["issued_at"] = (
                dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)
            ).isoformat()
            f["expires_at"] = (
                dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2)
            ).isoformat()
        ns = (
            b.CHECKPOINT_NAMESPACE
            if defect == "wrong_namespace"
            else b.FRESHNESS_NAMESPACE
        )
        p["freshness"] = sign(f, ns, "CAMP-MQM-FRESHNESS-V1: ")
    else:
        p["chain"][0]["payload"]["sequence"] = True
    with pytest.raises(core.Blocked):
        b.verify_checkpoint_chain(p, tip, challenge, subject)


def raw_packet(role="domain"):
    return json.dumps(
        {
            "schema": "camp-mqm.offline-probe.v1",
            "role": role,
            "challenge": CHALLENGE,
            "subject": SUBJECT,
        }
    ).encode()


def test_offline_probe_and_no_review_claim():
    raw = raw_packet()
    result = probe.probe(raw, hashlib.sha256(raw).hexdigest(), 600, 600, [600])
    assert (
        result["status"] == "OFFLINE_PACKET_PROBE"
        and not result["technical_review"]
        and not result["mutation_permitted"]
    )


@pytest.mark.parametrize(
    "defect",
    [
        "root",
        "wrong_gid",
        "shared_groups",
        "wrong_lane",
        "bad_pin",
        "duplicate_key",
        "extra_command",
    ],
)
def test_probe_refuses_adverse(defect):
    raw = raw_packet()
    uid = gid = 600
    groups = [600]
    if defect == "root":
        uid = gid = 0
    elif defect == "wrong_gid":
        gid = 601
    elif defect == "shared_groups":
        groups.append(61)
    elif defect == "wrong_lane":
        raw = raw_packet("assurance")
    elif defect == "duplicate_key":
        raw = raw[:-1] + b', "role":"domain"}'
    elif defect == "extra_command":
        raw = raw[:-1] + b', "command":"anything"}'
    pin = hashlib.sha256(raw).hexdigest() if defect != "bad_pin" else "0" * 64
    with pytest.raises(ValueError):
        probe.probe(raw, pin, uid, gid, groups)


def test_sealed_read_refuses_user_writable_parent(tmp_path):
    p = tmp_path / "packet"
    p.write_bytes(raw_packet())
    with pytest.raises(ValueError, match="Unsealed ancestor"):
        probe.sealed_read(p, 600)


def test_remote_rules_not_permission(monkeypatch):
    rules = [
        {"type": "merge_queue"},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "Test Summary"}],
            },
        },
    ]
    monkeypatch.setattr(core, "api", lambda *a, **k: rules)
    r = b.remote_gate_report(core.EPC)
    assert r["native_merge_queue_present"] and r["strict_checks_observed"]
    assert not r["automatic_landing_permitted"]


def test_remote_rule_drift_refused(monkeypatch):
    results = iter([[], [{"type": "merge_queue"}]])
    monkeypatch.setattr(core, "api", lambda *a, **k: next(results))
    with pytest.raises(core.Blocked, match="changed"):
        b.remote_gate_report(core.EPC)


def test_advisory_gates_still_refuse():
    with pytest.raises(core.Blocked):
        core.require_mutation_qualification()
    with pytest.raises(core.Blocked):
        core.require_automatic_landing()


def test_fixed_launcher_spec_has_no_credentials_or_commands(tmp_path):
    import camp_mqm_probe_launcher as launcher

    args, env, uid = launcher.launch_spec("domain", tmp_path, "1" * 64)
    assert uid == 600
    assert args == [
        launcher.SYSTEM_PYTHON,
        "-I",
        "-S",
        "-B",
        str(tmp_path / "camp_mqm_sealed_probe.py"),
        "1" * 64,
    ]
    assert set(env) == {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR"}
    profile = probe.read_profile(
        Path("/private/var/db/dutchbay/camp-mqm/campmqmdomain/input/offline-probe.json")
    )
    assert "(deny default)" in profile
    assert "(allow file-read-data (literal " in profile
    with pytest.raises(ValueError):
        launcher.launch_spec("aruna", tmp_path, "1" * 64)


def test_launcher_refuses_user_owned_release(tmp_path):
    import camp_mqm_probe_launcher as launcher

    p = tmp_path / "worker.py"
    p.write_text("print('test')")
    with pytest.raises(ValueError):
        launcher.root_file(p)


def test_launcher_verifies_exact_worker_output():
    import camp_mqm_probe_launcher as launcher

    raw = raw_packet()
    pin = hashlib.sha256(raw).hexdigest()
    result = probe.probe(raw, pin, 600, 600, [600])
    assert (
        launcher.verify_result(
            json.dumps(result).encode(), "domain", pin, CHALLENGE, SUBJECT
        )
        == result
    )
    result["technical_review"] = True
    with pytest.raises(ValueError):
        launcher.verify_result(
            json.dumps(result).encode(), "domain", pin, CHALLENGE, SUBJECT
        )


def test_launcher_refuses_unprivileged_operator(monkeypatch):
    import camp_mqm_probe_launcher as launcher

    monkeypatch.setattr(launcher.os, "getuid", lambda: 501)
    with pytest.raises(ValueError, match="Root operator"):
        launcher.launch("domain", SUBJECT, "1" * 64, CHALLENGE, "2" * 64)


@pytest.mark.parametrize("count", [-1, 128, 129])
def test_native_groups_refuses_error_or_truncation(count):
    with pytest.raises(ValueError, match="incomplete"):
        probe.decode_kernel_groups(count, [600] * 128)


def test_native_groups_empty_primary_and_foreign():
    assert probe.decode_kernel_groups(0, [0] * 128) == []
    assert probe.decode_kernel_groups(1, [600] + [0] * 127) == [600]
    assert not probe.primary_only(600, [600, 61])
    assert not probe.primary_only(600, [600, 600])
    assert probe.primary_only(600, [])
    with pytest.raises(ValueError, match="Duplicate"):
        probe.decode_kernel_groups(2, [600, 600] + [0] * 126)


@pytest.mark.parametrize("native,expected", [([600], 0), ([], 0), ([600, 61], 1)])
def test_worker_uses_native_not_directory_groups(monkeypatch, native, expected):
    raw = raw_packet()
    pin = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(probe.sys, "argv", ["probe", pin])
    monkeypatch.setattr(probe.os, "environ", {})
    for name in ("getuid", "geteuid", "getgid", "getegid"):
        monkeypatch.setattr(probe.os, name, lambda: 600)
    monkeypatch.setattr(probe.os, "getgroups", lambda: [600, 61, 80])
    monkeypatch.setattr(probe, "native_kernel_groups", lambda: native)
    entered = []
    monkeypatch.setattr(probe, "enter_read_boundary", lambda path: entered.append(path))
    monkeypatch.setattr(probe, "sealed_read", lambda path, uid: raw)
    assert probe.main() == expected
    assert bool(entered) == (expected == 0)


def test_worker_refuses_native_query_failure_before_boundary(monkeypatch):
    monkeypatch.setattr(probe.sys, "argv", ["probe", "1" * 64])
    for name in ("getuid", "geteuid", "getgid", "getegid"):
        monkeypatch.setattr(probe.os, name, lambda: 600)

    def unavailable():
        raise ValueError("Native group query unavailable")

    monkeypatch.setattr(probe, "native_kernel_groups", unavailable)
    monkeypatch.setattr(
        probe, "enter_read_boundary", lambda path: pytest.fail("entered boundary")
    )
    assert probe.main() == 1


def test_native_query_real_unprivileged():
    import sys

    if sys.platform != "darwin":
        pytest.skip("Darwin native API only")
    groups = probe.native_kernel_groups()
    assert len(groups) < probe.NATIVE_GROUP_CAPACITY
    assert all(type(g) is int and g >= 0 for g in groups)


def test_launcher_refuses_even_root_without_external_startup(monkeypatch):
    import camp_mqm_probe_launcher as launcher

    monkeypatch.setattr(launcher.os, "getuid", lambda: 0)
    monkeypatch.setattr(launcher.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        launcher.subprocess, "Popen", lambda *a, **kw: pytest.fail("unqualified spawn")
    )
    with pytest.raises(ValueError, match="pre-exec runtime closure"):
        launcher.launch("domain", SUBJECT, "1" * 64, CHALLENGE, "2" * 64)


@pytest.mark.parametrize(
    "code,limit,error",
    [
        ("import sys; sys.stdout.write('a'*8192)", 1024, "limit"),
        ("import sys; sys.stderr.write('b'*8192)", 1024, "limit"),
        (
            "import sys; sys.stdout.write('a'*600); sys.stderr.write('b'*600)",
            1024,
            "limit",
        ),
        ("import time; time.sleep(5)", 1024, "timeout"),
    ],
)
def test_bounded_collector_kills_overflow_and_timeout(code, limit, error):
    import sys

    import camp_mqm_probe_launcher as launcher

    with subprocess.Popen(
        [sys.executable, "-I", "-c", code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
    ) as proc:
        with pytest.raises(ValueError, match=error):
            launcher.collect_bounded_output(proc, timeout=0.5, limit=limit)
        assert proc.poll() is not None


def test_bounded_collector_preserves_both_channels_exactly():
    import sys

    import camp_mqm_probe_launcher as launcher

    with subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.stdout.write('ok'); sys.stderr.write('err')",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
    ) as proc:
        assert launcher.collect_bounded_output(proc, timeout=2, limit=5) == (
            b"ok",
            b"err",
            0,
        )


def test_worker_wrong_pin_distinct_from_pre_pin_failure(monkeypatch, capsys):
    raw = raw_packet()
    monkeypatch.setattr(probe.sys, "argv", ["probe", "0" * 64])
    monkeypatch.setattr(probe.os, "environ", {})
    for name in ("getuid", "geteuid", "getgid", "getegid"):
        monkeypatch.setattr(probe.os, name, lambda: 600)
    monkeypatch.setattr(probe, "native_kernel_groups", lambda: [600])
    monkeypatch.setattr(probe, "enter_read_boundary", lambda path: None)
    monkeypatch.setattr(probe, "sealed_read", lambda path, uid: raw)
    assert probe.main() == 2
    captured = capsys.readouterr()
    assert (
        captured.out == ""
        and captured.err == "REFUSED: sealed packet digest mismatch\n"
    )
    monkeypatch.setattr(probe, "native_kernel_groups", lambda: [600, 61])
    assert probe.main() == 1
    assert (
        capsys.readouterr().err
        == "REFUSED: offline packet or worker boundary invalid\n"
    )
