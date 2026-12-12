"""Process-umask isolation regression tests for the steward registry CLI (#2340)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Iterator

import pytest

from scripts import steward_registry as reg


@pytest.fixture
def synthetic_source_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript("""
            PRAGMA user_version=1;
            CREATE TABLE sources(
                tracker TEXT, id TEXT, sha TEXT, created TEXT, updated TEXT, body TEXT,
                candidates TEXT, flags TEXT, origin TEXT, current_version INTEGER,
                PRIMARY KEY(tracker, id, sha)
            );
            CREATE TABLE dispositions(
                tracker TEXT, id TEXT, sha TEXT, state TEXT, scopes TEXT, reason TEXT,
                PRIMARY KEY(tracker, id, sha)
            );
            CREATE TABLE obligations(
                id TEXT, programme TEXT, wave INTEGER, restricted INTEGER, name TEXT,
                registered_status TEXT, refreshed TEXT
            );
            INSERT INTO obligations VALUES('W1', 'WHALE', 1, 0, 'General task', 'OPEN', 't');
            """)
        body = "steward umask isolation token"
        conn.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                "1353",
                "1",
                reg.sha(body),
                "t",
                "t",
                body,
                json.dumps(["W1"]),
                "[]",
                "fixture",
                1,
            ),
        )
        conn.commit()
    return db_path


@pytest.fixture
def restore_umask() -> Iterator[None]:
    """Ensure the test process umask is always restored even if an assertion fails."""
    original = os.umask(0o022)
    os.umask(original)
    try:
        yield
    finally:
        os.umask(original)


def _owner_only_target(tmp_path: Path, name: str = "general") -> Path:
    lane_dir = tmp_path / name
    lane_dir.mkdir(mode=0o700, exist_ok=True)
    lane_dir.chmod(0o700)
    return lane_dir / "registry.sqlite3"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scripts.steward_registry", *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("parent_mask", [0o022, 0o002])
def test_cli_build_query_exact_preserve_parent_umask_and_write_owner_only_files(
    tmp_path: Path,
    synthetic_source_db: Path,
    restore_umask: None,
    parent_mask: int,
) -> None:
    _ = restore_umask
    db_path = _owner_only_target(tmp_path, f"lane_{parent_mask:o}")
    os.umask(parent_mask)

    build_proc = _run_cli(
        "--lane",
        "general",
        "--db",
        str(db_path),
        "build",
        "--source",
        str(synthetic_source_db),
    )
    assert build_proc.returncode == 0, build_proc.stderr
    assert os.umask(parent_mask) == parent_mask

    # Child process must have applied its restrictive 0o077 umask to created artifacts.
    db_mode = stat.S_IMODE(db_path.stat().st_mode)
    assert db_mode & 0o077 == 0, f"expected owner-only mode, got {oct(db_mode)}"

    search_proc = _run_cli(
        "--lane",
        "general",
        "--db",
        str(db_path),
        "search",
        "umask",
    )
    assert search_proc.returncode == 0, search_proc.stderr
    assert len(json.loads(search_proc.stdout)["rows"]) == 1
    assert os.umask(parent_mask) == parent_mask

    verify_proc = _run_cli(
        "--lane",
        "general",
        "--db",
        str(db_path),
        "verify",
    )
    assert verify_proc.returncode == 0, verify_proc.stderr
    assert json.loads(verify_proc.stdout)["source_count"] == 1
    assert os.umask(parent_mask) == parent_mask

    exact_proc = _run_cli(
        "--lane",
        "general",
        "--db",
        str(db_path),
        "exact",
        "1353",
        "1",
        reg.sha("steward umask isolation token"),
    )
    assert exact_proc.returncode == 0, exact_proc.stderr
    assert json.loads(exact_proc.stdout)["tracker"] == "1353"
    assert os.umask(parent_mask) == parent_mask


def test_cli_refusal_path_does_not_leak_umask_or_source_path(
    tmp_path: Path,
    synthetic_source_db: Path,
    restore_umask: None,
) -> None:
    _ = restore_umask
    db_path = _owner_only_target(tmp_path, "refusal")
    with closing(sqlite3.connect(synthetic_source_db)) as conn:
        conn.execute("UPDATE sources SET body=NULL WHERE tracker='1353'")
        conn.commit()

    os.umask(0o022)
    proc = _run_cli(
        "--lane",
        "general",
        "--db",
        str(db_path),
        "build",
        "--source",
        str(synthetic_source_db),
    )
    assert os.umask(0o022) == 0o022
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["status"] == "REFUSED"
    assert not proc.stderr
    assert str(synthetic_source_db) not in proc.stdout
