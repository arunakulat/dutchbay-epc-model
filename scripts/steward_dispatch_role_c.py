"""Role C (Antigravity / Gemini) wake-enqueue adapter for STEWARD-DISPATCH (#2209).

Reads one STEWARD-DISPATCH v1 JSON request on stdin, durably enqueues the
(after, through, events) metadata in a private SQLite queue, coalesces while
busy via a worker-held flock, and spawns a detached worker loop that drains
the queue by invoking ``agy --resume <session_id> -p <fixed_prompt>`` without
passing raw comment bodies or executable commands.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Final

PROTOCOL_VERSION: Final[int] = 1
ROLE: Final[str] = "role-c"
ACTION: Final[str] = "reconcile_read_only"
DEFAULT_SESSION_ID: Final[str] = "7c26a6f5-f6da-4358-9af3-fb7b2170d593"
DEFAULT_AGY_BIN: Final[str] = "/opt/homebrew/bin/agy"
DEFAULT_QUEUE_DIR: Final[Path] = (
    Path.home() / ".local" / "state" / "steward-dispatch-role-c"
)


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing symlink queue_dir: {path}")
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _init_queue_db(db_path: Path) -> sqlite3.Connection:
    if db_path.is_symlink():
        raise ValueError(f"refusing symlink db_path: {db_path}")
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wake_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt TEXT NOT NULL UNIQUE,
            endpoint TEXT NOT NULL,
            after_seq INTEGER NOT NULL,
            through_seq INTEGER NOT NULL,
            events_json TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at REAL NOT NULL,
            worker_pid INTEGER
        )
        """)
    os.chmod(db_path, 0o600)
    return conn


def _validate_request(raw: str) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("request must be a JSON object")
    if data.get("protocol") != PROTOCOL_VERSION:
        raise ValueError("unsupported protocol")
    if data.get("role") != ROLE:
        raise ValueError("unexpected role")
    if data.get("action") != ACTION:
        raise ValueError("unexpected action")
    endpoint = data.get("endpoint")
    attempt = data.get("attempt")
    if not isinstance(endpoint, str) or not endpoint:
        raise ValueError("invalid endpoint")
    if not isinstance(attempt, str) or not attempt:
        raise ValueError("invalid attempt")
    after_seq = data.get("after")
    through_seq = data.get("through")
    if (
        type(after_seq) is not int
        or type(through_seq) is not int
        or through_seq < after_seq
    ):
        raise ValueError("invalid sequence bounds")
    events = data.get("events")
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    sanitized_events: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            raise ValueError("event must be an object")
        seq = ev.get("seq")
        kind = ev.get("kind")
        issue = ev.get("issue")
        if (
            type(seq) is not int
            or not isinstance(kind, str)
            or (issue is not None and type(issue) is not int)
        ):
            raise ValueError("invalid event metadata")
        sanitized_events.append({"seq": seq, "kind": kind, "issue": issue})
    return {
        "protocol": PROTOCOL_VERSION,
        "role": ROLE,
        "endpoint": endpoint,
        "attempt": attempt,
        "after": after_seq,
        "through": through_seq,
        "events": sanitized_events,
    }


def _fixed_reconcile_prompt(
    after_seq: int, through_seq: int, issues: list[int | None]
) -> str:
    int_issues = sorted({i for i in issues if type(i) is int})
    scope = (
        ", ".join(f"#{i}" for i in int_issues) if int_issues else "lifecycle/gap events"
    )
    return (
        f"STEWARD-DISPATCH reconcile_read_only: new tracker events arrived "
        f"(seq {after_seq}..{through_seq} on {scope}). "
        "Read unread events via scripts.steward_persist --consumer role-c, "
        "reconcile tracker state, and acknowledge reconciled seq IDs."
    )


def _require_executable(agy_bin: str) -> None:
    p = Path(agy_bin)
    if not p.is_file() or not os.access(p, os.X_OK):
        raise FileNotFoundError(f"agy binary missing or not executable: {agy_bin}")


def handle_wake(
    raw_stdin: str,
    *,
    queue_dir: Path = DEFAULT_QUEUE_DIR,
    agy_bin: str = DEFAULT_AGY_BIN,
    session_id: str = DEFAULT_SESSION_ID,
) -> dict[str, Any]:
    """Validate, durably enqueue, and spawn/coalesce Role C worker loop."""
    req = _validate_request(raw_stdin)
    _require_executable(agy_bin)
    _ensure_private_dir(queue_dir)
    db_path = queue_dir / "role_c_queue.sqlite3"
    lock_path = queue_dir / "role_c_worker.lock"
    if lock_path.is_symlink():
        raise ValueError(f"refusing symlink lock_path: {lock_path}")

    conn = _init_queue_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT OR IGNORE INTO wake_queue
            (attempt, endpoint, after_seq, through_seq, events_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'ENQUEUED', ?)
            """,
            (
                req["attempt"],
                req["endpoint"],
                req["after"],
                req["through"],
                json.dumps(req["events"], separators=(",", ":")),
                time.time(),
            ),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()

    # Non-blocking flock check: if worker-loop is active, coalesce (stay ENQUEUED).
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            busy = False
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except BlockingIOError:
            busy = True
    finally:
        os.close(lock_fd)

    if not busy:
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker-loop",
                "--queue-dir",
                str(queue_dir),
                "--agy-bin",
                agy_bin,
                "--session-id",
                session_id,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    return {
        "protocol": PROTOCOL_VERSION,
        "role": ROLE,
        "endpoint": req["endpoint"],
        "attempt": req["attempt"],
        "status": "accepted",
    }


def run_worker_loop(
    *,
    queue_dir: Path = DEFAULT_QUEUE_DIR,
    agy_bin: str = DEFAULT_AGY_BIN,
    session_id: str = DEFAULT_SESSION_ID,
) -> int:
    """Hold worker flock and drain ENQUEUED rows serially."""
    _ensure_private_dir(queue_dir)
    lock_path = queue_dir / "role_c_worker.lock"
    if lock_path.is_symlink():
        raise ValueError(f"refusing symlink lock_path: {lock_path}")
    db_path = queue_dir / "role_c_queue.sqlite3"
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            pid = os.getpid()
            # Quarantine ambiguous execution; never replay or overtake it automatically.
            conn = _init_queue_db(db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE wake_queue SET status = 'AMBIGUOUS' WHERE status = 'RUNNING'"
                )
                conn.execute("COMMIT")
                if conn.execute(
                    "SELECT 1 FROM wake_queue WHERE status = 'AMBIGUOUS' LIMIT 1"
                ).fetchone():
                    return 75
            finally:
                conn.close()

            while True:
                conn = _init_queue_db(db_path)
                try:
                    row = conn.execute(
                        "SELECT id, after_seq, through_seq, events_json FROM wake_queue "
                        "WHERE status = 'ENQUEUED' ORDER BY id ASC LIMIT 1"
                    ).fetchone()
                    if row is None:
                        break
                    row_id, after_seq, through_seq, events_json = row
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        "UPDATE wake_queue SET status = 'RUNNING', worker_pid = ? WHERE id = ?",
                        (pid, row_id),
                    )
                    conn.execute("COMMIT")
                finally:
                    conn.close()

                final_status = "AMBIGUOUS"
                try:
                    events = json.loads(events_json)
                    issues = [ev.get("issue") for ev in events]
                    prompt = _fixed_reconcile_prompt(after_seq, through_seq, issues)
                    proc = subprocess.run(
                        [
                            agy_bin,
                            "--resume",
                            session_id,
                            "-p",
                            prompt,
                            "--print-timeout",
                            "0",
                            "--output-format",
                            "stream-json",
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                    if proc.returncode == 0:
                        final_status = "DONE"
                except Exception:
                    final_status = "AMBIGUOUS"
                conn = _init_queue_db(db_path)
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        "UPDATE wake_queue SET status = ? WHERE id = ?",
                        (final_status, row_id),
                    )
                    conn.execute("COMMIT")
                finally:
                    conn.close()
                if final_status == "AMBIGUOUS":
                    return 75

            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            # Re-check after unlock to close lost-wakeup TOCTOU race with handle_wake.
            conn = _init_queue_db(db_path)
            try:
                pending = conn.execute(
                    "SELECT 1 FROM wake_queue WHERE status = 'ENQUEUED' LIMIT 1"
                ).fetchone()
            finally:
                conn.close()
            if pending is None:
                break
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for STEWARD-DISPATCH Role C wake adapter."""
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="STEWARD-DISPATCH Role C wake-enqueue adapter"
    )
    parser.add_argument(
        "--worker-loop", action="store_true", help="Run detached queue drain loop"
    )
    parser.add_argument("--queue-dir", type=Path, default=DEFAULT_QUEUE_DIR)
    parser.add_argument("--agy-bin", default=DEFAULT_AGY_BIN)
    parser.add_argument("--session-id", default=DEFAULT_SESSION_ID)
    args = parser.parse_args(argv)
    try:
        if args.worker_loop:
            return run_worker_loop(
                queue_dir=args.queue_dir,
                agy_bin=args.agy_bin,
                session_id=args.session_id,
            )
        receipt = handle_wake(
            sys.stdin.read(),
            queue_dir=args.queue_dir,
            agy_bin=args.agy_bin,
            session_id=args.session_id,
        )
    except Exception as exc:
        sys.stderr.write(f"steward_dispatch_role_c error: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(receipt, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
