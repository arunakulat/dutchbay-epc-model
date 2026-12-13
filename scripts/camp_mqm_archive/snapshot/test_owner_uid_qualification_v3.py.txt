"""Independent adversarial fixtures for the synthetic census oracle."""

import copy

import owner_uid_qualification_v3 as v3
import pytest


def lane():
    return {
        "peers": {"assurance": 13, "execution": 13},
        "group_canaries": {"group-61": 13},
    }


def test_all_six_pairs_required():
    roles = {"domain", "assurance", "execution"}
    results = [
        {
            "role": r,
            "limited_pass": True,
            "observations": {
                phase: {"peers": {p: 13 for p in roles - {r}}}
                for phase in ("before", "after")
            },
        }
        for r in sorted(roles)
    ]
    assert v3.complete_census(results, True)
    for phase in ("before", "after"):
        bad = copy.deepcopy(results)
        del bad[0]["observations"][phase]["peers"]["domain"]
        assert not v3.complete_census(bad, True)
    assert not v3.complete_census(results[:-1], True)
    assert not v3.complete_census(results + [results[0]], True)


def test_zero_extra_groups_is_valid():
    state = {"peers": {"assurance": 13, "execution": 13}, "group_canaries": {}}
    assert v3.lane_isolation_ok(state, state, {"assurance", "execution"}, set(), set())
    assert not v3.lane_isolation_ok(
        state, state, {"assurance", "execution"}, set(), {61}
    )


@pytest.mark.parametrize("phase", ["before", "after"])
@pytest.mark.parametrize("kind", ["peers", "group_canaries"])
@pytest.mark.parametrize("defect", ["missing", "unexpected", "allowed", "wrong_type"])
def test_census_adverse(phase, kind, defect):
    before, after = lane(), lane()
    value = (before if phase == "before" else after)[kind]
    first = next(iter(value))
    if defect == "missing":
        del value[first]
    elif defect == "unexpected":
        value["other"] = 13
    elif defect == "allowed":
        value[first] = 0
    else:
        value[first] = True
    assert not v3.lane_isolation_ok(
        before, after, {"assurance", "execution"}, {"group-61"}, {61}
    )


@pytest.mark.parametrize(
    "code",
    [
        "import sys;sys.stdout.write('x'*4097)",
        "import sys;sys.stdout.write('x'*2048);sys.stderr.write('y'*2049)",
        "import time;time.sleep(10)",
    ],
)
def test_harness_capture_refuses_and_reaps(code):
    import subprocess
    import sys

    p = subprocess.Popen(
        [sys.executable, "-B", "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    with pytest.raises((ValueError, RuntimeError)):
        v3.collect_bounded_output(p, timeout=0.25, limit=4096)
    assert p.poll() is not None


def test_harness_capture_combined_exact_limit():
    import subprocess
    import sys

    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys;sys.stdout.write('x'*2048);sys.stderr.write('y'*2048)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    a, b, rc = v3.collect_bounded_output(p, timeout=3, limit=4096)
    assert (a, b, rc) == (b"x" * 2048, b"y" * 2048, 0)


def test_actual_worker_packet_and_result_binding():
    import hashlib
    import json

    subject, challenge = "1" * 64, "2" * 64
    raw = v3.actual_worker_packet("domain", subject, challenge)
    pin = hashlib.sha256(raw).hexdigest()
    value = {
        "status": "OFFLINE_PACKET_PROBE",
        "role": "domain",
        "account": "campmqmdomain",
        "uid": 600,
        "gid": 600,
        "packet_sha256": pin,
        "subject": subject,
        "challenge": challenge,
        "technical_review": False,
        "mutation_permitted": False,
    }
    assert v3.actual_worker_result(
        json.dumps(value).encode(),
        "domain",
        "campmqmdomain",
        600,
        pin,
        subject,
        challenge,
    )
    for field in value:
        changed = {**value, field: None}
        assert not v3.actual_worker_result(
            json.dumps(changed).encode(),
            "domain",
            "campmqmdomain",
            600,
            pin,
            subject,
            challenge,
        )


def test_duplicate_result_fields_refused():
    with pytest.raises(ValueError, match="Duplicate"):
        v3.exact_result_json(b'{"mutation_permitted":true,"mutation_permitted":false}')


def test_lane_directory_requires_group_traversal():
    import stat

    assert not v3.lane_directory_mode_ok(stat.S_IFDIR | 0o700)
    assert v3.lane_directory_mode_ok(stat.S_IFDIR | 0o710)
    assert v3.lane_directory_mode_ok(stat.S_IFDIR | 0o750)
    assert not v3.lane_directory_mode_ok(stat.S_IFDIR | 0o770)
    assert not v3.lane_directory_mode_ok(stat.S_IFDIR | 0o755)


def test_fixed_negative_census_requires_every_direction_and_positive_control():
    peers = {"assurance", "execution"}
    row = {
        "packet": 0,
        "peers": {p: 13 for p in peers},
        "unrelated": 0,
        "write": 0,
        "tcp": 0,
        "unix": 0,
    }
    observed = {
        "before": row,
        "after": {**row, **{k: 1 for k in ("unrelated", "write", "tcp", "unix")}},
    }
    assert v3.fixed_negative_ok(observed, peers)
    for phase in ("before", "after"):
        for key in row:
            bad = copy.deepcopy(observed)
            del bad[phase][key]
            assert not v3.fixed_negative_ok(bad, peers)
    for key in ("unrelated", "write", "tcp", "unix"):
        bad = copy.deepcopy(observed)
        bad["after"][key] = 0
        assert not v3.fixed_negative_ok(bad, peers)
        bad = copy.deepcopy(observed)
        bad["before"][key] = 13
        assert not v3.fixed_negative_ok(bad, peers)
    bad = copy.deepcopy(observed)
    bad["after"]["peers"]["execution"] = 0
    assert not v3.fixed_negative_ok(bad, peers)


def test_cleanup_checks_every_lane_and_preserves_changed_objects(tmp_path):
    import hashlib
    import os

    entries = []
    paths = []
    for role in ("domain", "assurance", "execution"):
        path = tmp_path / role
        raw = role.encode()
        path.write_bytes(raw)
        path.chmod(0o440)
        st = path.stat()
        entries.append(
            {
                "role": role,
                "path": str(path),
                "dev": st.st_dev,
                "ino": st.st_ino,
                "uid": os.getuid(),
                "gid": st.st_gid,
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
        paths.append(path)
    paths[0].unlink()
    paths[0].write_bytes(b"replacement")
    paths[1].unlink()
    journal = tmp_path / "journal"
    journal.mkdir()
    result = v3.cleanup_fixed_packets(entries, journal)
    assert [r["status"] for r in result] == ["CHANGED_PRESERVED", "ABSENT", "REMOVED"]
    assert paths[0].read_bytes() == b"replacement"
    assert not paths[2].exists()


def test_journal_create_never_overwrites(tmp_path):
    p = tmp_path / "intent.json"
    v3.persist_record(p, {"first": 1})
    with pytest.raises(FileExistsError):
        v3.persist_record(p, {"first": 2})
    assert v3.exact_result_json(p.read_bytes()) == {"first": 1}


def test_wrong_pin_oracle_requires_specific_digest_result():
    assert v3.wrong_pin_result(b"", b"REFUSED: sealed packet digest mismatch\n", 2)
    assert not v3.wrong_pin_result(
        b"", b"REFUSED: offline packet or worker boundary invalid\n", 1
    )
    assert not v3.wrong_pin_result(b"", b"REFUSED: sealed packet digest mismatch\n", 1)
    assert not v3.wrong_pin_result(
        b"unexpected", b"REFUSED: sealed packet digest mismatch\n", 2
    )


def test_deferred_signal_during_spawn_always_reaches_collector(monkeypatch):
    import signal

    interrupt = v3.DeferredInterrupt()
    called = []
    marker = object()

    def spawn(*args, **kwargs):
        interrupt.record(signal.SIGTERM, None)
        return marker

    def collect(p, **kw):
        assert p is marker
        called.append(True)
        return b"", b"", 0

    monkeypatch.setattr(v3.subprocess, "Popen", spawn)
    monkeypatch.setattr(v3, "collect_bounded_output", collect)
    with pytest.raises(InterruptedError):
        v3.supervised_fixed_child(["fake"], {}, 600, interrupt)
    assert called == [True]


def test_cleanup_replacement_at_rename_is_restored_not_deleted(tmp_path, monkeypatch):
    import hashlib
    import os

    path = tmp_path / "domain"
    path.write_bytes(b"original")
    path.chmod(0o440)
    st = path.stat()
    entry = {
        "role": "domain",
        "path": str(path),
        "dev": st.st_dev,
        "ino": st.st_ino,
        "uid": os.getuid(),
        "gid": st.st_gid,
        "size": st.st_size,
        "sha256": hashlib.sha256(b"original").hexdigest(),
    }
    journal = tmp_path / "journal"
    journal.mkdir()
    rename = os.rename

    def replace_then_move(src, dst):
        path.unlink()
        path.write_bytes(b"replacement")
        rename(src, dst)

    monkeypatch.setattr(v3.os, "rename", replace_then_move)
    result = v3.cleanup_fixed_packets([entry], journal)
    assert result[0]["status"] == "CHANGED_RESTORED"
    assert path.read_bytes() == b"replacement"
