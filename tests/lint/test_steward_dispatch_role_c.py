"""Tests for Role C (Antigravity / Gemini) STEWARD-DISPATCH wake adapter."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from pathlib import Path
from unittest import mock

import pytest

from scripts.steward_dispatch_role_c import handle_wake


def _sample_request(attempt: str = "att-1", seq: int = 101) -> str:
    return json.dumps(
        {
            "protocol": 1,
            "role": "role-c",
            "endpoint": "agy-role-c",
            "attempt": attempt,
            "after": seq - 1,
            "through": seq,
            "events": [{"seq": seq, "kind": "COMMENT", "issue": 1714}],
            "action": "reconcile_read_only",
        }
    )


def test_handle_wake_enqueues_and_spawns_when_idle(tmp_path: Path) -> None:
    fake_agy = tmp_path / "agy"
    fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_agy.chmod(0o755)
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
    assert cmd[:4] == [
        str(fake_agy),
        "--resume",
        "7c26a6f5-f6da-4358-9af3-fb7b2170d593",
        "-p",
    ]

    conn = sqlite3.connect(str(qdir / "role_c_queue.sqlite3"))
    rows = conn.execute(
        "SELECT attempt, after_seq, through_seq, status FROM wake_queue"
    ).fetchall()
    conn.close()
    assert rows == [("att-1", 100, 101, "ENQUEUED")]


def test_handle_wake_coalesces_when_busy(tmp_path: Path) -> None:
    fake_agy = tmp_path / "agy"
    fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_agy.chmod(0o755)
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
