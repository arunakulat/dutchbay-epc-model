"""Default-off action ingestion/dispatch for CAMP and STEWARD (#2348).

A wake is a reconciliation request, never a lease, review or release. The
existing collector and adopted disposition controller remain sole writers of
their respective ledgers. This separate queue stores typed metadata only.
Production activation requires independently qualified, explicitly pinned
source/recipient adapters, exact landed bytes and a separate cutover receipt.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import plistlib
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

if not TYPE_CHECKING and __package__:
    from . import steward_dispatch as steward
else:
    import steward_dispatch as steward

Json = dict[str, Any]
REPO = "arunakulat/dutchbay-epc-model"
PRIVATE_REPO = "arunakulat/DutchBay_RAG"
ROLES = frozenset(steward.ROLES)
KINDS = frozenset(
    {
        "CI_FAILURE",
        "REVIEW_WITHHOLD",
        "PRODUCER_COMPLETE",
        "WRITER_HANDBACK",
        "DEPENDENCY_RELEASE",
        "STEWARD_WAKE",
        "CAMP_PUBLICATION",
        "CAMP_SEMANTIC",
    }
)
TERMINAL = frozenset({"DONE", "STALE", "BLOCKED", "UNKNOWN"})
MAX_INPUT = 1_000_000
STOP = False


class Refused(RuntimeError):
    """A prerequisite is missing or an ambiguous side effect requires reconciliation."""


def canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse(raw: bytes) -> Any:
    if len(raw) > MAX_INPUT:
        raise Refused("input exceeds bound")

    def pairs(items: list[tuple[str, Any]]) -> Json:
        out: Json = {}
        for k, v in items:
            if k in out:
                raise Refused("duplicate JSON key")
            out[k] = v
        return out

    def reject(_: str) -> Any:
        raise Refused("nonfinite JSON")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=reject)


def hex_id(value: Any, length: int = 64) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is not None
    )


def token(value: Any) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", value) is not None
    )


def positive(value: Any) -> bool:
    return type(value) is int and value > 0


def private(path: Path, *, directory: bool = False) -> Path:
    if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
        raise Refused("canonical absolute private path required")
    st = path.stat()
    correct = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    if not correct or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Refused("owner-only path required")
    return path


def read(path: Path, *, private_parent: bool = False) -> bytes:
    if private_parent:
        private(path.parent, directory=True)
        if path.is_symlink() or path.resolve() != path:
            raise Refused("unsafe child receipt")
    else:
        private(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        st = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & (0o022 if private_parent else 0o077)
        ):
            raise Refused("unsafe receipt")
        data = f.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise Refused("receipt exceeds bound")
    return data


@contextlib.contextmanager
def lock(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as f:
        private(path.parent, directory=True)
        st = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o022
        ):
            raise Refused("unsafe custody lock")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("exclusive custody busy") from exc
        yield


@dataclass(frozen=True)
class Action:
    kind: str
    role: str
    repo: str
    subject: str
    revision: str
    source: str
    evidence_sha256: str
    restricted: bool
    dependencies: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: Any) -> Action:
        if not isinstance(raw, dict) or set(raw) != {
            "kind",
            "role",
            "repo",
            "subject",
            "revision",
            "source",
            "evidence_sha256",
            "restricted",
            "dependencies",
        }:
            raise Refused("invalid action schema")
        deps = raw["dependencies"]
        if (
            not isinstance(deps, list)
            or len(deps) > 100
            or not all(hex_id(x) for x in deps)
            or len(set(deps)) != len(deps)
        ):
            raise Refused("invalid action dependencies")
        item = cls(
            **{k: v for k, v in raw.items() if k != "dependencies"},
            dependencies=tuple(deps),
        )
        item.verify()
        return item

    def verify(self) -> None:
        if (
            not isinstance(self.kind, str)
            or self.kind not in KINDS
            or not isinstance(self.role, str)
            or self.role not in ROLES
            or type(self.restricted) is not bool
            or self.repo != (PRIVATE_REPO if self.restricted else REPO)
            or not token(self.subject)
            or not token(self.source)
            or not hex_id(self.revision, 40)
            or not hex_id(self.evidence_sha256)
            or len(self.dependencies) > 100
            or not all(hex_id(x) for x in self.dependencies)
            or len(set(self.dependencies)) != len(self.dependencies)
        ):
            raise Refused("invalid action identity or boundary")
        if self.kind in {"CI_FAILURE", "REVIEW_WITHHOLD"} and (
            self.role != "role-c" or not re.fullmatch(r"pr/[1-9][0-9]*", self.subject)
        ):
            raise Refused("PR remediation route mismatch")
        if self.kind in {"CAMP_PUBLICATION", "CAMP_SEMANTIC"} and (
            self.role != "role-c"
            or not re.fullmatch(r"cycle/\d{4}-\d{2}-\d{2}T\d{2}Z", self.subject)
            or (self.kind == "CAMP_PUBLICATION" and self.restricted)
        ):
            raise Refused("invalid CAMP supervisor action route")
        if self.kind == "DEPENDENCY_RELEASE" and not self.dependencies:
            raise Refused("release observation requires exact predecessor actions")

    def as_dict(self) -> Json:
        return {
            "kind": self.kind,
            "role": self.role,
            "repo": self.repo,
            "subject": self.subject,
            "revision": self.revision,
            "source": self.source,
            "evidence_sha256": self.evidence_sha256,
            "restricted": self.restricted,
            "dependencies": list(self.dependencies),
        }

    @property
    def id(self) -> str:
        self.verify()
        return digest(canonical(self.as_dict()))


SCHEMA = """
CREATE TABLE config(singleton INTEGER PRIMARY KEY CHECK(singleton=1),restricted INTEGER NOT NULL);
CREATE TABLE actions(id TEXT PRIMARY KEY,body BLOB NOT NULL,role TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('PENDING','RUNNING','DONE','STALE','BLOCKED','UNKNOWN')),
 created REAL NOT NULL,attempt TEXT,receipt BLOB,not_before REAL NOT NULL DEFAULT 0);
CREATE TABLE dependencies(action_id TEXT NOT NULL REFERENCES actions(id),predecessor TEXT NOT NULL,
 PRIMARY KEY(action_id,predecessor));
CREATE TABLE attempts(id TEXT PRIMARY KEY,action_id TEXT NOT NULL REFERENCES actions(id),
 started REAL NOT NULL,finished REAL,status TEXT NOT NULL,receipt BLOB);
CREATE TABLE wake_requests(attempt TEXT PRIMARY KEY,request_sha TEXT NOT NULL,
 action_id TEXT NOT NULL REFERENCES actions(id));
PRAGMA user_version=1;
"""


class Queue:
    def __init__(self, root: Path, restricted: bool):
        self.root = private(root, directory=True)
        self.restricted = restricted

    @contextlib.contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        p = self.root / "actions.sqlite3"
        for x in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
            if x.exists() or x.is_symlink():
                private(x)
        # A private precreated database avoids a process-global umask change.
        if not p.exists():
            try:
                os.close(
                    os.open(
                        p, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
                    )
                )
            except FileExistsError:
                pass
        private(p)
        db = sqlite3.connect(p, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            with self.transaction(db):
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table'"
                    ).fetchone():
                        raise Refused("unversioned action database")
                    # executescript implicitly commits; execute individual DDL.
                    for statement in SCHEMA.split(";"):
                        if statement.strip():
                            db.execute(statement)
                    db.execute(
                        "INSERT INTO config VALUES(1,?)", (int(self.restricted),)
                    )
                elif version != 1:
                    raise Refused("unsupported action database")
                row = db.execute(
                    "SELECT restricted FROM config WHERE singleton=1"
                ).fetchone()
                if row is None or row[0] != int(self.restricted):
                    raise Refused("queue confidentiality mismatch")
            yield db
        finally:
            db.close()

    @staticmethod
    @contextlib.contextmanager
    def transaction(db: sqlite3.Connection) -> Iterator[None]:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            db.execute("ROLLBACK")
            raise
        else:
            db.execute("COMMIT")

    def _insert(self, db: sqlite3.Connection, item: Action) -> str:
        item.verify()
        if item.restricted is not self.restricted:
            raise Refused("action crosses queue boundary")
        ident = item.id
        raw = canonical(item.as_dict())
        existing = db.execute(
            "SELECT body FROM actions WHERE id=?", (ident,)
        ).fetchone()
        if existing:
            if existing[0] != raw:
                raise Refused("immutable action collision")
            return ident
        db.execute(
            "INSERT INTO actions(id,body,role,status,created,attempt,receipt) VALUES(?,?,?,'PENDING',?,NULL,NULL)",
            (ident, raw, item.role, time.time()),
        )
        db.executemany(
            "INSERT INTO dependencies VALUES(?,?)",
            [(ident, x) for x in item.dependencies],
        )
        return ident

    def enqueue(self, item: Action) -> str:
        with self.db() as db, self.transaction(db):
            return self._insert(db, item)

    def counts(self) -> Json:
        with self.db() as db:
            return {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT status,count(*) FROM actions GROUP BY status"
                )
            }

    def recover(self, db: sqlite3.Connection, role: str) -> None:
        # Called only with exclusive role worker and external custody locks.
        with self.transaction(db):
            for row in db.execute(
                "SELECT id,attempt FROM actions WHERE role=? AND status='RUNNING'",
                (role,),
            ).fetchall():
                db.execute(
                    "UPDATE actions SET status='UNKNOWN' WHERE id=?", (row["id"],)
                )
                db.execute(
                    "UPDATE attempts SET status='UNKNOWN',finished=? WHERE id=?",
                    (time.time(), row["attempt"]),
                )

    def claim(self, db: sqlite3.Connection, role: str) -> tuple[Action, str] | None:
        with self.transaction(db):
            if db.execute(
                "SELECT 1 FROM actions WHERE role=? AND status='UNKNOWN'", (role,)
            ).fetchone():
                raise Refused("unknown execution blocks overtaking")
            row = db.execute(
                """
                SELECT a.* FROM actions a WHERE a.role=? AND a.status='PENDING' AND a.not_before<=?
                AND NOT EXISTS(SELECT 1 FROM dependencies d LEFT JOIN actions p ON p.id=d.predecessor
                WHERE d.action_id=a.id AND (p.id IS NULL OR p.status!='DONE'))
                ORDER BY CASE WHEN a.role='role-c' THEN 0 ELSE 1 END,a.created,a.id LIMIT 1
                """,
                (role, time.time()),
            ).fetchone()
            if row is None:
                return None
            item = Action.from_dict(parse(row["body"]))
            if (
                item.id != row["id"]
                or item.role != role
                or item.restricted is not self.restricted
            ):
                raise Refused("queue record identity mismatch")
            attempt = uuid.uuid4().hex
            db.execute(
                "UPDATE actions SET status='RUNNING',attempt=? WHERE id=?",
                (attempt, item.id),
            )
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,NULL,'RUNNING',NULL)",
                (attempt, item.id, time.time()),
            )
            return item, attempt

    def finish(
        self,
        db: sqlite3.Connection,
        item: Action,
        attempt: str,
        status: str,
        receipt: Json,
    ) -> None:
        if status not in TERMINAL:
            raise Refused("invalid action terminal")
        raw = canonical(receipt)
        with self.transaction(db):
            if (
                db.execute(
                    "UPDATE actions SET status=?,receipt=? WHERE id=? AND attempt=? AND status='RUNNING'",
                    (status, raw, item.id, attempt),
                ).rowcount
                != 1
            ):
                raise Refused("attempt custody mismatch")
            if (
                db.execute(
                    "UPDATE attempts SET status=?,receipt=?,finished=? WHERE id=? AND action_id=? AND status='RUNNING'",
                    (status, raw, time.time(), attempt, item.id),
                ).rowcount
                != 1
            ):
                raise Refused("attempt history mismatch")

    def defer(
        self, db: sqlite3.Connection, item: Action, attempt: str, error: str
    ) -> None:
        # This transition is only permitted before the external executor starts.
        now = time.time()
        receipt = canonical({"phase": "revalidate", "error_type": error})
        with self.transaction(db):
            if (
                db.execute(
                    "UPDATE actions SET status='PENDING',attempt=NULL,receipt=?,not_before=? WHERE id=? AND attempt=? AND status='RUNNING'",
                    (receipt, now + 60, item.id, attempt),
                ).rowcount
                != 1
            ):
                raise Refused("pre-dispatch retry custody mismatch")
            if (
                db.execute(
                    "UPDATE attempts SET status='DEFERRED',receipt=?,finished=? WHERE id=? AND action_id=? AND status='RUNNING'",
                    (receipt, now, attempt, item.id),
                ).rowcount
                != 1
            ):
                raise Refused("pre-dispatch retry history mismatch")

    def resolve_unknown(
        self, item_id: str, attempt: str, outcome: str, receipt_sha256: str
    ) -> None:
        """Explicitly reconciled result, never retry uncertain side effects."""
        if (
            not hex_id(item_id)
            or not re.fullmatch(r"[0-9a-f]{32}", attempt)
            or not hex_id(receipt_sha256)
            or outcome not in {"DONE", "STALE", "BLOCKED", "PENDING"}
        ):
            raise Refused("invalid explicit reconciliation")
        with self.db() as db:
            row = db.execute(
                "SELECT role FROM actions WHERE id=? AND attempt=? AND status='UNKNOWN'",
                (item_id, attempt),
            ).fetchone()
            if row is None:
                raise Refused("unknown attempt not found")
            role = row["role"]
        with (
            lock(self.root / (role + ".worker.lock")),
            self.db() as db,
            self.transaction(db),
        ):
            row = db.execute(
                "SELECT id FROM actions WHERE id=? AND attempt=? AND status='UNKNOWN'",
                (item_id, attempt),
            ).fetchone()
            if row is None:
                raise Refused("unknown attempt changed")
            receipt = canonical(
                {"explicit_reconciliation": receipt_sha256, "outcome": outcome}
            )
            if (
                db.execute(
                    "UPDATE attempts SET status=?,receipt=?,finished=? WHERE id=? AND action_id=? AND status='UNKNOWN'",
                    ("RECONCILED_" + outcome, receipt, time.time(), attempt, item_id),
                ).rowcount
                != 1
            ):
                raise Refused("unknown attempt history mismatch")
            db.execute(
                "UPDATE actions SET status=?,receipt=?,attempt=? WHERE id=?",
                (outcome, receipt, None if outcome == "PENDING" else attempt, item_id),
            )

    def wake(
        self,
        req: Any,
        *,
        endpoint: str,
        role: str,
        journal: Path,
        revision: str,
        activation_after: int = 0,
    ) -> Json:
        if self.restricted:
            raise Refused("public STEWARD journal cannot enter restricted queue")
        if (
            not isinstance(req, dict)
            or set(req)
            != {
                "protocol",
                "role",
                "endpoint",
                "attempt",
                "after",
                "through",
                "events",
                "action",
            }
            or type(req["protocol"]) is not int
            or req["protocol"] != 1
            or req["role"] != role
            or req["endpoint"] != endpoint
            or req["action"] != "reconcile_read_only"
            or not hex_id(req["attempt"])
            or type(req["after"]) is not int
            or type(activation_after) is not int
            or activation_after < 0
            or req["after"] < activation_after
            or not positive(req["through"])
            or req["through"] <= req["after"]
            or req["through"] - req["after"] > steward.BATCH_SIZE
            or not isinstance(req["events"], list)
            or not 1 <= len(req["events"]) <= steward.BATCH_SIZE
        ):
            raise Refused("invalid STEWARD wake")
        # Re-read exact journal range, including lifecycle rows; never forward bodies.
        with steward.source(journal) as src:
            if not steward.fresh(src, time.time()):
                raise Refused("STEWARD source stale")
            rows = src.execute(
                "SELECT seq,kind,issue FROM events WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?",
                (req["after"], req["through"], steward.BATCH_SIZE + 1),
            ).fetchall()
            if (
                not rows
                or len(rows) > steward.BATCH_SIZE
                or [x["seq"] for x in rows]
                != list(range(req["after"] + 1, req["through"] + 1))
            ):
                raise Refused("wake range not established")
            if any(
                x["kind"] not in steward.KINDS | {"STARTED", "STOPPED"} for x in rows
            ):
                raise Refused("unknown journal event")
            expected = [steward.metadata(x) for x in rows if x["kind"] in steward.KINDS]
            if canonical(expected) != canonical(req["events"]):
                raise Refused("wake journal metadata mismatch")
        # Attempt identity excluded from the logical action to deduplicate redelivery.
        body = {k: v for k, v in req.items() if k != "attempt"}
        item = Action(
            "STEWARD_WAKE",
            role,
            REPO,
            f"journal/{req['after']}/{req['through']}",
            revision,
            "steward-dispatch",
            digest(canonical(body)),
            False,
        )
        with self.db() as db, self.transaction(db):
            prior = db.execute(
                "SELECT request_sha,action_id FROM wake_requests WHERE attempt=?",
                (req["attempt"],),
            ).fetchone()
            if prior and (prior[0] != digest(canonical(req)) or prior[1] != item.id):
                raise Refused("wake attempt collision")
            self._insert(db, item)
            if not prior:
                db.execute(
                    "INSERT INTO wake_requests VALUES(?,?,?)",
                    (req["attempt"], digest(canonical(req)), item.id),
                )
        return {
            "protocol": 1,
            "role": role,
            "endpoint": endpoint,
            "attempt": req["attempt"],
            "status": "accepted",
        }


@dataclass(frozen=True)
class Executor:
    role: str
    executable: Path
    sha256: str
    args: tuple[str, ...]
    custody: Path
    qualification: str
    timeout: int
    receipt_root: Path
    bindings: tuple[tuple[Path, str], ...]

    def verify(self) -> None:
        if (
            self.role not in ROLES
            or not token(self.qualification)
            or type(self.timeout) is not int
            or not 1 <= self.timeout <= 600
        ):
            raise Refused("unqualified executor")
        steward.Endpoint(
            self.role, "camp-action-worker", self.executable, self.sha256, self.args
        ).verify()
        private(self.custody.parent, directory=True)
        if not self.custody.is_file() or self.custody.is_symlink():
            raise Refused("existing custody lock required")
        private(self.receipt_root, directory=True)
        paths = set()
        for path, sha in self.bindings:
            if (
                not path.is_absolute()
                or path.is_symlink()
                or path.resolve() != path
                or path in paths
                or not hex_id(sha)
            ):
                raise Refused("invalid executor dependency binding")
            st = path.stat()
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid not in (0, os.getuid())
                or st.st_mode & 0o022
                or digest(path.read_bytes()) != sha
            ):
                raise Refused("executor dependency changed")
            paths.add(path)
        for arg in self.args:
            if (
                Path(arg).suffix in {".py", ".sh", ".json", ".toml", ".yaml", ".yml"}
                and Path(arg).is_absolute()
                and Path(arg) not in paths
            ):
                raise Refused("unbound executor code or settings")


def run_executor(executor: Executor, item: Action, attempt: str) -> Json:
    executor.verify()
    request = {
        "protocol": 1,
        "action_id": item.id,
        "attempt": attempt,
        "action": item.as_dict(),
        "qualification": executor.qualification,
        "operation": "reconcile_and_execute_under_existing_authority",
    }
    result_path = executor.receipt_root / (attempt + ".json")
    if result_path.exists() or result_path.is_symlink():
        raise Refused("attempt result path already exists")
    # Bounded output to a pipe, with the existing reviewed wake transport
    # reserved for short enqueue receipts. A substantive adapter has its own
    # timeout and must not execute arbitrary event text.
    import tempfile

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        with subprocess.Popen(
            [str(executor.executable), *executor.args],
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=err,
            start_new_session=True,
            cwd="/",
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(Path.home()),
                "LANG": "en_US.UTF-8",
            },
        ) as child:
            deadline = time.monotonic() + executor.timeout
            pending: bytes | None = canonical(request)
            try:
                while True:
                    if STOP or time.monotonic() >= deadline:
                        raise Refused("executor interrupted or timed out")
                    if (
                        os.fstat(out.fileno()).st_size > MAX_INPUT
                        or os.fstat(err.fileno()).st_size > MAX_INPUT
                    ):
                        raise Refused("executor output bound exceeded")
                    try:
                        child.communicate(input=pending, timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        pending = None
                if child.returncode != 0 or STOP:
                    raise Refused("executor terminal not established")
            except BaseException:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.communicate()
                raise
        out.seek(0)
        result = parse(out.read(MAX_INPUT + 1))
    if (
        not isinstance(result, dict)
        or set(result)
        != {
            "protocol",
            "action_id",
            "attempt",
            "evidence_sha256",
            "status",
            "result_sha256",
        }
        or type(result["protocol"]) is not int
        or result["protocol"] != 1
        or result["action_id"] != item.id
        or result["attempt"] != attempt
        or result["evidence_sha256"] != item.evidence_sha256
        or result["status"] not in {"DONE", "STALE", "BLOCKED"}
        or not hex_id(result["result_sha256"])
    ):
        raise Refused("executor receipt mismatch")
    # A protocol response alone is not a completed action. Verify the
    # receiver's immutable durable result, then retain its exact digest.
    raw = read(result_path)
    rec = parse(raw)
    if (
        digest(raw) != result["result_sha256"]
        or not isinstance(rec, dict)
        or set(rec)
        != {
            "schema",
            "action_id",
            "attempt",
            "evidence_sha256",
            "status",
            "receiver_evidence_sha256",
            "receipt_ref",
        }
        or rec["schema"] != "camp.action.result.v1"
        or any(
            rec[k] != result[k]
            for k in ("action_id", "attempt", "evidence_sha256", "status")
        )
        or not hex_id(rec["receiver_evidence_sha256"])
        or not token(rec["receipt_ref"])
    ):
        raise Refused("durable receiver result not verified")
    executor.verify()
    return result


def work_once(queue: Queue, executor: Executor, current: Any) -> str:
    executor.verify()
    with (
        lock(queue.root / (executor.role + ".worker.lock")),
        lock(executor.custody),
        queue.db() as db,
    ):
        if STOP:
            raise Refused("stop requested")
        queue.recover(db, executor.role)
        claimed = queue.claim(db, executor.role)
        if claimed is None:
            return "IDLE"
        item, attempt = claimed
        try:
            eligible = current(item)
            if type(eligible) is not bool:
                raise Refused("source revalidation not established")
        except Exception as exc:
            queue.defer(db, item, attempt, type(exc).__name__)
            return "DEFERRED"
        if not eligible:
            queue.finish(
                db, item, attempt, "STALE", {"phase": "revalidate", "current": False}
            )
            return "STALE"
        try:
            result = run_executor(executor, item, attempt)
        except Exception as exc:
            queue.finish(
                db, item, attempt, "UNKNOWN", {"error_type": type(exc).__name__}
            )
            return "UNKNOWN"
        queue.finish(db, item, attempt, result["status"], result)
        return str(result["status"])


def gh_get(path: str) -> Json:
    # Only fixed validated GitHub endpoints; no shell, writes or ambient host.
    raw = subprocess.check_output(
        [
            "/opt/homebrew/bin/gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            path,
        ],
        timeout=30,
        stderr=subprocess.DEVNULL,
    )
    value = parse(raw)
    if not isinstance(value, dict):
        raise Refused("invalid GitHub object")
    return value


def ci_events(repo: str, pr: int, *, read_api: Any = gh_get) -> list[Action]:
    if repo not in (REPO, PRIVATE_REPO) or not positive(pr):
        raise Refused("unregistered PR identity")
    prefix = "repos/" + repo
    p = read_api(f"{prefix}/pulls/{pr}")
    if (
        p.get("number") != pr
        or p.get("state") != "open"
        or p.get("merged") is not False
    ):
        return []
    head = p["head"]["sha"]
    if not hex_id(head, 40):
        raise Refused("invalid PR head")
    runs = read_api(f"{prefix}/actions/runs?head_sha={head}&per_page=100")
    rows = runs["workflow_runs"]
    if (
        not isinstance(rows, list)
        or runs["total_count"] != len(rows)
        or len(rows) >= 100
    ):
        raise Refused("incomplete workflow census")
    # Only latest attempt of a given workflow identity; ignore superseded
    # failed runs when a later run of that workflow has succeeded or is active.
    latest: dict[int, Json] = {}
    for row in rows:
        if row["head_sha"] != head or not all(
            positive(row[k]) for k in ("id", "workflow_id", "run_attempt")
        ):
            raise Refused("invalid run identity")
        wid = row["workflow_id"]
        if wid not in latest or (row["id"], row["run_attempt"]) > (
            latest[wid]["id"],
            latest[wid]["run_attempt"],
        ):
            latest[wid] = row
    out = []
    failure = {"failure", "timed_out", "action_required", "startup_failure"}
    for row in latest.values():
        if row["status"] == "completed" and row["conclusion"] not in failure:
            continue
        if row["status"] not in {
            "completed",
            "in_progress",
            "queued",
            "waiting",
            "pending",
            "requested",
        }:
            raise Refused("unknown CI run state")
        jobs = read_api(
            f"{prefix}/actions/runs/{row['id']}/attempts/{row['run_attempt']}/jobs?per_page=100"
        )
        js = jobs["jobs"]
        if not isinstance(js, list) or jobs["total_count"] != len(js) or len(js) >= 100:
            raise Refused("incomplete job census")
        bad = []
        for j in js:
            if (
                j["run_id"] != row["id"]
                or j["head_sha"] != head
                or not positive(j["id"])
            ):
                raise Refused("job identity mismatch")
            if j["status"] == "completed" and j["conclusion"] in failure:
                bad.append({"id": j["id"], "conclusion": j["conclusion"]})
        # Individual terminal job identity stays stable even while the
        # workflow continues. Detect a known failure immediately.
        if not bad and row["status"] == "completed" and row["conclusion"] in failure:
            bad = [{"id": None, "conclusion": row["conclusion"]}]
        for job in bad:
            evidence = {
                "head": head,
                "run": row["id"],
                "attempt": row["run_attempt"],
                "workflow": row["workflow_id"],
                "job": job,
            }
            suffix = str(job["id"]) if job["id"] is not None else "run"
            out.append(
                Action(
                    "CI_FAILURE",
                    "role-c",
                    repo,
                    f"pr/{pr}",
                    head,
                    f"ci/{row['id']}/{row['run_attempt']}/{suffix}",
                    digest(canonical(evidence)),
                    repo == PRIVATE_REPO,
                )
            )
    after = read_api(f"{prefix}/pulls/{pr}")
    if (
        after["head"]["sha"] != head
        or after["state"] != "open"
        or after["merged"] is not False
    ):
        raise Refused("PR changed during CI observation")
    return out


def reviewer_event(
    directory: Path,
    *,
    repo: str,
    pr: int,
    head: str,
    tree: str,
    base: str,
    manifest: str,
    role: str,
    session: str,
) -> Action | None:
    # Exact local terminal binding; never execute reviewer output.
    if (
        repo not in (REPO, PRIVATE_REPO)
        or not positive(pr)
        or not hex_id(head, 40)
        or not hex_id(tree, 40)
        or not hex_id(base, 40)
        or not hex_id(manifest)
        or role not in {"domain", "assurance"}
        or not re.fullmatch(r"[0-9a-f-]{36}", session)
    ):
        raise Refused("invalid registered review subject")
    private(directory, directory=True)
    t = parse(read(directory / "terminal.json", private_parent=True))
    raw = read(directory / "response.json", private_parent=True)
    j = parse(raw)
    ev = [
        parse(line)
        for line in read(directory / "events.jsonl", private_parent=True).splitlines()
    ]
    if (
        t.get("exit") != 0
        or type(t["exit"]) is not int
        or t.get("turn_completed") is not True
        or t.get("role") != role
        or t.get("session") != session
        or t.get("head") != head
        or t.get("manifest_sha256") != manifest
        or t.get("response_sha256") != digest(raw)
        or j.get("role") != role
        or j.get("reviewer_session") != session
        or j.get("candidate_commit") != head
        or j.get("candidate_tree") != tree
        or j.get("base_sha") != base
        or j.get("merge_base_sha") != base
        or j.get("subject_manifest_sha256") != manifest
        or not ev
        or any(
            not isinstance(x, dict) or x.get("type") in {"turn.failed", "error"}
            for x in ev
        )
        or ev[-1].get("type") != "turn.completed"
        or [e.get("thread_id") for e in ev if e.get("type") == "thread.started"]
        != [session]
        or sum(e.get("type") == "turn.completed" for e in ev) != 1
    ):
        raise Refused("review terminal not verified")
    msgs = [
        e["item"].get("text")
        for e in ev
        if e.get("type") == "item.completed"
        and e.get("item", {}).get("type") == "agent_message"
    ]
    if not msgs or msgs[-1].strip() != raw.decode().strip():
        raise Refused("review response differs from terminal event")
    if j.get("disposition") == "ACCEPT":
        return None
    if j.get("disposition") != "WITHHOLD":
        raise Refused("unknown reviewer disposition")
    return Action(
        "REVIEW_WITHHOLD",
        "role-c",
        repo,
        f"pr/{pr}",
        head,
        f"review/{role}/{session}",
        digest(raw),
        repo == PRIVATE_REPO,
    )


def receipt_event(
    path: Path, *, expected_sha256: str, kind: str, role: str, repo: str
) -> Action:
    """Admit a pinned typed producer/handback/release receipt, not arbitrary text.

    The registered producer must independently qualify its receipt; the pin
    binds bytes, not the truth of an assertion or authority to release a HOLD.
    """
    raw = read(path)
    if digest(raw) != expected_sha256:
        raise Refused("registered receipt changed")
    item = Action.from_dict(parse(raw))
    if (
        kind not in {"PRODUCER_COMPLETE", "WRITER_HANDBACK", "DEPENDENCY_RELEASE"}
        or item.kind != kind
        or item.role != role
        or item.repo != repo
    ):
        raise Refused("receipt route mismatch")
    return item


def feed_events(entry: Json) -> Iterator[Action]:
    root = private(Path(entry["directory"]), directory=True)
    files = sorted(root.glob("*.json"))
    if len(files) > 10000:
        raise Refused(
            "feed census exceeds bound; archive only with receipt preservation"
        )
    for path in files:
        if not hex_id(path.stem):
            raise Refused("receipt filename must be exact SHA256")
        item = receipt_event(
            path,
            expected_sha256=path.stem,
            kind=entry["kind"],
            role=entry["role"],
            repo=entry["repo"],
        )
        if not item.source.startswith(entry["source"] + "/"):
            raise Refused("receipt producer identity mismatch")
        evidence = read(
            private(Path(entry["evidence_root"]), directory=True) / item.evidence_sha256
        )
        if digest(evidence) != item.evidence_sha256:
            raise Refused("producer evidence digest mismatch")
        yield item


def publish_feed(entry: Json, item: Action, evidence: bytes) -> str:
    if (
        item.kind != entry["kind"]
        or item.role != entry["role"]
        or item.repo != entry["repo"]
        or not item.source.startswith(entry["source"] + "/")
        or digest(evidence) != item.evidence_sha256
    ):
        raise Refused("producer envelope/evidence binding mismatch")
    item.verify()
    if len(evidence) > MAX_INPUT:
        raise Refused("producer evidence exceeds bound")

    def immutable(root: Path, name: str, raw: bytes) -> None:
        import tempfile

        private(root, directory=True)
        dest = root / name
        if dest.exists() or dest.is_symlink():
            if read(dest) != raw:
                raise Refused("immutable feed collision")
            return
        fd, tmp = tempfile.mkstemp(dir=root)
        path = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(path, dest)
            except FileExistsError as exc:
                if read(dest) != raw:
                    raise Refused("immutable feed collision") from exc
            dfd = os.open(root, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            path.unlink(missing_ok=True)

    immutable(Path(entry["evidence_root"]), item.evidence_sha256, evidence)
    raw = canonical(item.as_dict())
    immutable(Path(entry["directory"]), digest(raw) + ".json", raw)
    return item.id


def review_events(entry: Json) -> Iterator[Action]:
    """Discover the current frozen subject in a registered writer packet root."""
    repo, pr = entry["repo"], entry["pr"]
    p = gh_get(f"repos/{repo}/pulls/{pr}")
    if p["state"] != "open" or p["merged"] is not False:
        return
    head, base = p["head"]["sha"], p["base"]["sha"]
    if not hex_id(head, 40) or not hex_id(base, 40):
        raise Refused("invalid live review identity")
    root = private(Path(entry["packet_root"]), directory=True)
    matches = []
    for d in [root, *sorted(root.glob("round*"))]:
        if not d.is_dir() or d.is_symlink():
            continue
        private(d, directory=True)
        f = d / "frozen-receipt.json"
        if not f.exists():
            continue
        rec = parse(read(f, private_parent=True))
        if rec.get("head") == head and rec.get("base") == base:
            if digest(read(d / "manifest.tsv", private_parent=True)) != rec.get(
                "manifest_sha256"
            ):
                raise Refused("frozen manifest mismatch")
            matches.append(rec)
    if not matches:
        return
    if len(matches) != 1:
        raise Refused("ambiguous frozen review subject")
    rec = matches[0]
    commit = gh_get(f"repos/{repo}/git/commits/{head}")
    if commit["sha"] != head or commit["tree"]["sha"] != rec["tree"]:
        raise Refused("frozen tree differs from live commit")
    for role in ("domain", "assurance"):
        directory = Path(entry[role + "_root"]) / f"pr{pr}-{head[:8]}"
        if not (directory / "terminal.json").exists():
            continue
        item = reviewer_event(
            directory,
            repo=repo,
            pr=pr,
            head=head,
            tree=rec["tree"],
            base=base,
            manifest=rec["manifest_sha256"],
            role=role,
            session=entry[role + "_session"],
        )
        if item:
            yield item


def supervisor_events(
    entry: Json, restricted: bool, revision: str, *, now: datetime | None = None
) -> Iterator[Action]:
    root = private(Path(entry["root"]), directory=True)
    current = now or datetime.now(UTC)
    cycle = current.astimezone(UTC).strftime("%Y-%m-%dT%HZ")
    latest = root / "supervisor/latest.json"
    if not latest.exists():
        return
    rec = parse(read(latest))
    if rec.get("cycle") != cycle:
        return
    age = (current - datetime.fromisoformat(rec["at"])).total_seconds()
    if not 0 <= age <= 300 or rec.get("programme_certified") is not False:
        raise Refused("supervisor checkpoint stale or invalid")
    if rec["status"] not in {"WAIT_PUBLICATION", "WAIT_SEMANTIC"}:
        return
    cycle_dir = private(root / "camp-ops" / cycle, directory=True)
    state_path = cycle_dir / "state.json"
    state = parse(read(state_path))
    if state.get("cycle") != cycle or state.get("programme_certified") is not False:
        raise Refused("controller state cycle mismatch")
    repo = PRIVATE_REPO if restricted else REPO
    if rec["status"] == "WAIT_PUBLICATION":
        if restricted or state.get("heartbeat_publisher"):
            return
        marker = "CAMP WHALE | UTC cycle " + cycle
        body = rec.get("publication_body")
        if (
            rec.get("marker") != marker
            or not isinstance(body, str)
            or not body.startswith(marker + "\n")
            or state.get("scan_complete") is not True
        ):
            raise Refused("publication checkpoint not established")
        evidence = digest(body.encode())
        kind = "CAMP_PUBLICATION"
    else:
        active = state.get("active_batch")
        if not isinstance(active, dict):
            return
        name = active.get("file")
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or not hex_id(active.get("sha256"))
        ):
            raise Refused("invalid active semantic offer reference")
        # Trusted local collector may inspect the boundary field, but no body,
        # source key, restricted obligation or path enters the action queue.
        raw = read(cycle_dir / name)
        if digest(raw) != active["sha256"]:
            raise Refused("active semantic offer digest mismatch")
        offer = parse(raw)
        if type(offer.get("restricted")) is not bool:
            raise Refused("offer confidentiality not established")
        if offer["restricted"] is not restricted:
            return
        if "restricted" in rec and rec["restricted"] is not restricted:
            raise Refused("supervisor offer boundary drift")
        evidence = active["sha256"]
        kind = "CAMP_SEMANTIC"
    # A changed state after the observation invalidates this trigger.
    if parse(read(state_path)) != state or parse(read(latest)) != rec:
        raise Refused("supervisor checkpoint changed during observation")
    yield Action(
        kind,
        "role-c",
        repo,
        "cycle/" + cycle,
        revision,
        "camp-supervisor",
        evidence,
        restricted,
    )


def validate_profile(value: Json) -> None:
    repo = PRIVATE_REPO if value["restricted"] else REPO
    schemas = {
        "ci": {"repo", "pr"},
        "reviewers": {
            "directory",
            "repo",
            "pr",
            "head",
            "tree",
            "base",
            "manifest",
            "role",
            "session",
        },
        "review_scans": {
            "repo",
            "pr",
            "packet_root",
            "domain_root",
            "assurance_root",
            "domain_session",
            "assurance_session",
        },
        "receipts": {"path", "sha256", "kind", "role", "repo"},
        "feeds": {"directory", "evidence_root", "source", "kind", "role", "repo"},
        "executors": {
            "role",
            "executable",
            "sha256",
            "args",
            "custody",
            "qualification",
            "timeout",
            "receipt_root",
            "bindings",
        },
    }
    for field, keys in schemas.items():
        entries = value[field]
        if (
            not isinstance(entries, list)
            or len(entries) > 100
            or any(not isinstance(e, dict) or set(e) != keys for e in entries)
        ):
            raise Refused("invalid registered adapter schema")
        for e in entries:
            if "repo" in e and e["repo"] != repo:
                raise Refused("cross-boundary source profile")
            if "pr" in e and not positive(e["pr"]):
                raise Refused("invalid registered PR")
            if "kind" in e and (
                e["kind"]
                not in {"PRODUCER_COMPLETE", "WRITER_HANDBACK", "DEPENDENCY_RELEASE"}
                or e["role"] not in ROLES
            ):
                raise Refused("invalid receipt source route")
            if field == "feeds" and not token(e["source"]):
                raise Refused("invalid feed identity")
    supervisor = value["supervisor"]
    if supervisor is not None and (
        not isinstance(supervisor, dict)
        or set(supervisor) != {"root"}
        or not isinstance(supervisor["root"], str)
    ):
        raise Refused("invalid supervisor source registration")
    for e in value["executors"]:
        if (
            not isinstance(e["args"], list)
            or not all(isinstance(x, str) for x in e["args"])
            or not isinstance(e["bindings"], list)
            or any(
                not isinstance(x, list)
                or len(x) != 2
                or not isinstance(x[0], str)
                or not hex_id(x[1])
                for x in e["bindings"]
            )
        ):
            raise Refused("invalid executor bindings")
    roles = [e["role"] for e in value["executors"]]
    if len(roles) != len(set(roles)):
        raise Refused("duplicate executor role")
    wakes = value["wake"]
    if wakes is not None:
        if isinstance(wakes, dict):
            wakes = [wakes]
        if (
            value["restricted"]
            or not isinstance(wakes, list)
            or not 1 <= len(wakes) <= 3
        ):
            raise Refused("invalid wake registration")
        roles_seen = set()
        for w in wakes:
            if (
                not isinstance(w, dict)
                or set(w)
                != {
                    "endpoint",
                    "role",
                    "journal",
                    "journal_device",
                    "journal_inode",
                    "activation_after",
                }
                or not token(w["endpoint"])
                or w["role"] not in ROLES
                or w["role"] in roles_seen
                or not positive(w["journal_device"])
                or not positive(w["journal_inode"])
                or type(w["activation_after"]) is not int
                or w["activation_after"] < 0
            ):
                raise Refused("invalid wake registration")
            roles_seen.add(w["role"])


def verify_journal(w: Json) -> None:
    p = private(Path(w["journal"]) / "events.sqlite3")
    st = p.stat()
    if (st.st_dev, st.st_ino) != (w["journal_device"], w["journal_inode"]):
        raise Refused("journal identity changed; reconcile activation watermark")


def config(path: Path, expected: str) -> Json:
    raw = read(path)
    if not hex_id(expected) or digest(raw) != expected:
        raise Refused("explicit configuration pin required")
    value = parse(raw)
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "schema",
            "mode",
            "root",
            "restricted",
            "revision",
            "owner_receipt",
            "qualification_receipts",
            "ci",
            "reviewers",
            "review_scans",
            "receipts",
            "feeds",
            "executors",
            "wake",
            "supervisor",
        }
        or value["schema"] != "camp.action.v1"
        or value["mode"] not in {"qualification", "adopted"}
        or type(value["restricted"]) is not bool
        or not hex_id(value["revision"], 40)
        or not token(value["owner_receipt"])
        or not isinstance(value["qualification_receipts"], list)
        or len(value["qualification_receipts"]) != 2
        or not all(token(x) for x in value["qualification_receipts"])
        or len(set(value["qualification_receipts"])) != 2
    ):
        raise Refused(
            "default off; explicitly pinned qualification or adopted profile required"
        )
    validate_profile(value)
    return value


def source_subjects() -> dict[str, str]:
    root = Path(__file__).resolve().parent
    names = (
        "camp_action_queue.py",
        "camp_ops_gateway.py",
        "camp_ops_supervisor.py",
        "steward_dispatch.py",
    )
    return {name: digest((root / name).read_bytes()) for name in names}


def verify_adoption(
    cfg: Json,
    profile_sha: str,
    receipt_path: Path | None,
    receipt_sha: str | None,
    *,
    verify_live: bool = True,
) -> None:
    if cfg["mode"] == "qualification":
        if receipt_path is not None or receipt_sha is not None:
            raise Refused("qualification profile cannot acquire production authority")
        return
    if receipt_path is None or not hex_id(receipt_sha):
        raise Refused("separate adopted cutover receipt required")
    raw = read(receipt_path)
    if digest(raw) != receipt_sha:
        raise Refused("cutover receipt changed")
    rec = parse(raw)
    subjects = source_subjects()
    if (
        not isinstance(rec, dict)
        or set(rec)
        != {
            "schema",
            "status",
            "profile_sha256",
            "release",
            "subjects",
            "owner_receipt",
            "review_receipts",
            "endpoint_qualifications",
            "exclusive_handover_receipt",
        }
        or rec["schema"] != "camp.action.adoption.v1"
        or rec["status"] != "ADOPTED"
        or rec["profile_sha256"] != profile_sha
        or rec["release"] != cfg["revision"]
        or rec["subjects"] != subjects
        or rec["owner_receipt"] != cfg["owner_receipt"]
        or rec["review_receipts"] != cfg["qualification_receipts"]
        or not token(rec["exclusive_handover_receipt"])
        or not isinstance(rec["endpoint_qualifications"], dict)
        or rec["endpoint_qualifications"]
        != {e["role"]: e["qualification"] for e in cfg["executors"]}
        or not cfg["executors"]
    ):
        raise Refused("exact independently qualified action cutover absent")
    if not verify_live:
        return
    # The release must actually be reachable from protected main and the
    # deployed bytes must equal the corresponding Git object contents.
    # This is a pin guard; it does not authenticate owner/agent assertions.
    prefix = "repos/" + REPO
    main = gh_get(prefix + "/git/ref/heads/main")["object"]["sha"]
    release = cfg["revision"]
    if not hex_id(main, 40):
        raise Refused("invalid protected main")
    if release != main:
        relation = gh_get(f"{prefix}/compare/{release}...{main}")
        if (
            relation.get("status") != "ahead"
            or relation.get("merge_base_commit", {}).get("sha") != release
        ):
            raise Refused("action release not on protected main")
    obj = gh_get(f"{prefix}/git/commits/{release}")
    if obj.get("sha") != release:
        raise Refused("release commit mismatch")
    tree = gh_get(f"{prefix}/git/trees/{obj['tree']['sha']}")
    dirs = [x for x in tree["tree"] if x["path"] == "scripts" and x["type"] == "tree"]
    if tree.get("truncated") is not False or len(dirs) != 1:
        raise Refused("release scripts tree incomplete")
    files = gh_get(f"{prefix}/git/trees/{dirs[0]['sha']}")
    if files.get("truncated") is not False:
        raise Refused("release scripts blobs incomplete")
    by_name = {x["path"]: x for x in files["tree"]}
    for name in subjects:
        data = (Path(__file__).resolve().parent / name).read_bytes()
        blob = hashlib.sha1(
            b"blob " + str(len(data)).encode() + b"\0" + data, usedforsecurity=False
        ).hexdigest()
        if by_name.get(name, {}).get("type") != "blob" or by_name[name]["sha"] != blob:
            raise Refused("deployed bytes differ from landed release")


def launch_agent(
    profile: Path,
    profile_sha: str,
    receipt: Path,
    receipt_sha: str,
    python: Path,
    command: str,
    role: str | None = None,
) -> bytes:
    if (
        command not in {"poll", "work"}
        or (command == "work" and role not in ROLES)
        or (command == "poll" and role is not None)
    ):
        raise Refused("invalid launch role")
    if not python.is_absolute() or not python.is_file():
        raise Refused("absolute governed interpreter required")
    cfg = config(profile, profile_sha)
    if cfg["mode"] != "adopted":
        raise Refused("launch definition requires adopted profile")
    verify_adoption(cfg, profile_sha, receipt, receipt_sha)
    if role is not None and role not in {e["role"] for e in cfg["executors"]}:
        raise Refused("unregistered worker role")
    lane = "restricted" if cfg["restricted"] else "general"
    label = "org.dutchbay.camp-action-" + lane + "-" + (role or "poll")
    args = [
        str(python),
        "-E",
        "-s",
        "-B",
        str(Path(__file__).resolve()),
        "--config",
        str(profile),
        "--sha256",
        profile_sha,
        "--adoption",
        str(receipt),
        "--adoption-sha256",
        receipt_sha,
        command,
    ]
    if role:
        args.extend(["--role", role])
    return plistlib.dumps(
        {
            "Label": label,
            "ProgramArguments": args,
            "RunAtLoad": False,
            "KeepAlive": False,
            "StartInterval": 30,
            "ProcessType": "Background",
            "ThrottleInterval": 30,
        }
    )


def source_batches(cfg: Json) -> Iterator[tuple[str, Callable[[], Iterator[Action]]]]:
    def ci_source(e: Json) -> Iterator[Action]:
        yield from ci_events(e["repo"], e["pr"])

    for entry in cfg["ci"]:
        yield "ci", partial(ci_source, entry)

    def static_review(e: Json) -> Iterator[Action]:
        if not Path(e["directory"], "terminal.json").exists():
            return
        item = reviewer_event(
            Path(e["directory"]),
            repo=e["repo"],
            pr=e["pr"],
            head=e["head"],
            tree=e["tree"],
            base=e["base"],
            manifest=e["manifest"],
            role=e["role"],
            session=e["session"],
        )
        if item:
            p = gh_get(f"repos/{item.repo}/pulls/{e['pr']}")
            if (
                p["state"] == "open"
                and p["merged"] is False
                and p["head"]["sha"] == item.revision
                and p["base"]["sha"] == e["base"]
            ):
                yield item

    for entry in cfg["reviewers"]:
        yield "review", partial(static_review, entry)
    for entry in cfg["review_scans"]:
        yield "review", partial(review_events, entry)

    def static_receipt(e: Json) -> Iterator[Action]:
        receipt = Path(e["path"])
        if receipt.exists():
            yield receipt_event(
                receipt,
                expected_sha256=e["sha256"],
                kind=e["kind"],
                role=e["role"],
                repo=e["repo"],
            )

    for entry in cfg["receipts"]:
        yield "receipt", partial(static_receipt, entry)
    for entry in cfg["feeds"]:
        yield "feed", partial(feed_events, entry)
    if cfg["supervisor"] is not None:
        yield "supervisor", lambda: supervisor_events(
            cfg["supervisor"], cfg["restricted"], cfg["revision"]
        )


def observations(cfg: Json) -> Iterator[Action]:
    for _, source in source_batches(cfg):
        yield from source()


def poll(queue: Queue, cfg: Json) -> Json:
    count = 0
    errors = []
    for name, source in source_batches(cfg):
        try:
            # Complete one source observation before writing its actions.
            items = list(source())
            for item in items:
                queue.enqueue(item)
                count += 1
        except (
            Refused,
            ValueError,
            KeyError,
            TypeError,
            OSError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            errors.append({"source": name, "error_type": type(exc).__name__})
    return {
        "observed": count,
        "errors": errors,
        "status": "PARTIAL" if errors else "OBSERVED",
    }


def route_for(cfg: Json, role: str) -> Json | None:
    routes = cfg["wake"]
    if routes is None:
        return None
    if isinstance(routes, dict):
        routes = [routes]
    return next((w for w in routes if w["role"] == role), None)


def current_action(item: Action, cfg: Json) -> bool:
    if item.kind == "STEWARD_WAKE":
        w = route_for(cfg, item.role)
        if w is None or cfg["revision"] != item.revision:
            return False
        verify_journal(w)
        with steward.source(Path(w["journal"])) as src:
            if not steward.fresh(src, time.time()):
                raise Refused("STEWARD source stale")
            # Rebuild the exact delivered metadata range before execution.
            m = re.fullmatch(r"journal/([0-9]+)/([1-9][0-9]*)", item.subject)
            if m is None:
                raise Refused("invalid journal range")
            after, through = map(int, m.groups())
            if after < w.get("activation_after", 0):
                raise Refused("wake predates activation watermark")
            rows = src.execute(
                "SELECT seq,kind,issue FROM events WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?",
                (after, through, steward.BATCH_SIZE + 1),
            ).fetchall()
            if (
                not rows
                or len(rows) > steward.BATCH_SIZE
                or through - after > steward.BATCH_SIZE
                or [x["seq"] for x in rows] != list(range(after + 1, through + 1))
            ):
                return False
            if any(
                x["kind"] not in steward.KINDS | {"STARTED", "STOPPED"} for x in rows
            ):
                raise Refused("unknown journal event kind")
            body = {
                "protocol": 1,
                "role": item.role,
                "endpoint": w["endpoint"],
                "after": after,
                "through": through,
                "events": [
                    steward.metadata(x) for x in rows if x["kind"] in steward.KINDS
                ],
                "action": "reconcile_read_only",
            }
            return digest(canonical(body)) == item.evidence_sha256
    # Source-specific exact revalidation; never treat old failed runs as current.
    narrowed = {
        **cfg,
        "ci": [],
        "reviewers": [],
        "review_scans": [],
        "receipts": [],
        "feeds": [],
        "supervisor": None,
    }
    if item.kind == "CI_FAILURE":
        narrowed["ci"] = [
            e
            for e in cfg["ci"]
            if e["repo"] == item.repo and f"pr/{e['pr']}" == item.subject
        ]
    elif item.kind == "REVIEW_WITHHOLD":
        for key in ("reviewers", "review_scans"):
            narrowed[key] = [
                e
                for e in cfg[key]
                if e["repo"] == item.repo and f"pr/{e['pr']}" == item.subject
            ]
    elif item.kind in {"CAMP_PUBLICATION", "CAMP_SEMANTIC"}:
        narrowed["supervisor"] = cfg["supervisor"]
    else:
        for key in ("receipts", "feeds"):
            narrowed[key] = [
                e
                for e in cfg[key]
                if e["repo"] == item.repo
                and e["kind"] == item.kind
                and e["role"] == item.role
            ]
    return any(x.id == item.id for x in observations(narrowed))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument(
        "command",
        choices=[
            "poll",
            "work",
            "tick",
            "loop",
            "wake",
            "status",
            "resolve",
            "emit",
            "launch-agent",
        ],
    )
    parser.add_argument("--adoption", type=Path)
    parser.add_argument("--adoption-sha256")
    parser.add_argument("--role", choices=sorted(ROLES))
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--python", type=Path)
    parser.add_argument("--service", choices=["poll", "work"])
    parser.add_argument("--resolution", type=Path)
    parser.add_argument("--resolution-sha256")
    args = parser.parse_args(argv)
    global STOP

    def stop(_signum: int, _frame: object) -> None:
        global STOP
        STOP = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        cfg = config(args.config, args.sha256)
        verify_adoption(cfg, args.sha256, args.adoption, args.adoption_sha256)
        queue = Queue(Path(cfg["root"]), cfg["restricted"])
        if args.command == "wake":
            req = parse(sys.stdin.buffer.read(MAX_INPUT + 1))
            w = route_for(cfg, req.get("role", "")) if isinstance(req, dict) else None
            if w is None:
                raise Refused("wake route not registered")
            verify_journal(w)
            result = queue.wake(
                req,
                endpoint=w["endpoint"],
                role=w["role"],
                journal=Path(w["journal"]),
                revision=cfg["revision"],
                activation_after=w["activation_after"],
            )
            print(canonical(result).decode())
            return 0
        if args.command == "emit":
            if args.evidence is None:
                raise Refused("exact producer evidence required")
            item = Action.from_dict(parse(sys.stdin.buffer.read(MAX_INPUT + 1)))
            matches = [
                e
                for e in cfg["feeds"]
                if e["kind"] == item.kind
                and e["role"] == item.role
                and e["repo"] == item.repo
                and item.source.startswith(e["source"] + "/")
            ]
            if len(matches) != 1:
                raise Refused("registered producer route not unique")
            print(
                canonical(
                    {"action_id": publish_feed(matches[0], item, read(args.evidence))}
                ).decode()
            )
            return 0
        if args.command == "launch-agent":
            if (
                args.adoption is None
                or args.adoption_sha256 is None
                or args.python is None
                or args.service is None
            ):
                raise Refused("adopted launch inputs required")
            sys.stdout.buffer.write(
                launch_agent(
                    args.config,
                    args.sha256,
                    args.adoption,
                    args.adoption_sha256,
                    args.python,
                    args.service,
                    args.role,
                )
            )
            return 0
        if args.command == "resolve":
            if args.resolution is None or not hex_id(args.resolution_sha256):
                raise Refused("independent reconciliation receipt required")
            raw = read(args.resolution)
            if digest(raw) != args.resolution_sha256:
                raise Refused("resolution receipt digest mismatch")
            rec = parse(raw)
            if (
                not isinstance(rec, dict)
                or set(rec)
                != {
                    "schema",
                    "action_id",
                    "attempt",
                    "outcome",
                    "owner_receipt",
                    "independent_receipt",
                    "receiver_evidence_sha256",
                }
                or rec["schema"] != "camp.action.resolution.v1"
                or not token(rec["owner_receipt"])
                or not token(rec["independent_receipt"])
                or rec["owner_receipt"] == rec["independent_receipt"]
                or not hex_id(rec["receiver_evidence_sha256"])
            ):
                raise Refused("invalid independently reconciled outcome")
            if (
                args.evidence is None
                or digest(read(args.evidence)) != rec["receiver_evidence_sha256"]
            ):
                raise Refused("exact receiver reconciliation evidence required")
            with queue.db() as db:
                row = db.execute(
                    "SELECT role FROM actions WHERE id=? AND attempt=? AND status='UNKNOWN'",
                    (rec["action_id"], rec["attempt"]),
                ).fetchone()
            if row is None:
                raise Refused("unknown action not found")
            matches = [e for e in cfg["executors"] if e["role"] == row["role"]]
            if len(matches) != 1:
                raise Refused("registered reconciliation custody missing")
            with lock(Path(matches[0]["custody"])):
                queue.resolve_unknown(
                    rec["action_id"], rec["attempt"], rec["outcome"], digest(raw)
                )
            print(canonical({"status": "RECONCILED"}).decode())
            return 0
        if args.command == "status":
            print(canonical(queue.counts()).decode())
            return 0

        def tick() -> bool:
            ok = True
            # Serialize collector ticks; never hold this across a separate
            # STEWARD wake enqueue (SQLite transactions serialize writes).
            if args.command in {"poll", "tick", "loop"}:
                with lock(queue.root / "poll.lock"):
                    result = poll(queue, cfg)
                    print(canonical(result).decode(), flush=True)
                    ok = not result["errors"]
            if args.command in {"work", "tick", "loop"}:
                for e in cfg["executors"]:
                    if args.role is not None and e["role"] != args.role:
                        continue
                    if STOP:
                        break
                    executor = Executor(
                        e["role"],
                        Path(e["executable"]),
                        e["sha256"],
                        tuple(e["args"]),
                        Path(e["custody"]),
                        e["qualification"],
                        e["timeout"],
                        Path(e["receipt_root"]),
                        tuple((Path(x[0]), x[1]) for x in e["bindings"]),
                    )
                    try:
                        status = work_once(
                            queue, executor, lambda item: current_action(item, cfg)
                        )
                    except Refused:
                        status = "BLOCKED"
                    print(
                        canonical({"role": executor.role, "status": status}).decode(),
                        flush=True,
                    )
                    if status not in {"IDLE", "DONE", "STALE"}:
                        ok = False
            return ok

        # Source poll and separate role workers have independent custody.
        # Each role work_once has its own lock and the external writer lock.
        while not STOP:
            if config(args.config, args.sha256) != cfg:
                raise Refused("profile changed")
            verify_adoption(
                cfg, args.sha256, args.adoption, args.adoption_sha256, verify_live=False
            )
            ok = tick()
            if args.command != "loop":
                return 0 if ok else 75
            for _ in range(30):
                if STOP:
                    break
                time.sleep(1)
        return 130 if STOP else 0
    except (
        Refused,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(
            canonical({"status": "BLOCKED", "error_type": type(exc).__name__}).decode(),
            file=sys.stderr,
        )
        return 78


if __name__ == "__main__":
    raise SystemExit(main())
