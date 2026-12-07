"""Role C (Antigravity / Gemini) wake-enqueue adapter for STEWARD-DISPATCH (#2209).

Reads one STEWARD-DISPATCH v1 JSON request on stdin, durably enqueues the
(after, through, events) metadata in a private SQLite queue, coalesces while
busy via flock, and spawns ``agy --resume <session_id> -p <fixed_prompt>``
without passing raw comment bodies or executable commands.
"""

from __future__ import annotations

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
    Path.home()
    / "Library"
    / "Application Support"
    / "DutchBay"
    / "STEWARD-DISPATCH"
    / "role-c-queue"
)


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _init_queue_db(db_path: Path) -> sqlite3.Connection:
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
        if type(seq) is not int or not isinstance(kind, str) or type(issue) is not int:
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


def _fixed_reconcile_prompt(after_seq: int, through_seq: int, issues: list[int]) -> str:
    issue_list = ", ".join(f"#{i}" for i in sorted(set(issues)))
    return (
        f"STEWARD-DISPATCH reconcile_read_only: new tracker events arrived "
        f"(seq {after_seq}..{through_seq} on {issue_list}). "
        "Read unread events via scripts.steward_persist --consumer role-c, "
        "reconcile tracker state, and acknowledge reconciled seq IDs."
    )


def handle_wake(
    raw_stdin: str,
    *,
    queue_dir: Path = DEFAULT_QUEUE_DIR,
    agy_bin: str = DEFAULT_AGY_BIN,
    session_id: str = DEFAULT_SESSION_ID,
) -> dict[str, Any]:
    """Validate, durably enqueue, and spawn/coalesce Role C wake."""
    req = _validate_request(raw_stdin)
    _ensure_private_dir(queue_dir)
    db_path = queue_dir / "role_c_queue.sqlite3"
    lock_path = queue_dir / "role_c_worker.lock"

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

    # Non-blocking flock check: if worker is already active, coalesce (stay ENQUEUED).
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

    if not busy and Path(agy_bin).is_file():
        issues = [ev["issue"] for ev in req["events"]]
        prompt = _fixed_reconcile_prompt(req["after"], req["through"], issues)
        subprocess.Popen(
            [agy_bin, "--resume", session_id, "-p", prompt, "--output-format", "json"],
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


def main() -> int:
    """CLI entrypoint for STEWARD-DISPATCH Role C wake adapter."""
    try:
        receipt = handle_wake(sys.stdin.read())
    except Exception as exc:
        sys.stderr.write(f"steward_dispatch_role_c error: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(receipt, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
