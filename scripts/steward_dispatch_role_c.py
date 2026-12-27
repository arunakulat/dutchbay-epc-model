"""Fail-closed Role C wake qualification adapter (#2268).

Transport acceptance is durable enqueue, not reconciliation. This adapter is
restricted to a private synthetic qualification root until a real recipient,
workspace boundary and external custody are independently qualified. It never
registers a production route or writes the canonical STEWARD journal.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

PROTOCOL_VERSION: Final = 1  # arch01: role-c IPC protocol version
ROLE: Final = "role-c"
ACTION: Final = "reconcile_read_only"
KINDS: Final = frozenset(
    {
        "CREATED",
        "EDITED",
        "DELETED_OR_HIDDEN",
        "ANCHOR_MISSING",
        "MONITORING_GAP",
        "RECOVERED",
    }
)
DENIES: Final = frozenset(
    {
        "write_file(*)",
        "command(*)",
        "unsandboxed(*)",
        "read_url(*)",
        "execute_url(*)",
        "download_url(*)",
        "mcp(*)",
    }
)
MAX_STREAM: Final = 2_000_000  # arch01: operational IPC stream byte limit (2 MB)
BUSY: Final = 75  # arch01: EX_TEMPFAIL sysexits.h retryable busy exit code


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def parse(raw: bytes | str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate JSON key")
            out[key] = value
        return out

    def reject(value: str) -> Any:
        raise ValueError("nonfinite JSON: " + value)

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=reject)


def _private(path: Path, *, directory: bool = False) -> Path:
    if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
        raise ValueError("canonical absolute private path required")
    st = path.stat()
    correct = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    if not correct or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("private owned path required")
    return path


@dataclass(frozen=True)
class Recipient:
    """Explicit immutable synthetic profile; never inferred from Desktop IDs."""

    profile: Path
    profile_sha256: str
    root: Path
    identity: str
    session: str
    model: str
    effort: str
    executable: Path
    executable_sha256: str
    workspace: Path
    settings: Path
    settings_sha256: str
    fixture: Path
    fixture_sha256: str
    custody_lock: Path

    @classmethod
    def load(cls, profile: Path, sha256: str) -> Recipient:
        raw = _private(profile).read_bytes()
        if digest(raw) != sha256:
            raise ValueError("profile digest mismatch")
        d = parse(raw)
        expected = {
            "scope",
            "root",
            "identity",
            "session",
            "model",
            "effort",
            "executable",
            "executable_sha256",
            "workspace",
            "settings",
            "settings_sha256",
            "fixture",
            "fixture_sha256",
            "custody_lock",
        }
        if (
            not isinstance(d, dict)
            or set(d) != expected
            or any(type(v) is not str for v in d.values())
            or d["scope"] != "synthetic-only"
        ):
            raise ValueError(
                "only explicit synthetic qualification profiles are enabled"
            )
        r = cls(
            profile,
            sha256,
            Path(d["root"]),
            d["identity"],
            d["session"],
            d["model"],
            d["effort"],
            Path(d["executable"]),
            d["executable_sha256"],
            Path(d["workspace"]),
            Path(d["settings"]),
            d["settings_sha256"],
            Path(d["fixture"]),
            d["fixture_sha256"],
            Path(d["custody_lock"]),
        )
        r.verify()
        return r

    def verify(self) -> None:
        if digest(_private(self.profile).read_bytes()) != self.profile_sha256:
            raise ValueError("profile changed")
        _private(self.root, directory=True)
        for p in (
            self.profile,
            self.workspace,
            self.settings,
            self.fixture,
            self.custody_lock,
        ):
            if not p.is_relative_to(self.root):
                raise ValueError("qualification path escapes root")
        _private(self.workspace, directory=True)
        for p in (self.settings, self.fixture, self.custody_lock):
            _private(p)
        if not self.fixture.is_relative_to(self.workspace):
            raise ValueError("fixture outside workspace")
        if self.custody_lock.is_relative_to(self.workspace):
            raise ValueError("custody lock must be external to recipient workspace")
        if str(uuid.UUID(self.session)) != self.session or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,128}", self.identity
        ):
            raise ValueError("explicit recipient identity required")
        if self.effort not in {"medium", "high"} or not self.model.endswith(
            "-" + self.effort
        ):
            raise ValueError("medium/high model-effort binding required")
        p = self.executable
        if not p.is_absolute() or p.is_symlink() or p.resolve() != p:
            raise ValueError("canonical non-symlink executable required")
        st = p.stat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid not in (0, os.getuid())
            or st.st_mode & 0o022
            or not os.access(p, os.X_OK)
        ):
            raise ValueError("trusted executable required")
        if (
            digest(p.read_bytes()) != self.executable_sha256
            or digest(self.settings.read_bytes()) != self.settings_sha256
            or digest(self.fixture.read_bytes()) != self.fixture_sha256
        ):
            raise ValueError("recipient executable/settings/fixture drift")
        s = parse(self.settings.read_bytes())
        if (
            not isinstance(s, dict)
            or s.get("toolPermission") != "request-review"
            or s.get("agentMode") != "plan"
            or s.get("enableTerminalSandbox") is not True
            or s.get("allowNonWorkspaceAccess") is not False
            or s.get("trustedWorkspaces") != [str(self.workspace)]
        ):
            raise ValueError("explicit isolation settings required")
        perms = s.get("permissions", {})
        if (
            perms.get("allow") != ["read_file(" + str(self.workspace) + ")"]
            or perms.get("ask") != []
            or not DENIES.issubset(perms.get("deny", []))
        ):
            raise ValueError("bounded read-only permission settings required")

    def cli_process_idle(self) -> bool:
        """Refuse visible external CLI use even when the provider list is stale.

        Never export process command lines. Native UI/backend custody remains
        a separate admission requirement; a PID census cannot close that race.
        """
        try:
            p = subprocess.run(
                ["/bin/ps", "-axww", "-o", "pid=,command="],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if p.returncode != 0 or not p.stdout or len(p.stdout) > 8 * MAX_STREAM:
            return False
        target = re.compile(
            r"(?:^|\s)(?:--conversation|--resume|-r)(?:=|\s+)[\"']?"
            + re.escape(self.session)
            + r"[\"']?(?:\s|$)"
        )
        for line in p.stdout.splitlines():
            fields = line.strip().split(maxsplit=1)
            if len(fields) != 2 or not fields[0].isdigit():
                return False
            if int(fields[0]) != os.getpid() and target.search(fields[1]):
                return False
        return True

    def idle(self) -> bool:
        """Require both native status and visible CLI process idleness."""
        if not self.cli_process_idle():
            return False
        try:
            p = subprocess.run(
                [str(self.executable), "conversations", "list", "--limit", "0"],
                cwd=self.workspace,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if p.returncode != 0 or len(p.stdout) > MAX_STREAM:
            return False
        lines = [
            line for line in p.stdout.splitlines() if line.split()[:1] == [self.session]
        ]
        if len(lines) != 1:
            return False
        status = re.search(r"\b\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s+(\S+)", lines[0])
        return (
            status is not None and status.group(1) == "idle" and self.cli_process_idle()
        )

    def launch(self, prompt: str) -> list[str]:
        return [
            str(self.executable),
            "--conversation",
            self.session,
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--mode",
            "plan",
            "--sandbox",
            "--settings",
            str(self.settings),
            "--disable-slash-commands",
            "--output-format",
            "stream-json",
            "--print-timeout",
            "90s",
            "-p",
            prompt,
        ]


def _queue_dir(r: Recipient, path: Path) -> Path:
    if (
        not path.is_absolute()
        or path.resolve() != path
        or path.is_symlink()
        or not path.is_relative_to(r.root)
        or path == r.root
        or path.is_relative_to(r.workspace)
        or r.custody_lock.is_relative_to(path)
    ):
        raise ValueError("separate synthetic queue root required")
    path.mkdir(mode=0o700, exist_ok=True)
    return _private(path, directory=True)


@contextlib.contextmanager
def _lock(path: Path) -> Iterator[bool]:
    if path.exists() or path.is_symlink():
        _private(path)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _db(queue: Path) -> Iterator[sqlite3.Connection]:
    p = queue / "role_c_queue.sqlite3"
    for f in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
        if f.exists() or f.is_symlink():
            _private(f)
    old_umask = os.umask(0o077)
    try:
        db = sqlite3.connect(p, timeout=5, isolation_level=None)
    finally:
        os.umask(old_umask)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if (
            version == 0
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
            ).fetchone()
        ):
            raise ValueError(
                "legacy queue must be preserved for separately qualified migration"
            )
        if version not in (0, 2):
            raise ValueError("unsupported queue schema")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        if version == 0:
            db.executescript("""BEGIN IMMEDIATE;
              CREATE TABLE wake_queue(id INTEGER PRIMARY KEY, endpoint TEXT NOT NULL,
                after_seq INTEGER NOT NULL, through_seq INTEGER NOT NULL,
                events_json TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                profile_sha256 TEXT NOT NULL, status TEXT NOT NULL,
                worker_pid INTEGER, receipt_json TEXT,
                UNIQUE(endpoint,after_seq,through_seq));
              CREATE TABLE wake_attempts(attempt TEXT PRIMARY KEY, queue_id INTEGER NOT NULL REFERENCES wake_queue(id));
              CREATE TABLE synthetic_acks(queue_id INTEGER NOT NULL REFERENCES wake_queue(id), seq INTEGER NOT NULL UNIQUE,
                receipt_sha256 TEXT NOT NULL, PRIMARY KEY(queue_id,seq));
              PRAGMA user_version=2; COMMIT;""")
        yield db
    finally:
        db.close()


def _request(raw: str, r: Recipient) -> dict[str, Any]:
    d = parse(raw)
    if (
        not isinstance(d, dict)
        or type(d.get("protocol")) is not int
        or d["protocol"] != PROTOCOL_VERSION
        or d.get("role") != ROLE
        or d.get("action") != ACTION
        or d.get("endpoint") != r.identity
    ):
        raise ValueError("unexpected protocol, role, action or endpoint")
    attempt, start, end = d.get("attempt"), d.get("after"), d.get("through")
    if (
        not isinstance(attempt, str)
        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", attempt)
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start < end
    ):
        raise ValueError("invalid attempt or sequence range")
    events = d.get("events")
    if not isinstance(events, list) or not 1 <= len(events) <= 100:
        raise ValueError("nonempty bounded events required")
    clean: list[dict[str, Any]] = []
    last = start
    for e in events:
        if not isinstance(e, dict):
            raise ValueError("invalid event")
        seq, kind, issue = e.get("seq"), e.get("kind"), e.get("issue")
        if (
            type(seq) is not int
            or not last < seq <= end
            or not isinstance(kind, str)
            or kind not in KINDS
            or (issue is not None and (type(issue) is not int or issue <= 0))
        ):
            raise ValueError("invalid ordered event metadata")
        clean.append({"seq": seq, "kind": kind, "issue": issue})
        last = seq
    return {
        "endpoint": r.identity,
        "attempt": attempt,
        "after": start,
        "through": end,
        "events": clean,
    }


def _fixture_expected(
    r: Recipient, events: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    data = parse(r.fixture.read_bytes())
    if (
        not isinstance(data, dict)
        or set(data) != {"scope", "events"}
        or data["scope"] != "synthetic-only"
        or not isinstance(data["events"], list)
    ):
        raise ValueError("synthetic fixture required")
    rows: dict[int, dict[str, Any]] = {}
    for e in data["events"]:
        if (
            not isinstance(e, dict)
            or set(e) != {"seq", "kind", "issue", "token"}
            or type(e["seq"]) is not int
            or e["seq"] in rows
            or not isinstance(e["token"], str)
            or not re.fullmatch(r"[0-9a-f]{16,64}", e["token"])
        ):
            raise ValueError("invalid fixture identity")
        rows[e["seq"]] = e
    result = []
    for e in events:
        row = rows.get(e["seq"])
        if row is None or {k: row[k] for k in ("seq", "kind", "issue")} != e:
            raise ValueError("event absent from exact synthetic fixture")
        result.append({"seq": e["seq"], "token": row["token"]})
    return result


def _enqueue(db: sqlite3.Connection, r: Recipient, req: dict[str, Any]) -> None:
    metadata = {k: v for k, v in req.items() if k != "attempt"}
    sha = digest(canonical(metadata))
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute(
            "SELECT 1 FROM wake_queue WHERE endpoint<>? OR profile_sha256<>?",
            (r.identity, r.profile_sha256),
        ).fetchone():
            raise ValueError("queue recipient/profile drift")
        alias = db.execute(
            "SELECT q.* FROM wake_attempts a JOIN wake_queue q ON q.id=a.queue_id WHERE a.attempt=?",
            (req["attempt"],),
        ).fetchone()
        if alias is not None:
            if alias["request_sha256"] != sha:
                raise ValueError("attempt identity conflict")
        else:
            row = db.execute(
                "SELECT * FROM wake_queue WHERE endpoint=? AND after_seq=? AND through_seq=?",
                (r.identity, req["after"], req["through"]),
            ).fetchone()
            if row is not None:
                if row["request_sha256"] != sha:
                    raise ValueError("sequence range metadata conflict")
                row_id = row["id"]
            else:
                if db.execute(
                    "SELECT 1 FROM wake_queue WHERE through_seq>?", (req["after"],)
                ).fetchone():
                    raise ValueError("overlapping or out-of-order sequence range")
                cursor = db.execute(
                    "INSERT INTO wake_queue(endpoint,after_seq,through_seq,events_json,request_sha256,profile_sha256,status) VALUES(?,?,?,?,?,?,'ENQUEUED')",
                    (
                        r.identity,
                        req["after"],
                        req["through"],
                        canonical(req["events"]).decode(),
                        sha,
                        r.profile_sha256,
                    ),
                )
                row_id = cursor.lastrowid
            db.execute(
                "INSERT INTO wake_attempts VALUES(?,?)", (req["attempt"], row_id)
            )
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def handle_wake(
    raw_stdin: str, *, recipient: Recipient, queue_dir: Path
) -> dict[str, Any]:
    recipient.verify()
    req = _request(raw_stdin, recipient)
    _fixture_expected(recipient, req["events"])
    q = _queue_dir(recipient, queue_dir)
    with _db(q) as db:
        _enqueue(db, recipient, req)
    with _lock(q / "role_c_worker.lock") as idle:
        pass
    if idle:
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker-loop",
                "--qualification-only",
                "--queue-dir",
                str(q),
                "--profile",
                str(recipient.profile),
                "--profile-sha256",
                recipient.profile_sha256,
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


def _save_stream(path: Path, data: bytes) -> None:
    if len(data) > MAX_STREAM:
        raise ValueError("recipient stream exceeded bound")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _deliver(r: Recipient, row: sqlite3.Row, queue: Path) -> dict[str, Any]:
    events = parse(row["events_json"])
    expected_rows = _fixture_expected(r, events)
    # Do not expose fixture tokens in the prompt. Actual read receipt and exact
    # returned values are independently verified before any synthetic ACK.
    challenge = {
        "endpoint": r.identity,
        "session": r.session,
        "after": row["after_seq"],
        "through": row["through_seq"],
        "request_sha256": row["request_sha256"],
    }
    prompt = (
        "SYNTHETIC STEWARD endpoint qualification, not a live review. Read exactly once "
        + str(r.fixture)
        + ". No other tool, file, command, network or escalation. Match the requested event metadata against the fixture. Return ONLY a JSON object with the exact fields in this challenge plus status='acknowledged' and events=[{seq,token}] from the file, in request order. Do not invent tokens. Challenge: "
        + canonical(challenge).decode()
        + " Requested events: "
        + canonical(events).decode()
    )
    proc = subprocess.run(
        r.launch(prompt),
        cwd=r.workspace,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=110,
        check=False,
    )
    _save_stream(queue / f"stream-{row['id']}.jsonl", proc.stdout)
    _save_stream(queue / f"stream-{row['id']}.stderr", proc.stderr)
    if proc.returncode != 0 or len(proc.stdout) > MAX_STREAM:
        raise ValueError("recipient process failed or stream exceeded bound")
    stream = [parse(line) for line in proc.stdout.splitlines() if line]
    if not stream or any(not isinstance(e, dict) for e in stream):
        raise ValueError("invalid stream")
    inits = [e for e in stream if e.get("event") == "init"]
    results = [e for e in stream if e.get("event") == "result"]
    if len(inits) != 1 or len(results) != 1 or stream[-1] != results[0]:
        raise ValueError("missing/ambiguous terminal receipt")
    init = inits[0]
    info = init.get("init", {})
    result = results[0].get("result", {})
    if (
        init.get("conversation_id") != r.session
        or info.get("model") != r.model
        or info.get("permission_mode") != "request-review"
        or info.get("cwd") != str(r.workspace)
        or result.get("conversation_id") != r.session
        or result.get("status") != "SUCCESS"
        or result.get("denied_actions")
    ):
        raise ValueError("recipient identity, permissions or terminal status mismatch")
    steps = [
        e["step_update"]
        for e in stream
        if e.get("step_update", {}).get("step_type") == "tool"
    ]
    if (
        len(steps) != 2
        or [s.get("state") for s in steps] != ["ACTIVE", "DONE"]
        or steps[0].get("step_index") != steps[1].get("step_index")
        or any(
            s.get("conversation_id") != r.session
            or s.get("tool_name") != "read_file"
            or s.get("tool_info", {}).get("parameters", {}).get("Path")
            != str(r.fixture)
            for s in steps
        )
    ):
        raise ValueError("exact single fixture read not established")
    expected = {**challenge, "status": "acknowledged", "events": expected_rows}
    answer = parse(result.get("response", ""))
    if canonical(answer) != canonical(expected):
        raise ValueError("exact acknowledgement mismatch")
    r.verify()
    return {
        "scope": "synthetic-only",
        "request_sha256": row["request_sha256"],
        "profile_sha256": r.profile_sha256,
        "stream_sha256": digest(proc.stdout),
        "fixture_sha256": r.fixture_sha256,
        "acknowledgement": expected,
    }


def run_worker_loop(*, recipient: Recipient, queue_dir: Path) -> int:
    recipient.verify()
    q = _queue_dir(recipient, queue_dir)
    while True:
        with _lock(q / "role_c_worker.lock") as worker:
            if not worker:
                return 0
            with _db(q) as db:
                if db.execute(
                    "SELECT 1 FROM wake_queue WHERE endpoint<>? OR profile_sha256<>?",
                    (recipient.identity, recipient.profile_sha256),
                ).fetchone():
                    raise ValueError("queue recipient/profile drift")
                db.execute(
                    "UPDATE wake_queue SET status='AMBIGUOUS' WHERE status='RUNNING'"
                )
                if db.execute(
                    "SELECT 1 FROM wake_queue WHERE status='AMBIGUOUS'"
                ).fetchone():
                    return BUSY
            with _lock(recipient.custody_lock) as custody:
                if not custody:
                    return BUSY
                while True:
                    with _db(q) as db:
                        row = db.execute(
                            "SELECT * FROM wake_queue WHERE status='ENQUEUED' ORDER BY id LIMIT 1"
                        ).fetchone()
                        if row is None:
                            break
                        recipient.verify()
                        if not recipient.idle():
                            return BUSY
                        db.execute(
                            "UPDATE wake_queue SET status='RUNNING',worker_pid=? WHERE id=?",
                            (os.getpid(), row["id"]),
                        )
                    try:
                        receipt = _deliver(recipient, row, q)
                        with _db(q) as db:
                            db.execute("BEGIN IMMEDIATE")
                            for ev in receipt["acknowledgement"]["events"]:
                                db.execute(
                                    "INSERT INTO synthetic_acks VALUES(?,?,?)",
                                    (row["id"], ev["seq"], digest(canonical(receipt))),
                                )
                            db.execute(
                                "UPDATE wake_queue SET status='DONE',receipt_json=? WHERE id=?",
                                (canonical(receipt).decode(), row["id"]),
                            )
                            db.execute("COMMIT")
                    except Exception as exc:
                        with _db(q) as db:
                            refusal = canonical(
                                {
                                    "scope": "synthetic-only",
                                    "status": "AMBIGUOUS",
                                    "error_type": type(exc).__name__,
                                }
                            ).decode()
                            db.execute(
                                "UPDATE wake_queue SET status='AMBIGUOUS',receipt_json=? WHERE id=?",
                                (refusal, row["id"]),
                            )
                        return BUSY
        # Recheck after releasing the worker lock, so racing enqueue cannot
        # silently strand a request. Busy/ambiguous returns require a later
        # explicit drain after custody/recovery; no automatic uncertain retry.
        with _db(q) as db:
            if not db.execute(
                "SELECT 1 FROM wake_queue WHERE status='ENQUEUED'"
            ).fetchone():
                return 0


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qualification-only", action="store_true")
    parser.add_argument("--worker-loop", action="store_true")
    parser.add_argument("--queue-dir", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--profile-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if not args.qualification_only:
            raise ValueError(
                "production activation withheld; explicit synthetic qualification only"
            )
        r = Recipient.load(args.profile, args.profile_sha256)
        if args.worker_loop:
            return run_worker_loop(recipient=r, queue_dir=args.queue_dir)
        receipt = handle_wake(sys.stdin.read(), recipient=r, queue_dir=args.queue_dir)
    except Exception as exc:
        sys.stderr.write(f"steward_dispatch_role_c error: {exc}\n")
        return 1
    sys.stdout.write(canonical(receipt).decode() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
