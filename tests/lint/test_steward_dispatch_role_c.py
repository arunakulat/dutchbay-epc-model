"""Tests for Role C (Antigravity / Gemini) STEWARD-DISPATCH wake adapter."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from pathlib import Path
from unittest import mock

import pytest

from scripts.steward_dispatch_role_c import handle_wake, run_worker_loop


def _sample_request(
    attempt: str = "att-1", seq: int = 101, issue: int | None = 1714
) -> str:
    return json.dumps(
        {
            "protocol": 1,
            "role": "role-c",
            "endpoint": "agy-role-c",
            "attempt": attempt,
            "after": seq - 1,
            "through": seq,
            "events": [
                {
                    "seq": seq,
                    "kind": "COMMENT" if issue else "MONITORING_GAP",
                    "issue": issue,
                }
            ],
            "action": "reconcile_read_only",
        }
    )


def _fake_agy(tmp_path: Path, executable: bool = True) -> Path:
    p = tmp_path / "agy"
    p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    p.chmod(0o755 if executable else 0o644)
    return p


def test_handle_wake_enqueues_and_spawns_worker_loop(tmp_path: Path) -> None:
    fake_agy = _fake_agy(tmp_path)
    qdir = tmp_path / "q"

    with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen") as popen:
        receipt = handle_wake(_sample_request(), queue_dir=qdir, agy_bin=str(fake_agy))

    assert receipt == {
        "protocol": 1,
        "role": "role-c",
        "endpoint": "agy-role-c",
        "attempt": "att-1",
        "status": "accepted",
    }
    popen.assert_called_once()
    cmd = popen.call_args[0][0]
    assert "--worker-loop" in cmd

    conn = sqlite3.connect(str(qdir / "role_c_queue.sqlite3"))
    rows = conn.execute(
        "SELECT attempt, after_seq, through_seq, status FROM wake_queue"
    ).fetchall()
    conn.close()
    assert rows == [("att-1", 100, 101, "ENQUEUED")]


def test_handle_wake_accepts_null_issue_gap_events(tmp_path: Path) -> None:
    fake_agy = _fake_agy(tmp_path)
    qdir = tmp_path / "q"
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen"):
        receipt = handle_wake(
            _sample_request("att-gap", 105, issue=None),
            queue_dir=qdir,
            agy_bin=str(fake_agy),
        )
    assert receipt["status"] == "accepted"


def test_handle_wake_refuses_missing_or_non_executable_agy(tmp_path: Path) -> None:
    qdir = tmp_path / "q"
    with pytest.raises(FileNotFoundError):
        handle_wake(
            _sample_request(), queue_dir=qdir, agy_bin=str(tmp_path / "missing-agy")
        )
    non_exec = _fake_agy(tmp_path, executable=False)
    with pytest.raises(FileNotFoundError):
        handle_wake(_sample_request(), queue_dir=qdir, agy_bin=str(non_exec))


def test_handle_wake_coalesces_when_busy(tmp_path: Path) -> None:
    fake_agy = _fake_agy(tmp_path)
    qdir = tmp_path / "q"
    qdir.mkdir(mode=0o700)
    lock_fd = os.open(str(qdir / "role_c_worker.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen") as popen:
            receipt = handle_wake(
                _sample_request("att-busy", 102), queue_dir=qdir, agy_bin=str(fake_agy)
            )
        assert receipt["status"] == "accepted"
        popen.assert_not_called()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def test_run_worker_loop_drains_queue_with_recruit_flags(tmp_path: Path) -> None:
    fake_agy = _fake_agy(tmp_path)
    qdir = tmp_path / "q"
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen"):
        handle_wake(
            _sample_request("att-1", 101), queue_dir=qdir, agy_bin=str(fake_agy)
        )
        handle_wake(
            _sample_request("att-2", 102, issue=None),
            queue_dir=qdir,
            agy_bin=str(fake_agy),
        )

    with mock.patch("scripts.steward_dispatch_role_c.subprocess.run") as run_mock:
        run_mock.return_value.returncode = 0
        rc = run_worker_loop(
            queue_dir=qdir, agy_bin=str(fake_agy), session_id="sess-123"
        )

    assert rc == 0
    assert run_mock.call_count == 2
    first_cmd = run_mock.call_args_list[0][0][0]
    assert first_cmd[:3] == [str(fake_agy), "--resume", "sess-123"]
    assert "--print-timeout" in first_cmd and "0" in first_cmd
    assert "--output-format" in first_cmd and "stream-json" in first_cmd

    conn = sqlite3.connect(str(qdir / "role_c_queue.sqlite3"))
    statuses = conn.execute(
        "SELECT attempt, status FROM wake_queue ORDER BY id ASC"
    ).fetchall()
    conn.close()
    assert statuses == [("att-1", "DONE"), ("att-2", "DONE")]


def test_handle_wake_refuses_symlinks(tmp_path: Path) -> None:
    fake_agy = _fake_agy(tmp_path)
    target = tmp_path / "real"
    target.mkdir()
    sym_dir = tmp_path / "sym_q"
    sym_dir.symlink_to(target)
    with pytest.raises(ValueError, match="refusing symlink"):
        handle_wake(_sample_request(), queue_dir=sym_dir, agy_bin=str(fake_agy))


def test_handle_wake_rejects_invalid_role(tmp_path: Path) -> None:
    bad = json.dumps(
        {
            "protocol": 1,
            "role": "role-a",
            "endpoint": "x",
            "attempt": "a",
            "after": 1,
            "through": 2,
            "events": [],
            "action": "reconcile_read_only",
        }
    )
    with pytest.raises(ValueError, match="unexpected role"):
        handle_wake(bad, queue_dir=tmp_path / "q")


@pytest.mark.parametrize("prior", ["RUNNING", "AMBIGUOUS"])
def test_ambiguous_recovery_blocks_replay_and_overtaking(tmp_path, prior):
    agy = _fake_agy(tmp_path)
    q = tmp_path / "q"
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen"):
        handle_wake(_sample_request("old"), queue_dir=q, agy_bin=str(agy))
        handle_wake(_sample_request("new", 102), queue_dir=q, agy_bin=str(agy))
    with sqlite3.connect(q / "role_c_queue.sqlite3") as db:
        db.execute("UPDATE wake_queue SET status=? WHERE attempt=?", (prior, "old"))
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.run") as run:
        assert run_worker_loop(queue_dir=q, agy_bin=str(agy)) == 75
        run.assert_not_called()
    with sqlite3.connect(q / "role_c_queue.sqlite3") as db:
        assert db.execute("SELECT status FROM wake_queue ORDER BY id").fetchall() == [
            ("AMBIGUOUS",),
            ("ENQUEUED",),
        ]


def test_nonzero_exit_is_ambiguous_and_stops_queue(tmp_path):
    agy = _fake_agy(tmp_path)
    q = tmp_path / "q"
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen"):
        handle_wake(_sample_request("old"), queue_dir=q, agy_bin=str(agy))
        handle_wake(_sample_request("new", 102), queue_dir=q, agy_bin=str(agy))
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.run") as run:
        run.return_value.returncode = 1
        assert run_worker_loop(queue_dir=q, agy_bin=str(agy)) == 75
        assert run.call_count == 1
