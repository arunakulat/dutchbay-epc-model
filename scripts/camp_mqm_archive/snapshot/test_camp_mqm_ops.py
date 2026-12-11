import json
import os
import subprocess
import sys
from pathlib import Path

import camp_mqm as core
import camp_mqm_ops as ops
import pytest


def car(n, risk="R2", paths=None):
    return {"pr": n, "head": str(n) * 40, "risk": risk, "paths": paths or [f"file{n}"]}


def test_train_accepts_two_disjoint_cars():
    ops.train_shape([car(1), car(2, "R3")])


@pytest.mark.parametrize(
    "cars",
    [
        [car(1)],
        [car(1, "R3"), car(2, "R3")],
        [car(1), car(2, paths=["file1"])],
        [car(1), car(1)],
        [car(1), car(2), car(3), car(4)],
    ],
)
def test_train_rejects_bad_shape(cars):
    with pytest.raises(core.Blocked):
        ops.train_shape(cars)


def test_local_activation_missing(tmp_path: Path):
    with pytest.raises(core.Blocked, match="activation missing"):
        core.local_activation(tmp_path)


def test_local_activation_wrong_schema(tmp_path: Path):
    (tmp_path / "activation.json").write_text("{}")
    with pytest.raises(core.Blocked, match="Invalid activation"):
        core.local_activation(tmp_path)


def test_action_packet_blocks_missing_authority(monkeypatch, tmp_path):
    monkeypatch.setattr(ops, "STATE", tmp_path)
    with pytest.raises(core.Blocked):
        ops.approval({"schema": "camp-mqm.action.v1", "action": "cleanup"}, "cleanup")
    with pytest.raises(core.Blocked):
        ops.approval({"schema": ops.ACTION_SCHEMA, "action": "cleanup"}, "cleanup")


def test_unknown_action(tmp_path):
    path = tmp_path / "packet.json"
    ops.write_json(path, {"action": "unknown"})
    with pytest.raises(core.Blocked, match="Advisory-only"):
        ops.execute_action(path)
    assert path.read_bytes() == core.canonical({"action": "unknown"}) + b"\n"


def test_atomic_json(tmp_path):
    path = tmp_path / "x.json"
    ops.write_json(path, {"a": 1})
    assert ops.read_json(path) == {"a": 1}
    assert not path.with_name("x.json.tmp").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def _fake_queue(repo, generation=1):
    return {"repo": repo, "open": generation}


def test_queue_generic_writer_refused(tmp_path):
    path = tmp_path / "queue.json"
    with pytest.raises(core.Blocked, match="requires observe_queues"):
        ops.write_json(path, {"generation": 1})
    assert not path.exists()


def test_queue_reentrant_poll_refused_before_collection(tmp_path, monkeypatch):
    calls = []

    def inventory(repo):
        calls.append(repo)
        if len(calls) == 1:
            with pytest.raises(core.Blocked, match="Another process owns"):
                ops.observe_queues(tmp_path)
        return _fake_queue(repo)

    monkeypatch.setattr(core, "inventory", inventory)
    assert ops.observe_queues(tmp_path)[1]
    assert calls == [core.EPC, core.RAG]


def test_queue_replace_interleaving_refused(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(core, "inventory", _fake_queue)
    assert ops.observe_queues(tmp_path)[1]
    real_replace = os.replace
    attempts = []

    def replace(src, dst, *args, **kwargs):
        if dst == "queue.json":
            with pytest.raises(core.Blocked, match="Another process owns"):
                ops.observe_queues(tmp_path)
            attempts.append("refused")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(core, "inventory", lambda repo: _fake_queue(repo, 2))
    assert ops.observe_queues(tmp_path)[1]
    assert attempts == ["refused"]
    assert all(x["open"] == 2 for x in json.loads(path.read_text())["queues"])


def test_queue_separate_process_lock(tmp_path, monkeypatch):
    # Real separate process, never calls gh; it must fail before inventory.
    child = """
import sys
from pathlib import Path
import camp_mqm as core
import camp_mqm_ops as ops
def forbidden(repo):
    raise AssertionError("contender collected a stale observation")
core.inventory = forbidden
try:
    ops.observe_queues(Path(sys.argv[1]))
except core.Blocked as exc:
    assert "Another process owns" in str(exc)
else:
    raise AssertionError("competing writer admitted")
"""
    calls = []

    def inventory(repo):
        calls.append(repo)
        if len(calls) == 1:
            result = subprocess.run(
                [sys.executable, "-B", "-c", child, str(tmp_path)],
                cwd=Path(ops.__file__).resolve().parent,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert result.returncode == 0, result.stderr
        return _fake_queue(repo)

    monkeypatch.setattr(core, "inventory", inventory)
    assert ops.observe_queues(tmp_path)[1]
    assert calls == [core.EPC, core.RAG]


@pytest.mark.parametrize("changed", [False, True])
def test_queue_detects_prior_version_change_even_if_unchanged(
    tmp_path, monkeypatch, changed
):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(core, "inventory", _fake_queue)
    ops.observe_queues(tmp_path)
    newer = (
        core.canonical(
            {
                "at": core.now(),
                "queues": [_fake_queue(r, 7) for r in (core.EPC, core.RAG)],
            }
        )
        + b"\n"
    )

    def inventory(repo):
        if repo == core.EPC:
            path.write_bytes(newer)
        return _fake_queue(repo, 2 if changed else 1)

    monkeypatch.setattr(core, "inventory", inventory)
    with pytest.raises(core.Blocked, match="Queue version changed"):
        ops.observe_queues(tmp_path)
    assert path.read_bytes() == newer


def test_queue_rechecks_version_after_staging(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(core, "inventory", _fake_queue)
    ops.observe_queues(tmp_path)
    newer = (
        core.canonical(
            {
                "at": core.now(),
                "queues": [_fake_queue(r, 7) for r in (core.EPC, core.RAG)],
            }
        )
        + b"\n"
    )
    real_write = core.journal_bytes

    def write(fd, data):
        real_write(fd, data)
        path.write_bytes(newer)

    monkeypatch.setattr(core, "journal_bytes", write)
    monkeypatch.setattr(core, "inventory", lambda repo: _fake_queue(repo, 2))
    with pytest.raises(core.Blocked, match="Queue version changed"):
        ops.observe_queues(tmp_path)
    assert path.read_bytes() == newer
    assert not list(tmp_path.glob(".queue.json.*.tmp"))


def test_queue_same_bytes_new_inode_detected(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(core, "inventory", _fake_queue)
    ops.observe_queues(tmp_path)
    prior = path.read_bytes()

    def inventory(repo):
        if repo == core.EPC:
            replacement = tmp_path / "replacement"
            replacement.write_bytes(prior)
            os.replace(replacement, path)
        return _fake_queue(repo)

    monkeypatch.setattr(core, "inventory", inventory)
    with pytest.raises(core.Blocked, match="Queue version changed"):
        ops.observe_queues(tmp_path)
    assert path.read_bytes() == prior


@pytest.mark.parametrize("raw", [b"not json", b"{}", b'{"at":"t","queues":{}}'])
def test_queue_malformed_prior_preserved(tmp_path, monkeypatch, raw):
    path = tmp_path / "queue.json"
    path.write_bytes(raw)

    def forbidden(repo):
        pytest.fail("invalid snapshot admitted collection")

    monkeypatch.setattr(core, "inventory", forbidden)
    with pytest.raises((core.Blocked, ValueError)):
        ops.observe_queues(tmp_path)
    assert path.read_bytes() == raw


def test_queue_oversize_prior_preserved(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    raw = b"x" * (ops.MAX_PACKET_BYTES + 1)
    path.write_bytes(raw)

    def forbidden(repo):
        pytest.fail("oversized prior admitted collection")

    monkeypatch.setattr(core, "inventory", forbidden)
    with pytest.raises(core.Blocked, match="oversized"):
        ops.observe_queues(tmp_path)
    assert path.read_bytes() == raw


def test_queue_oversize_new_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        core, "inventory", lambda repo: {"x": "a" * ops.MAX_PACKET_BYTES}
    )
    with pytest.raises(core.Blocked, match="capture limit"):
        ops.observe_queues(tmp_path)
    assert not (tmp_path / "queue.json").exists()


def test_queue_interrupted_stage_releases_lock(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(core, "inventory", _fake_queue)
    ops.observe_queues(tmp_path)
    before = path.read_bytes()
    real_write = core.journal_bytes

    def interrupt(fd, data):
        real_write(fd, data)
        raise KeyboardInterrupt

    monkeypatch.setattr(core, "journal_bytes", interrupt)
    monkeypatch.setattr(core, "inventory", lambda repo: _fake_queue(repo, 2))
    with pytest.raises(KeyboardInterrupt):
        ops.observe_queues(tmp_path)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".queue.json.*.tmp"))
    monkeypatch.setattr(core, "journal_bytes", real_write)
    assert ops.observe_queues(tmp_path)[1]


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_queue_lock_refuses_alias(tmp_path, monkeypatch, kind):
    sentinel = tmp_path / "sentinel"
    sentinel.write_bytes(b"unchanged")
    lock = tmp_path / "queue-observation.lock"
    if kind == "symlink":
        lock.symlink_to(sentinel)
    else:
        os.link(sentinel, lock)

    def forbidden(repo):
        pytest.fail("unsafe lock admitted collection")

    monkeypatch.setattr(core, "inventory", forbidden)
    with pytest.raises((core.Blocked, OSError)):
        ops.observe_queues(tmp_path)
    assert sentinel.read_bytes() == b"unchanged"
    assert not (tmp_path / "queue.json").exists()
