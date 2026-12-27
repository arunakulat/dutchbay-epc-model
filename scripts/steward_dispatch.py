"""Separate, opt-in STEWARD wake transport; delivery is not agent acknowledgement."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import plistlib
import re
import selectors
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if not TYPE_CHECKING and __package__:
    from . import tracker_lineage as _lineage
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import tracker_lineage as _lineage

ROLES = ("role-a", "role-b", "role-c")
TRACKERS = _lineage.load_registry().all_trackers()
KINDS = frozenset(
    (
        "CREATED",
        "EDITED",
        "DELETED_OR_HIDDEN",
        "ANCHOR_MISSING",
        "MONITORING_GAP",
        "RECOVERED",
    )
)
STALE_SECONDS = 90  # arch01: operational dispatch lease stale timeout (seconds)
BATCH_SIZE = 100  # arch01: operational dispatch poll batch size
COOLDOWN_SECONDS = 300  # arch01: operational dispatch retry cooldown (seconds)
MAX_PER_HOUR = 6  # arch01: operational dispatch hourly wake rate limit
WAKE_TIMEOUT = 20  # arch01: operational wake command timeout (seconds)
MAX_RECEIPT = 16384  # arch01: operational 16 KiB wake receipt byte cap
LABEL = "org.dutchbay.steward-dispatch"
SCHEMA = """
CREATE TABLE IF NOT EXISTS routes(
 role TEXT PRIMARY KEY, endpoint TEXT NOT NULL, fingerprint TEXT NOT NULL,
 cursor INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(
 id TEXT PRIMARY KEY, role TEXT NOT NULL REFERENCES routes(role),
 start_seq INTEGER NOT NULL, end_seq INTEGER NOT NULL,
 started REAL NOT NULL, status TEXT NOT NULL, receipt TEXT);
"""


def private_path(path: Path, *, directory: bool = False) -> Path:
    """Private, owner-controlled local data; not an OS isolation boundary."""
    if path.is_symlink():
        raise ValueError("symlink not permitted")
    p = path.resolve()
    st = p.stat()
    correct = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    if not correct or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("private owned path required")
    return p


@dataclass(frozen=True)
class Endpoint:
    role: str
    identity: str
    executable: Path
    sha256: str
    args: tuple[str, ...]

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(
                [
                    self.role,
                    self.identity,
                    str(self.executable),
                    self.sha256,
                    self.args,
                ],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    def verify(self) -> None:
        if self.role not in ROLES or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,128}", self.identity
        ):
            raise ValueError("invalid role or endpoint identity")
        p = self.executable
        if not p.is_absolute() or p.is_symlink() or p.resolve() != p:
            raise ValueError("canonical absolute executable required")
        st = p.stat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid not in (0, os.getuid())
            or st.st_mode & 0o022
            or not os.access(p, os.X_OK)
        ):
            raise ValueError("trusted non-writable executable required")
        if hashlib.sha256(p.read_bytes()).hexdigest() != self.sha256:
            raise ValueError("endpoint digest mismatch")
        if len(self.args) > 20 or any(
            len(a) > 2048  # arch01: operational CLI arg length cap (bytes)
            or "\x00" in a
            for a in self.args
        ):
            raise ValueError("invalid endpoint arguments")


def strict_json(raw: str | bytes | bytearray) -> Any:
    import math

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON member")
            result[key] = value
        return result

    def reject(_: str) -> Any:
        raise ValueError("nonfinite JSON")

    def number(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("nonfinite JSON")
        return parsed

    return json.loads(
        raw, object_pairs_hook=pairs, parse_constant=reject, parse_float=number
    )


def load_endpoint(path: Path) -> Endpoint:
    raw = strict_json(private_path(path).read_text())
    if not isinstance(raw, dict) or set(raw) != {
        "role",
        "identity",
        "executable",
        "sha256",
        "args",
    }:
        raise ValueError("invalid endpoint config")
    if (
        any(
            not isinstance(raw[k], str)
            for k in ("role", "identity", "executable", "sha256")
        )
        or not isinstance(raw["args"], list)
        or any(not isinstance(a, str) for a in raw["args"])
    ):
        raise ValueError("invalid endpoint config types")
    result = Endpoint(
        raw["role"],
        raw["identity"],
        Path(raw["executable"]),
        raw["sha256"],
        tuple(raw["args"]),
    )
    result.verify()
    return result


@contextlib.contextmanager
def lock(root: Path) -> Iterator[None]:
    path = root / "dispatcher.lock"
    if path.exists() or path.is_symlink():
        private_path(path)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("dispatcher already active") from exc
        yield


@contextlib.contextmanager
def ledger(root: Path) -> Iterator[sqlite3.Connection]:
    for name in ("dispatch.sqlite3", "dispatch.sqlite3-wal", "dispatch.sqlite3-shm"):
        p = root / name
        if p.exists() or p.is_symlink():
            private_path(p)
    db = sqlite3.connect(root / "dispatch.sqlite3", timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        v = db.execute("PRAGMA user_version").fetchone()[0]
        if v == 0:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
            ).fetchone():
                raise ValueError("unversioned dispatch database")
            db.executescript(
                "BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=1;\nCOMMIT;"
            )
        elif v != 1:
            raise ValueError("unsupported dispatch database")
        yield db
    finally:
        db.close()


@contextlib.contextmanager
def source(root: Path) -> Iterator[sqlite3.Connection]:
    path = private_path(root / "events.sqlite3")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unsupported collector database")
        yield db
    finally:
        db.close()


def fresh(db: sqlite3.Connection, now: float) -> bool:
    h = db.execute(
        "SELECT stopped,gap,last_success FROM health WHERE singleton=1"
    ).fetchone()
    started = db.execute(
        "SELECT observed FROM events WHERE kind='STARTED' ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    return bool(
        h
        and started
        and h["stopped"] == 0
        and h["gap"] is None
        and h["last_success"] is not None
        and h["last_success"] >= started[0]
        and 0 <= now - h["last_success"] <= STALE_SECONDS
    )


def register(
    db: sqlite3.Connection, events: sqlite3.Connection, endpoint: Endpoint, after: int
) -> None:
    endpoint.verify()
    last = events.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
    if not 0 <= after <= last:
        raise ValueError("activation watermark outside journal")
    with db:
        db.execute(
            "INSERT INTO routes VALUES(?,?,?,?)",
            (endpoint.role, endpoint.identity, endpoint.fingerprint, after),
        )


def metadata(row: sqlite3.Row) -> dict[str, int | str | None]:
    kind, issue = row["kind"], row["issue"]
    if kind not in KINDS or (
        issue not in TRACKERS
        if kind in {"CREATED", "EDITED", "DELETED_OR_HIDDEN", "ANCHOR_MISSING"}
        else issue is not None
    ):
        raise ValueError("invalid event metadata")
    # Never parse, forward, evaluate or execute the payload/body.
    return {"seq": int(row["seq"]), "kind": kind, "issue": issue}


def wake(endpoint: Endpoint, payload: dict[str, Any]) -> dict[str, Any]:
    """Invoke a registered trusted transport, not a general-purpose agent shell."""
    endpoint.verify()
    # The transport must be a short wake/enqueue API, not a full agent turn.
    # A timeout is ambiguous; caller never retries automatically.
    proc = subprocess.Popen(
        [str(endpoint.executable), *endpoint.args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd="/",
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "en_US.UTF-8"},
    )
    deadline = time.monotonic() + WAKE_TIMEOUT
    output = bytearray()
    try:
        assert proc.stdin is not None and proc.stdout is not None
        # Small bounded request; write nonblocking so an adapter that does not
        # read stdin cannot stall the scheduler.
        request = memoryview(json.dumps(payload).encode())
        os.set_blocking(proc.stdin.fileno(), False)
        os.set_blocking(proc.stdout.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdin, selectors.EVENT_WRITE)
            selector.register(proc.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("wake timeout; outcome unknown")
                for key, _ in selector.select(remaining):
                    if key.fileobj is proc.stdin:
                        written = os.write(proc.stdin.fileno(), request)
                        request = request[written:]
                        if not request:
                            selector.unregister(proc.stdin)
                            proc.stdin.close()
                    else:
                        chunk = os.read(
                            proc.stdout.fileno(), MAX_RECEIPT + 1 - len(output)
                        )
                        if not chunk:
                            selector.unregister(proc.stdout)
                        else:
                            output.extend(chunk)
                            if len(output) > MAX_RECEIPT:
                                raise ValueError("wake receipt exceeds bound")
        if (
            proc.wait(
                timeout=max(
                    0.01,  # arch01: minimum subprocess wait slice (seconds)
                    deadline - time.monotonic(),
                )
            )
            != 0
        ):
            raise ValueError("wake failed; outcome unknown")
        result = strict_json(output)
        if not isinstance(result, dict):
            raise ValueError("invalid receipt")
        return result
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        if proc.stdin is not None:
            proc.stdin.close()
        if proc.stdout is not None:
            proc.stdout.close()


def tick(
    db: sqlite3.Connection,
    events: sqlite3.Connection,
    endpoint: Endpoint,
    now: float,
    send: Callable[[Endpoint, dict[str, Any]], dict[str, Any]] = wake,
) -> str:
    endpoint.verify()
    route = db.execute("SELECT * FROM routes WHERE role=?", (endpoint.role,)).fetchone()
    if route is None or route["fingerprint"] != endpoint.fingerprint:
        return "UNREGISTERED_OR_CHANGED"
    if not fresh(events, now):
        return "STALE"
    if db.execute(
        "SELECT 1 FROM attempts WHERE role=? AND status IN ('IN_FLIGHT','UNKNOWN')",
        (endpoint.role,),
    ).fetchone():
        return "UNRESOLVED"
    times = [
        r[0]
        for r in db.execute(
            "SELECT started FROM attempts WHERE role=? AND started>? ORDER BY started DESC",
            (endpoint.role, now - 3600),
        )
    ]
    if len(times) >= MAX_PER_HOUR or (times and now - times[0] < COOLDOWN_SECONDS):
        return "THROTTLED"
    rows = events.execute(
        "SELECT seq,kind,issue FROM events WHERE seq>? ORDER BY seq LIMIT ?",
        (route["cursor"], BATCH_SIZE),
    ).fetchall()
    if not rows:
        return "IDLE"
    end = int(rows[-1]["seq"])
    if any(row["kind"] not in KINDS | {"STARTED", "STOPPED"} for row in rows):
        raise ValueError("unknown journal event kind")
    items = [metadata(row) for row in rows if row["kind"] in KINDS]
    if not items:
        with db:
            db.execute("UPDATE routes SET cursor=? WHERE role=?", (end, endpoint.role))
        return "LIFECYCLE_ONLY"
    # Receivers must deduplicate by role and sequence and never act solely
    # on event metadata. Only a confirmed-not-delivered attempt may retry.
    attempt = hashlib.sha256(
        json.dumps([endpoint.fingerprint, route["cursor"], end, now]).encode()
    ).hexdigest()
    payload = {
        "protocol": 1,
        "role": endpoint.role,
        "endpoint": endpoint.identity,
        "attempt": attempt,
        "after": route["cursor"],
        "through": end,
        "events": items,
        "action": "reconcile_read_only",
    }
    with db:
        db.execute(
            "INSERT INTO attempts VALUES(?,?,?,?,?,'IN_FLIGHT',NULL)",
            (attempt, endpoint.role, route["cursor"], end, now),
        )
    try:
        result = send(endpoint, payload)
        expected = {
            "protocol": 1,
            "role": endpoint.role,
            "endpoint": endpoint.identity,
            "attempt": attempt,
            "status": "accepted",
        }
        if (
            not isinstance(result, dict)
            or type(result.get("protocol")) is not int
            or result != expected
        ):
            raise ValueError("receipt mismatch")
    except Exception:
        with db:
            db.execute("UPDATE attempts SET status='UNKNOWN' WHERE id=?", (attempt,))
        return "UNKNOWN"
    with db:
        db.execute(
            "UPDATE attempts SET status='DELIVERED',receipt=? WHERE id=?",
            (json.dumps(result, sort_keys=True), attempt),
        )
        db.execute("UPDATE routes SET cursor=? WHERE role=?", (end, endpoint.role))
    return "DELIVERED"


def recover(db: sqlite3.Connection) -> None:
    with db:
        db.execute("UPDATE attempts SET status='UNKNOWN' WHERE status='IN_FLIGHT'")


def resolve(db: sqlite3.Connection, attempt: str, disposition: str) -> None:
    row = db.execute(
        "SELECT * FROM attempts WHERE id=? AND status='UNKNOWN'", (attempt,)
    ).fetchone()
    if row is None or disposition not in (
        "confirmed-delivered",
        "confirmed-not-delivered",
    ):
        raise ValueError("unknown attempt or disposition")
    route = db.execute(
        "SELECT cursor FROM routes WHERE role=?", (row["role"],)
    ).fetchone()
    if route is None or route[0] != row["start_seq"]:
        raise ValueError("route cursor mismatch")
    with db:
        db.execute("UPDATE attempts SET status=? WHERE id=?", (disposition, attempt))
        if disposition == "confirmed-delivered":
            db.execute(
                "UPDATE routes SET cursor=? WHERE role=? AND cursor=?",
                (row["end_seq"], row["role"], row["start_seq"]),
            )


def tick_all(
    db: sqlite3.Connection, src: sqlite3.Connection, configs: Path
) -> dict[str, str]:
    result = {}
    for role in ROLES:
        config = configs / f"{role}.json"
        if not config.exists() and not config.is_symlink():
            result[role] = "NO_ENDPOINT"
            continue
        try:
            endpoint = load_endpoint(config)
            if endpoint.role != role:
                raise ValueError("role mismatch")
            result[role] = tick(db, src, endpoint, time.time())
        except (ValueError, OSError, sqlite3.Error):
            result[role] = "BLOCKED"
    return result


def launch_agent(
    journal: Path, state: Path, configs: Path, python: Path, release: Path
) -> bytes:
    if not all(p.is_absolute() for p in (journal, state, configs, python, release)):
        raise ValueError("absolute paths required")
    digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return plistlib.dumps(
        {
            "Label": LABEL,
            "RunAtLoad": True,
            "StartInterval": 30,
            "WorkingDirectory": str(release),
            "ProgramArguments": [
                str(python),
                "-E",
                "-s",
                "-B",
                "-m",
                "scripts.steward_dispatch",
                "--journal",
                str(journal),
                "--state",
                str(state),
                "--expected-source",
                digest,
                "tick-all",
                "--configs",
                str(configs),
            ],
            "StandardOutPath": "/dev/null",
            "StandardErrorPath": "/dev/null",
            "ProcessType": "Background",
        }
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--expected-source")
    commands = parser.add_subparsers(dest="command", required=True)
    reg = commands.add_parser("register")
    reg.add_argument("--endpoint", type=Path, required=True)
    reg.add_argument("--after", type=int, required=True)
    run = commands.add_parser("tick")
    run.add_argument("--endpoint", type=Path, required=True)
    all_roles = commands.add_parser("tick-all")
    all_roles.add_argument("--configs", type=Path, required=True)
    plist = commands.add_parser("launch-agent")
    plist.add_argument("--configs", type=Path, required=True)
    plist.add_argument("--python", type=Path, required=True)
    commands.add_parser("status")
    res = commands.add_parser("resolve")
    res.add_argument("attempt")
    res.add_argument(
        "disposition", choices=("confirmed-delivered", "confirmed-not-delivered")
    )
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if (
            args.expected_source
            and hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            != args.expected_source
        ):
            raise ValueError("pinned source mismatch")
        args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        root, journal = private_path(args.state, directory=True), private_path(
            args.journal, directory=True
        )
        if root == journal or root.is_relative_to(Path(__file__).resolve().parents[1]):
            raise ValueError("separate external dispatch state required")
        if args.command == "launch-agent":
            configs = private_path(args.configs, directory=True)
            if not args.python.is_absolute() or not args.python.is_file():
                raise ValueError("verified runtime required")
            sys.stdout.buffer.write(
                launch_agent(
                    journal,
                    root,
                    configs,
                    args.python,
                    Path(__file__).resolve().parents[1],
                )
            )
            return 0
        with lock(root), ledger(root) as db, source(journal) as src:
            recover(db)
            if args.command == "register":
                register(db, src, load_endpoint(args.endpoint), args.after)
                result: Any = "REGISTERED"
            elif args.command == "tick":
                result = tick(db, src, load_endpoint(args.endpoint), time.time())
            elif args.command == "tick-all":
                result = tick_all(db, src, private_path(args.configs, directory=True))
            elif args.command == "resolve":
                resolve(db, args.attempt, args.disposition)
                result = "RESOLVED"
            else:
                result = {
                    "routes": [
                        dict(r)
                        for r in db.execute("SELECT * FROM routes ORDER BY role")
                    ],
                    "attempts": [
                        dict(r)
                        for r in db.execute(
                            "SELECT * FROM attempts ORDER BY started DESC LIMIT 100"
                        )
                    ],
                }
            print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, sqlite3.Error):
        print("STEWARD-DISPATCH refused operation", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
