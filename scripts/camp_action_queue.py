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
import math
import os
import plistlib
import re
import shutil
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
from functools import lru_cache, partial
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
MAX_CHECKPOINT_BYTES = 64 * 1024 * 1024
MAX_QUEUE_ROWS = 100_000
STOP = False


class Refused(RuntimeError):
    """A prerequisite is missing or an ambiguous side effect requires reconciliation."""


class NotStarted(Refused):
    """STOP established before any external recipient was started."""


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

    def number(value: str) -> float:
        result = float(value)
        if not math.isfinite(result):
            raise Refused("nonfinite JSON")
        return result

    return json.loads(
        raw, object_pairs_hook=pairs, parse_constant=reject, parse_float=number
    )


def hex_id(
    value: Any,
    length: int = 64,  # arch01: SHA-256 hex digest character length
) -> bool:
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
def custody_handle(path: Path, *, create: bool = False) -> Iterator[Any]:
    """Apply one file-admission contract to validation and lock acquisition.

    An executor's registered lock must already exist and be openable read/write.
    Internal locks may be created. No verification call acquires the flock;
    a legitimate busy worker is not an invalid route.
    """
    private(path.parent, directory=True)
    if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
        raise Refused("unsafe custody lock")
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise Refused("existing writable custody lock required") from exc
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        try:
            named = path.lstat()
        except OSError as exc:
            raise Refused("custody lock identity changed") from exc
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o022
            or st.st_mode & 0o600 != 0o600
            or (named.st_dev, named.st_ino, named.st_mode, named.st_uid)
            != (st.st_dev, st.st_ino, st.st_mode, st.st_uid)
        ):
            raise Refused("unsafe custody lock")
        private(path.parent, directory=True)
        yield f


@contextlib.contextmanager
def lock(path: Path, *, create: bool = True) -> Iterator[None]:
    with custody_handle(path, create=create) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("exclusive custody busy") from exc
        yield


def _custody_identity(handle: Any) -> tuple[int, int]:
    st = os.fstat(handle.fileno())
    return st.st_dev, st.st_ino


def _distinct_custody(internal: Any, external: Any) -> None:
    if _custody_identity(internal) == _custody_identity(external):
        raise Refused("external custody aliases internal worker lock")


def _internal_custody_targets(root: Path, anchor: Path | None) -> tuple[Path, ...]:
    targets = [
        root / "poll.lock",
        root / "actions.sqlite3",
        *(root / f"{r}.worker.lock" for r in sorted(ROLES)),
    ]
    if anchor is not None:
        targets.extend(
            (
                anchor / "checkpoint.lock",
                anchor / "checkpoint.jsonl",
                anchor / "provisioned.json",
            )
        )
    return tuple(targets)


def _check_external_custody_boundary(
    root: Path, custody: Path, external: Any, anchor: Path | None = None
) -> None:
    private(root, directory=True)
    effective_anchor = (
        anchor
        if anchor is not None
        else root.parent / ("." + root.name + ".action-checkpoint")
    )
    if anchor is not None:
        private(anchor, directory=True)
    if paths_overlap(custody, root) or paths_overlap(custody, effective_anchor):
        raise Refused("external custody aliases internal worker lock or queue custody")
    ext_id = _custody_identity(external)
    check_anchor = (
        effective_anchor
        if (
            anchor is not None
            or effective_anchor.exists()
            or effective_anchor.is_symlink()
        )
        else None
    )
    if check_anchor is not None and anchor is None:
        private(check_anchor, directory=True)
    for candidate in _internal_custody_targets(root, check_anchor):
        try:
            st = candidate.lstat()
        except FileNotFoundError:
            continue
        if (st.st_dev, st.st_ino) == ext_id:
            raise Refused(
                "external custody aliases internal worker lock or queue custody"
            )


def verify_worker_custody(
    root: Path, role: str, custody: Path, *, anchor: Path | None = None
) -> None:
    """Validate custody against queue/checkpoint locks without creating or locking."""
    if role not in ROLES:
        raise Refused("unqualified executor")
    internal = root / (role + ".worker.lock")
    with custody_handle(custody) as external:
        _check_external_custody_boundary(root, custody, external, anchor)
        try:
            internal.lstat()
        except FileNotFoundError:
            return
        with custody_handle(internal) as worker:
            _distinct_custody(worker, external)


@contextlib.contextmanager
def worker_custody(
    root: Path, role: str, custody: Path, *, anchor: Path | None = None
) -> Iterator[None]:
    """Acquire distinct, verified descriptors in the same order for both callers."""
    if role not in ROLES:
        raise Refused("unqualified executor")
    internal = root / (role + ".worker.lock")
    with custody_handle(custody) as external:
        _check_external_custody_boundary(root, custody, external, anchor)
        with custody_handle(internal, create=True) as worker:
            _distinct_custody(worker, external)
            for handle in (worker, external):
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
    replaces: str | None = None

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
            "replaces",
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
            dependencies=tuple(sorted(deps)),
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
        if self.replaces is not None and (
            self.kind != "DEPENDENCY_RELEASE"
            or not hex_id(self.replaces)
            or self.replaces in self.dependencies
        ):
            raise Refused("invalid dependency replacement lineage")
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
            "dependencies": sorted(self.dependencies),
            "replaces": self.replaces,
        }

    @property
    def id(self) -> str:
        self.verify()
        return digest(canonical(self.as_dict()))


SCHEMA = """
CREATE TABLE config(singleton INTEGER PRIMARY KEY CHECK(singleton=1),restricted INTEGER NOT NULL,
 mode TEXT NOT NULL,epoch TEXT NOT NULL,generation INTEGER NOT NULL);
CREATE TABLE actions(id TEXT PRIMARY KEY,body BLOB NOT NULL,role TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('PENDING','RUNNING','DONE','STALE','BLOCKED','UNKNOWN')),
 created REAL NOT NULL,attempt TEXT,receipt BLOB,not_before REAL NOT NULL DEFAULT 0);
CREATE TABLE dependencies(action_id TEXT NOT NULL REFERENCES actions(id),predecessor TEXT NOT NULL,
 PRIMARY KEY(action_id,predecessor));
CREATE TABLE replacements(prior TEXT PRIMARY KEY REFERENCES actions(id),
 replacement TEXT NOT NULL UNIQUE REFERENCES actions(id));
CREATE TABLE attempts(id TEXT PRIMARY KEY,action_id TEXT NOT NULL REFERENCES actions(id),
 started REAL NOT NULL,finished REAL,status TEXT NOT NULL,receipt BLOB);
CREATE TABLE wake_requests(attempt TEXT PRIMARY KEY,request_sha TEXT NOT NULL,
 action_id TEXT NOT NULL REFERENCES actions(id));
PRAGMA user_version=2;
"""


class Queue:
    def __init__(
        self,
        root: Path,
        restricted: bool,
        *,
        mode: str = "qualification",
        checkpoint: Json | None = None,
        outcome_authorities: Json | None = None,
    ):
        self.root = private(root, directory=True)
        self.restricted = restricted
        self.mode = mode
        self.checkpoint = checkpoint
        self.outcome_authorities = outcome_authorities or {}
        if mode == "adopted":
            validate_outcome_authorities(self.outcome_authorities, self.root)
        elif self.outcome_authorities:
            raise Refused("qualification cannot register adopted outcome authority")
        if mode not in {"qualification", "adopted"} or (
            mode == "adopted" and checkpoint is None
        ):
            raise Refused("adopted queue requires independent checkpoint custody")
        if checkpoint is None:
            self.anchor = root.parent / ("." + root.name + ".action-checkpoint")
            self.anchor.mkdir(mode=0o700, exist_ok=True)
        else:
            validate_checkpoint(checkpoint)
            self.anchor = Path(checkpoint["root"])
        self.check_anchor()

    def check_anchor(self) -> None:
        private(self.root, directory=True)
        private(self.anchor, directory=True)
        if (
            self.anchor == self.root
            or self.anchor.is_relative_to(self.root)
            or self.root.is_relative_to(self.anchor)
        ):
            raise Refused("checkpoint must be outside queue backup boundary")
        if self.checkpoint is not None:
            st = self.anchor.stat()
            if (st.st_dev, st.st_ino) != (
                self.checkpoint["device"],
                self.checkpoint["inode"],
            ):
                raise Refused("independent checkpoint identity changed")

    @property
    def journal_path(self) -> Path:
        return self.anchor / "checkpoint.jsonl"

    @property
    def genesis_path(self) -> Path:
        return self.anchor / "provisioned.json"

    def genesis(self, epoch: str) -> Json:
        return {
            "schema": "camp.action.genesis.v1",
            "root": str(self.root),
            "restricted": self.restricted,
            "mode": self.mode,
            "epoch": epoch,
            "outcome_authorities_sha256": digest(canonical(self.outcome_authorities)),
        }

    def reserve_genesis(self, epoch: str) -> None:
        # The independent marker precedes even database creation; a missing
        # database and log cannot masquerade as a never-provisioned queue.
        p = self.genesis_path
        with os.fdopen(
            os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
            "wb",
        ) as f:
            f.write(canonical(self.genesis(epoch)))
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(self.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def state_sha(self, db: sqlite3.Connection) -> str:
        """Exact bounded logical database census, including schema and metadata."""
        h = hashlib.sha256()
        count = 0
        queries = (
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name",
            "SELECT * FROM config ORDER BY singleton",
            "SELECT * FROM actions ORDER BY id",
            "SELECT * FROM dependencies ORDER BY action_id,predecessor",
            "SELECT * FROM replacements ORDER BY prior",
            "SELECT * FROM attempts ORDER BY id",
            "SELECT * FROM wake_requests ORDER BY attempt",
        )
        for sql in queries:
            h.update(sql.encode() + b"\n")
            for row in db.execute(sql):
                count += 1
                if count > MAX_QUEUE_ROWS:
                    raise Refused("queue census exceeds qualification bound")
                values = [
                    (
                        {"bytes_sha256": digest(x), "length": len(x)}
                        if isinstance(x, bytes)
                        else x
                    )
                    for x in row
                ]
                raw = canonical(values)
                h.update(len(raw).to_bytes(8, "big"))
                h.update(raw)
        return h.hexdigest()

    def config_row(self, db: sqlite3.Connection) -> sqlite3.Row:
        if db.execute("PRAGMA user_version").fetchone()[0] != 2:
            raise Refused(
                "unsupported or legacy action database; independent migration required"
            )
        rows = db.execute("SELECT * FROM config").fetchall()
        if len(rows) != 1:
            raise Refused("queue configuration census mismatch")
        row = rows[0]
        if not isinstance(row, sqlite3.Row):
            raise Refused("queue configuration row type mismatch")
        if (
            row["singleton"] != 1
            or row["restricted"] != int(self.restricted)
            or row["mode"] != self.mode
            or not hex_id(row["epoch"], 32)
            or type(row["generation"]) is not int
            or row["generation"] < 0
            or (
                self.checkpoint is not None and row["epoch"] != self.checkpoint["epoch"]
            )
        ):
            raise Refused("queue confidentiality, mode or epoch mismatch")
        return row

    def checkpoint_tip(self) -> Json:
        self.check_anchor()
        p = private(self.journal_path)
        with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            st = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or st.st_mode & 0o077
            ):
                raise Refused("unsafe independent checkpoint")
            raw = f.read(MAX_CHECKPOINT_BYTES + 1)
        if not raw or len(raw) > MAX_CHECKPOINT_BYTES or not raw.endswith(b"\n"):
            raise Refused("independent checkpoint missing, partial or oversized")
        previous = "0" * 64
        tip: Json = {}
        epoch = None
        for generation, line in enumerate(raw.splitlines()):
            rec = parse(line)
            if (
                not isinstance(rec, dict)
                or set(rec)
                != {
                    "schema",
                    "root",
                    "restricted",
                    "mode",
                    "epoch",
                    "generation",
                    "state_sha256",
                    "previous_sha256",
                }
                or rec["schema"] != "camp.action.checkpoint.v1"
                or rec["root"] != str(self.root)
                or rec["restricted"] is not self.restricted
                or rec["mode"] != self.mode
                or not hex_id(rec["epoch"], 32)
                or (epoch is not None and epoch != rec["epoch"])
                or type(rec["generation"]) is not int
                or rec["generation"] != generation
                or not hex_id(rec["state_sha256"])
                or rec["previous_sha256"] != previous
                or line != canonical(rec)
            ):
                raise Refused("independent checkpoint chain invalid")
            epoch = rec["epoch"]
            previous = digest(line)
            tip = rec
        if self.checkpoint is not None and tip["epoch"] != self.checkpoint["epoch"]:
            raise Refused("checkpoint epoch changed")
        if parse(read(self.genesis_path)) != self.genesis(tip["epoch"]):
            raise Refused("independent genesis identity changed")
        return tip

    def verify_checkpoint(self, db: sqlite3.Connection) -> Json:
        row = self.config_row(db)
        tip = self.checkpoint_tip()
        if (
            row["epoch"] != tip["epoch"]
            or row["generation"] != tip["generation"]
            or self.state_sha(db) != tip["state_sha256"]
        ):
            raise Refused(
                "queue checkpoint mismatch; stale restore or interrupted commit requires independent reconciliation"
            )
        return tip

    def append_checkpoint(self, db: sqlite3.Connection, prior: Json | None) -> None:
        row = self.config_row(db)
        rec = {
            "schema": "camp.action.checkpoint.v1",
            "root": str(self.root),
            "restricted": self.restricted,
            "mode": self.mode,
            "epoch": row["epoch"],
            "generation": row["generation"],
            "state_sha256": self.state_sha(db),
            "previous_sha256": (
                digest(canonical(prior)) if prior is not None else "0" * 64
            ),
        }
        raw = canonical(rec) + b"\n"
        p = self.journal_path
        flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW
        if prior is None:
            flags |= os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(p, flags, 0o600), "ab") as f:
            st = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or st.st_mode & 0o077
                or st.st_size + len(raw) > MAX_CHECKPOINT_BYTES
            ):
                raise Refused("unsafe or exhausted checkpoint storage")
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        fd = os.open(self.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def db(self, *, provision: bool = False) -> Iterator[sqlite3.Connection]:
        p = self.root / "actions.sqlite3"
        self.check_anchor()
        db = None
        try:
            with lock(self.anchor / "checkpoint.lock"):
                for x in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
                    if x.exists() or x.is_symlink():
                        private(x)
                present = p.exists()
                anchor_present = (
                    self.journal_path.exists() or self.journal_path.is_symlink()
                )
                marker_present = (
                    self.genesis_path.exists() or self.genesis_path.is_symlink()
                )
                if not (present == anchor_present == marker_present):
                    raise Refused(
                        "queue/checkpoint pair incomplete; independent recovery required"
                    )
                if not present:
                    if self.mode == "adopted" and not provision:
                        raise Refused("adopted queue must be explicitly provisioned")
                    epoch = (
                        self.checkpoint["epoch"]
                        if self.checkpoint is not None
                        else uuid.uuid4().hex
                    )
                    self.reserve_genesis(epoch)
                    os.close(
                        os.open(
                            p,
                            os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                            0o600,
                        )
                    )
                private(p)
                db = sqlite3.connect(p, timeout=5, isolation_level=None)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                try:
                    if not present:
                        for statement in SCHEMA.split(";"):
                            if statement.strip():
                                db.execute(statement)
                        db.execute(
                            "INSERT INTO config VALUES(1,?,?,?,0)",
                            (int(self.restricted), self.mode, epoch),
                        )
                        self.append_checkpoint(db, None)
                    else:
                        self.verify_checkpoint(db)
                    db.execute("COMMIT")
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
            yield db
        finally:
            if db is not None:
                db.close()

    @contextlib.contextmanager
    def transaction(self, db: sqlite3.Connection) -> Iterator[None]:
        # External anchor precedes SQLite commit. A crash between those durable
        # writes is intentionally a blocked mismatch, never inferred rollback.
        self.check_anchor()
        with lock(self.anchor / "checkpoint.lock"):
            db.execute("BEGIN IMMEDIATE")
            try:
                prior = self.verify_checkpoint(db)
                yield
                row = self.config_row(db)
                if (
                    row["generation"] != prior["generation"]
                    or row["epoch"] != prior["epoch"]
                ):
                    raise Refused(
                        "queue epoch/generation mutated outside checkpoint protocol"
                    )
                if self.state_sha(db) != prior["state_sha256"]:
                    db.execute(
                        "UPDATE config SET generation=generation+1 WHERE singleton=1"
                    )
                    self.append_checkpoint(db, prior)
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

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
        if item.kind == "DEPENDENCY_RELEASE":
            lineage = []
            for row in db.execute("SELECT * FROM actions WHERE role=?", (item.role,)):
                old = self.bound_row(db, row)
                if (old.kind, old.repo, old.subject, old.source) == (
                    item.kind,
                    item.repo,
                    item.subject,
                    item.source,
                ):
                    lineage.append((old, row))
            tips = [
                (old, row)
                for old, row in lineage
                if not db.execute(
                    "SELECT 1 FROM replacements WHERE prior=?", (old.id,)
                ).fetchone()
            ]
            if not lineage:
                if item.replaces is not None:
                    raise Refused("replacement lineage has no predecessor")
            else:
                if len(tips) != 1 or item.replaces != tips[0][0].id:
                    raise Refused(
                        "dependency release requires unique replacement lineage"
                    )
                old, row = tips[0]
                prior_receipt = parse(row["receipt"]) if row["receipt"] else {}
                if row["status"] == "PENDING" and row["attempt"] is None:
                    missing = [
                        dep
                        for dep in old.dependencies
                        if db.execute(
                            "SELECT 1 FROM actions WHERE id=?", (dep,)
                        ).fetchone()
                        is None
                    ]
                    attempted = db.execute(
                        "SELECT 1 FROM attempts WHERE action_id=?", (old.id,)
                    ).fetchone()
                    if not missing or attempted:
                        raise Refused(
                            "pending replacement requires missing prerequisite and no dispatch history"
                        )
                    db.execute(
                        "UPDATE actions SET status='BLOCKED',receipt=? WHERE id=?",
                        (
                            canonical(
                                {
                                    "phase": "dependency",
                                    "reason": "explicit replacement of unstarted missing prerequisites",
                                    "missing": sorted(missing),
                                    "replacement": ident,
                                }
                            ),
                            old.id,
                        ),
                    )
                elif (
                    row["status"] != "BLOCKED"
                    or not isinstance(prior_receipt, dict)
                    or prior_receipt.get("phase") != "dependency"
                ):
                    raise Refused(
                        "replacement requires terminal dependency-blocked predecessor"
                    )
        db.execute(
            "INSERT INTO actions(id,body,role,status,created,attempt,receipt) VALUES(?,?,?,'PENDING',?,NULL,NULL)",
            (ident, raw, item.role, time.time()),
        )
        db.executemany(
            "INSERT INTO dependencies VALUES(?,?)",
            [(ident, x) for x in item.dependencies],
        )
        if item.replaces is not None:
            db.execute("INSERT INTO replacements VALUES(?,?)", (item.replaces, ident))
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

    def bound_row(self, db: sqlite3.Connection, row: sqlite3.Row) -> Action:
        """Verify the canonical immutable action and its persisted edges."""
        item = Action.from_dict(parse(row["body"]))
        if (
            item.id != row["id"]
            or item.role != row["role"]
            or item.restricted is not self.restricted
            or canonical(item.as_dict()) != row["body"]
        ):
            raise Refused("queue record identity mismatch")
        edges = [
            x[0]
            for x in db.execute(
                "SELECT predecessor FROM dependencies WHERE action_id=? ORDER BY predecessor",
                (item.id,),
            )
        ]
        if edges != sorted(item.dependencies):
            raise Refused("dependency edges differ from immutable action")
        lineage = [
            x[0]
            for x in db.execute(
                "SELECT prior FROM replacements WHERE replacement=?", (item.id,)
            )
        ]
        if lineage != ([] if item.replaces is None else [item.replaces]):
            raise Refused("replacement lineage differs from immutable action")
        return item

    def verify_release_tip(self, db: sqlite3.Connection, item: Action) -> None:
        siblings = {}
        for row in db.execute("SELECT * FROM actions WHERE role=?", (item.role,)):
            old = self.bound_row(db, row)
            if (old.kind, old.repo, old.subject, old.source) == (
                item.kind,
                item.repo,
                item.subject,
                item.source,
            ):
                siblings[old.id] = (old, row)
        seen = set()
        current = item
        while True:
            if current.id in seen or current.id not in siblings:
                raise Refused("invalid dependency release lineage")
            seen.add(current.id)
            if current.replaces is None:
                break
            prior = siblings.get(current.replaces)
            if prior is None or prior[1]["status"] != "BLOCKED":
                raise Refused("replacement predecessor not terminal blocked")
            receipt = parse(prior[1]["receipt"]) if prior[1]["receipt"] else {}
            if not isinstance(receipt, dict) or receipt.get("phase") != "dependency":
                raise Refused("replacement predecessor is not dependency-blocked")
            current = prior[0]
        if seen != set(siblings):
            raise Refused("dependency release is not unique lineage tip")

    def authoritative_outcome(
        self, item: Action, attempt: str, receipt: Json
    ) -> str | None:
        if self.mode != "adopted":
            return None
        registration = self.outcome_authorities.get(item.role)
        if not registration:
            raise Refused("independent outcome authority not registered")
        validate_outcome_authorities(self.outcome_authorities, self.root)
        authority_root = Path(registration["root"])
        result_root = Path(receipt["receipt_root"])
        if paths_overlap(authority_root, result_root) or paths_overlap(
            authority_root, self.anchor
        ):
            raise Refused("outcome authority overlaps receiver or checkpoint custody")
        if not hex_id(attempt, 32) or not hex_id(receipt.get("result_sha256")):
            raise Refused("invalid outcome attestation reference")
        raw = read(
            authority_root
            / (attempt + "." + receipt["result_sha256"] + ".outcome.json")
        )
        record = parse(raw)
        expected = outcome_payload(item, attempt, receipt, registration["identity"])
        if (
            not isinstance(record, dict)
            or set(record) != {"payload", "signature"}
            or canonical(record["payload"]) != canonical(expected)
            or not hex_id(record["signature"], 128)
        ):
            raise Refused("independent outcome attestation subject mismatch")
        # The governed lock already includes cryptography. An adopted runtime
        # without the verifier dependency cannot accept outcome credit.
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                Ed25519PublicKey,
            )
        except ImportError as exc:
            raise Refused("independent signature verifier unavailable") from exc
        try:
            key = Ed25519PublicKey.from_public_bytes(
                bytes.fromhex(registration["public_key"])
            )
            key.verify(bytes.fromhex(record["signature"]), canonical(record["payload"]))
        except (InvalidSignature, ValueError) as exc:
            raise Refused("independent outcome signature invalid") from exc
        return digest(raw)

    def verify_done(
        self, item: Action, attempt: str, receipt: Any, *, reconciled: bool
    ) -> None:
        if not isinstance(receipt, dict):
            raise Refused("credited result missing")
        base = {k: v for k, v in receipt.items() if k != "outcome_attestation_sha256"}
        verify_credited_result(item, attempt, base, reconciled=reconciled)
        actual = self.authoritative_outcome(item, attempt, base)
        if actual is not None and receipt.get("outcome_attestation_sha256") != actual:
            raise Refused("credited outcome attestation changed or missing")
        if actual is None and "outcome_attestation_sha256" in receipt:
            raise Refused("qualification result cannot carry adopted credit")

    def dependency_status(self, db: sqlite3.Connection, item: Action) -> str:
        """No scheduler credit from a bare DONE label or missing edge."""
        waiting = False
        for ident in item.dependencies:
            row = db.execute("SELECT * FROM actions WHERE id=?", (ident,)).fetchone()
            if row is None:
                waiting = True
                continue
            predecessor = self.bound_row(db, row)
            if row["status"] in {"STALE", "BLOCKED"}:
                return "BLOCKED"
            if row["status"] != "DONE":
                waiting = True
                continue
            terminal = db.execute(
                "SELECT * FROM attempts WHERE id=? AND action_id=?",
                (row["attempt"], ident),
            ).fetchone()
            if (
                terminal is None
                or terminal["status"] not in {"DONE", "RECONCILED_DONE"}
                or terminal["finished"] is None
                or not row["receipt"]
                or terminal["receipt"] != row["receipt"]
            ):
                raise Refused("predecessor DONE lacks exact terminal attempt")
            receipt = parse(row["receipt"])
            self.verify_done(
                predecessor,
                row["attempt"],
                receipt,
                reconciled=terminal["status"] == "RECONCILED_DONE",
            )
        return "WAITING" if waiting else "ELIGIBLE"

    def dependency_backlog(self, db: sqlite3.Connection, role: str) -> str:
        for row in db.execute(
            "SELECT * FROM actions WHERE role=? AND status='BLOCKED' AND receipt IS NOT NULL AND NOT EXISTS (SELECT 1 FROM replacements r WHERE r.prior=actions.id)",
            (role,),
        ):
            receipt = parse(row["receipt"])
            if isinstance(receipt, dict) and receipt.get("phase") == "dependency":
                return "DEPENDENCY_BLOCKED"
        for row in db.execute(
            "SELECT * FROM actions WHERE role=? AND status='PENDING'", (role,)
        ):
            item = self.bound_row(db, row)
            if item.kind == "STEWARD_WAKE":
                return "WAITING_ACCEPTED_WAKE"
            if self.dependency_status(db, item) == "WAITING":
                return "WAITING_DEPENDENCY"
        return "IDLE"

    def status_report(self) -> Json:
        with self.db() as db, self.transaction(db):
            counts = {
                row[0]: row[1]
                for row in db.execute(
                    "SELECT status,count(*) FROM actions GROUP BY status"
                )
            }
            waiting = []
            now = time.time()
            for row in db.execute(
                "SELECT * FROM actions WHERE status IN ('PENDING','BLOCKED','UNKNOWN') ORDER BY created,id"
            ):
                item = self.bound_row(db, row)
                dependencies = []
                for ident in item.dependencies:
                    predecessor = db.execute(
                        "SELECT status FROM actions WHERE id=?", (ident,)
                    ).fetchone()
                    dependencies.append(
                        {
                            "id": ident,
                            "status": predecessor[0] if predecessor else "MISSING",
                        }
                    )
                if (
                    any(x["status"] != "DONE" for x in dependencies)
                    or row["status"] != "PENDING"
                    or item.kind == "STEWARD_WAKE"
                ):
                    replaced = db.execute(
                        "SELECT replacement FROM replacements WHERE prior=?", (item.id,)
                    ).fetchone()
                    waiting.append(
                        {
                            "id": item.id,
                            "kind": item.kind,
                            "role": item.role,
                            "status": row["status"],
                            "age_seconds": max(0, int(now - row["created"])),
                            "dependencies": dependencies,
                            "replacement": replaced[0] if replaced else None,
                        }
                    )
            return {"counts": counts, "unresolved": waiting}

    def claim(self, db: sqlite3.Connection, role: str) -> tuple[Action, str] | None:
        with self.transaction(db):
            if db.execute(
                "SELECT 1 FROM actions WHERE role=? AND status='UNKNOWN'", (role,)
            ).fetchone():
                raise Refused("unknown execution blocks overtaking")
            for accepted in db.execute(
                "SELECT * FROM actions WHERE role=? AND status='BLOCKED'", (role,)
            ):
                if self.bound_row(db, accepted).kind == "STEWARD_WAKE":
                    raise Refused("unresolved accepted wake blocks overtaking")
            rows = db.execute(
                "SELECT * FROM actions WHERE role=? AND status='PENDING' ORDER BY created,id",
                (role,),
            ).fetchall()
            # A durably accepted wake is an obligation, not just another
            # best-effort trigger. Deferred wake work must not be overtaken.
            wakes = [
                row for row in rows if self.bound_row(db, row).kind == "STEWARD_WAKE"
            ]
            if wakes:
                rows = wakes[:1]
            for row in rows:
                if row["not_before"] > time.time():
                    continue
                item = self.bound_row(db, row)
                if item.kind == "DEPENDENCY_RELEASE":
                    self.verify_release_tip(db, item)
                state = self.dependency_status(db, item)
                if state == "BLOCKED":
                    db.execute(
                        "UPDATE actions SET status='BLOCKED',receipt=? WHERE id=?",
                        (
                            canonical(
                                {
                                    "phase": "dependency",
                                    "reason": "terminal predecessor unavailable",
                                    "dependencies": sorted(item.dependencies),
                                }
                            ),
                            item.id,
                        ),
                    )
                    continue
                if state == "WAITING":
                    continue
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
            return None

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
        with self.transaction(db):
            if status == "DONE":
                verify_credited_result(item, attempt, receipt, reconciled=False)
            if status in {"DONE", "STALE", "BLOCKED"} and "receipt_root" in receipt:
                if (
                    receiver_result(
                        Path(receipt["receipt_root"]), item, attempt, status
                    )
                    != receipt
                ):
                    raise Refused("terminal differs from receiver evidence")
                attestation = self.authoritative_outcome(item, attempt, receipt)
                if attestation is not None:
                    receipt = {**receipt, "outcome_attestation_sha256": attestation}
            raw = canonical(receipt)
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
        self,
        item_id: str,
        attempt: str,
        outcome: str,
        authorization: Any,
        *,
        executor: Executor | None = None,
    ) -> None:
        """Reconcile only an exact terminal outcome; uncertainty never requeues."""
        if outcome not in {"DONE", "STALE", "BLOCKED"}:
            raise Refused(
                "unknown execution cannot be replayed; terminal reconciliation required"
            )
        if (
            not hex_id(item_id)
            or not hex_id(attempt, 32)
            or not isinstance(authorization, dict)
            or executor is None
        ):
            raise Refused("bound receiver evidence and independent authority required")
        validate_resolution_registration(authorization)
        if any(
            authorization[k] != v
            for k, v in (
                ("action_id", item_id),
                ("attempt", attempt),
                ("outcome", outcome),
            )
        ):
            raise Refused("resolution registration mismatch")
        executor.verify()
        with (
            worker_custody(
                self.root, executor.role, executor.custody, anchor=self.anchor
            ),
            self.db() as db,
            self.transaction(db),
        ):
            row = db.execute(
                "SELECT * FROM actions WHERE id=? AND attempt=? AND status='UNKNOWN'",
                (item_id, attempt),
            ).fetchone()
            if row is None:
                raise Refused("unknown attempt not found")
            item = self.bound_row(db, row)
            if item.role != executor.role or (
                item.kind == "STEWARD_WAKE" and outcome != "DONE"
            ):
                raise Refused("resolution route or accepted wake mismatch")
            recovery_root = Path(authorization["receiver_root"])
            if self.mode == "adopted" and paths_overlap(
                recovery_root, executor.receipt_root
            ):
                raise Refused("reconciliation must retain original receiver evidence")
            receipt = receiver_result(recovery_root, item, attempt, outcome)
            verify_resolution_authority(authorization, item, attempt, receipt)
            receipt = {**receipt, "reconciliation": authorization}
            if self.mode == "adopted":
                attestation = self.authoritative_outcome(item, attempt, receipt)
                if attestation is None:
                    raise Refused("independent reconciliation outcome required")
                receipt["outcome_attestation_sha256"] = attestation
            raw = canonical(receipt)
            if (
                db.execute(
                    "UPDATE attempts SET status=?,receipt=?,finished=? WHERE id=? AND action_id=? AND status='UNKNOWN'",
                    ("RECONCILED_" + outcome, raw, time.time(), attempt, item_id),
                ).rowcount
                != 1
            ):
                raise Refused("unknown attempt history mismatch")
            if (
                db.execute(
                    "UPDATE actions SET status=?,receipt=? WHERE id=? AND attempt=? AND status='UNKNOWN'",
                    (outcome, raw, item_id, attempt),
                ).rowcount
                != 1
            ):
                raise Refused("unknown action changed")

    def wake(
        self,
        req: Any,
        *,
        endpoint: str,
        role: str,
        journal: Path,
        revision: str,
        activation_after: int = 0,
        executor: Executor | None = None,
    ) -> Json:
        if self.mode == "adopted" and executor is None:
            raise Refused("adopted wake requires verified executor custody")
        if executor is not None:
            if executor.role != role:
                raise Refused("wake executor role mismatch")
            executor.verify()
            verify_worker_custody(self.root, role, executor.custody, anchor=self.anchor)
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
        # Pin the journal generation/range across release revisions.
        generation = wake_identity(journal, endpoint, role)
        if not hex_id(revision, 40):
            raise Refused("invalid wake profile revision")
        with steward.source(journal) as src:
            src.execute("BEGIN")
            if not steward.fresh(src, time.time()):
                raise Refused("STEWARD source stale")
            rows = src.execute(
                "SELECT seq,kind,issue,observed,payload FROM events WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?",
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
            range_sha = journal_range_sha(rows)
        if wake_identity(journal, endpoint, role) != generation:
            raise Refused("journal changed during wake admission")
        # Attempt identity excluded from the logical action to deduplicate redelivery.
        body = {k: v for k, v in req.items() if k != "attempt"}
        item = Action(
            "STEWARD_WAKE",
            role,
            REPO,
            f"journal/{req['after']}/{req['through']}",
            generation,
            "steward-dispatch",
            digest(canonical({"request": body, "range_sha256": range_sha})),
            False,
        )
        with self.db() as db, self.transaction(db):
            prior = db.execute(
                "SELECT request_sha,action_id FROM wake_requests WHERE attempt=?",
                (req["attempt"],),
            ).fetchone()
            if prior and (prior[0] != digest(canonical(req)) or prior[1] != item.id):
                raise Refused("wake attempt collision")
            for row in db.execute("SELECT * FROM actions WHERE role=?", (role,)):
                prior_item = self.bound_row(db, row)
                if prior_item.kind != "STEWARD_WAKE" or prior_item.id == item.id:
                    continue
                if prior_item.revision != item.revision and row["status"] != "DONE":
                    raise Refused("prior accepted wake generation unresolved")
                # A changed endpoint or physical journal must not reset the
                # retained role-range ledger. Sequence reuse requires explicit
                # independently authorized migration outside this admission path.
                match = re.fullmatch(r"journal/([0-9]+)/([0-9]+)", prior_item.subject)
                if match is None:
                    raise Refused("invalid persisted wake range")
                first, last = map(int, match.groups())
                if first < req["through"] and req["after"] < last:
                    raise Refused(
                        "accepted journal range has conflicting source evidence or overlap"
                    )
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
        with custody_handle(self.custody):
            pass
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
        # Interpreters may execute an extensionless file, or evaluate a
        # relative operand in cwd="/". Require a pinned absolute program
        # operand; no inline code, module search, or unregistered flags.
        # All registered recipients use one bound program operand. Do not
        # infer execution capabilities from a file name; native executables
        # without this bounded interface require a separate qualified adapter.
        operands = list(self.args)
        while operands and operands[0] in {"-E", "-s", "-B", "-I"}:
            operands.pop(0)
        if not operands or Path(operands[0]) not in paths:
            raise Refused("executor requires a bound absolute program")
        for arg in self.args:
            path = Path(arg)
            if path.is_absolute():
                if path in paths:
                    continue
                if path == self.receipt_root and path.is_dir():
                    continue
                raise Refused("unbound executor path argument")
            if "/" in arg or path.suffix in {
                ".py",
                ".sh",
                ".json",
                ".toml",
                ".yaml",
                ".yml",
            }:
                raise Refused("unbound relative executor path argument")


def receiver_result(root: Path, item: Action, attempt: str, status: str) -> Json:
    """Bind a terminal record to its actual typed evidence and source receipt bytes."""
    private(root, directory=True)
    if not hex_id(attempt, 32) or status not in {"DONE", "STALE", "BLOCKED"}:
        raise Refused("invalid receiver terminal subject")
    raw = read(root / (attempt + ".json"))
    rec = parse(raw)
    identity = {
        "action_id": item.id,
        "attempt": attempt,
        "evidence_sha256": item.evidence_sha256,
        "status": status,
    }
    if (
        not isinstance(rec, dict)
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
        or rec["schema"] != "camp.action.result.v2"
        or any(rec[k] != v for k, v in identity.items())
        or not hex_id(rec["receiver_evidence_sha256"])
        or not token(rec["receipt_ref"])
    ):
        raise Refused("durable receiver result not verified")
    evidence_raw = read(root / (attempt + ".evidence.json"))
    evidence = parse(evidence_raw)
    if (
        digest(evidence_raw) != rec["receiver_evidence_sha256"]
        or not isinstance(evidence, dict)
        or set(evidence)
        != {
            "schema",
            "action_id",
            "attempt",
            "evidence_sha256",
            "status",
            "receipt_ref",
            "source_receipt_sha256",
        }
        or evidence["schema"] != "camp.action.receiver-evidence.v1"
        or any(evidence[k] != v for k, v in identity.items())
        or evidence["receipt_ref"] != rec["receipt_ref"]
        or not hex_id(evidence["source_receipt_sha256"])
    ):
        raise Refused("typed receiver evidence does not bind exact result")
    source = read(root / (attempt + ".source-receipt.bin"))
    if not source or digest(source) != evidence["source_receipt_sha256"]:
        raise Refused("actual receiver source receipt missing or changed")
    # Do not copy the source payload into the queue or public receipt.
    return {
        "protocol": 1,
        **identity,
        "result_sha256": digest(raw),
        "receiver_evidence_sha256": digest(evidence_raw),
        "source_receipt_sha256": digest(source),
        "receipt_ref": rec["receipt_ref"],
        "receipt_root": str(root),
    }


def validate_resolution_registration(reg: Any) -> None:
    if (
        not isinstance(reg, dict)
        or set(reg)
        != {"action_id", "attempt", "outcome", "owner", "assurance", "receiver_root"}
        or not isinstance(reg["receiver_root"], str)
        or not Path(reg["receiver_root"]).is_absolute()
        or not hex_id(reg["action_id"])
        or not hex_id(reg["attempt"], 32)
        or reg["outcome"] not in {"DONE", "STALE", "BLOCKED"}
    ):
        raise Refused("invalid registered resolution authority")
    for role in ("owner", "assurance"):
        entry = reg[role]
        if (
            not isinstance(entry, dict)
            or set(entry) != {"path", "sha256"}
            or not isinstance(entry["path"], str)
            or not hex_id(entry["sha256"])
        ):
            raise Refused("independent resolution pin required")
    if (
        reg["owner"]["path"] == reg["assurance"]["path"]
        or reg["owner"]["sha256"] == reg["assurance"]["sha256"]
    ):
        raise Refused("distinct resolution authorities required")


def verify_resolution_authority(
    reg: Json, item: Action, attempt: str, receipt: Json
) -> None:
    validate_resolution_registration(reg)
    if (
        reg["action_id"] != item.id
        or reg["attempt"] != attempt
        or reg["outcome"] != receipt["status"]
        or reg["receiver_root"] != receipt["receipt_root"]
    ):
        raise Refused("resolution authority subject mismatch")
    bound = {
        k: receipt[k]
        for k in (
            "action_id",
            "attempt",
            "evidence_sha256",
            "status",
            "result_sha256",
            "receiver_evidence_sha256",
            "source_receipt_sha256",
        )
    }
    refs = set()
    for role in ("owner", "assurance"):
        entry = reg[role]
        raw = read(Path(entry["path"]))
        record = parse(raw)
        if (
            digest(raw) != entry["sha256"]
            or not isinstance(record, dict)
            or set(record) != {*bound, "schema", "role", "decision", "authority_ref"}
            or record["schema"] != "camp.action.resolution-authority.v1"
            or record["role"] != role
            or record["decision"] != "AUTHORIZE_TERMINAL_RECONCILIATION"
            or any(record[k] != v for k, v in bound.items())
            or not token(record["authority_ref"])
        ):
            raise Refused("resolution authority bytes or exact outcome mismatch")
        refs.add(record["authority_ref"])
    if len(refs) != 2:
        raise Refused("resolution authorities are not distinct")


def verify_credited_result(
    item: Action, attempt: str, receipt: Any, *, reconciled: bool
) -> None:
    if not isinstance(receipt, dict) or not isinstance(
        receipt.get("receipt_root"), str
    ):
        raise Refused("credited result lacks receiver custody")
    observed = receiver_result(Path(receipt["receipt_root"]), item, attempt, "DONE")
    if reconciled:
        reg = receipt.get("reconciliation")
        if not isinstance(reg, dict):
            raise Refused("credited reconciliation authority missing")
        verify_resolution_authority(reg, item, attempt, observed)
        observed = {**observed, "reconciliation": reg}
    if receipt != observed:
        raise Refused("credited result differs from durable terminal evidence")


def executor_from_entry(e: Json) -> Executor:
    return Executor(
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


def run_executor(executor: Executor, item: Action, attempt: str) -> Json:
    if STOP:
        raise NotStarted("stop before executor validation")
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
    for path in (
        result_path,
        executor.receipt_root / (attempt + ".evidence.json"),
        executor.receipt_root / (attempt + ".source-receipt.bin"),
    ):
        if path.exists() or path.is_symlink():
            raise Refused("attempt result path already exists")
    # Bounded output to a pipe, with the existing reviewed wake transport
    # reserved for short enqueue receipts. A substantive adapter has its own
    # timeout and must not execute arbitrary event text.
    import tempfile

    argv = [str(executor.executable), *executor.args]
    payload = canonical(request)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "en_US.UTF-8"}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        if STOP:
            raise NotStarted("stop before recipient spawn")
        with subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=err,
            start_new_session=True,
            cwd="/",
            env=env,
        ) as child:
            deadline = time.monotonic() + executor.timeout
            pending: bytes | None = payload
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
                        child.communicate(
                            input=pending,
                            timeout=0.25,  # arch01: subprocess pipe poll interval (s)
                        )
                        break
                    except subprocess.TimeoutExpired:
                        pending = None
                if child.returncode != 0 or STOP:
                    raise Refused("executor terminal not established")
                if (
                    os.fstat(out.fileno()).st_size > MAX_INPUT
                    or os.fstat(err.fileno()).st_size > MAX_INPUT
                ):
                    raise Refused("executor output bound exceeded")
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
    observed = receiver_result(executor.receipt_root, item, attempt, result["status"])
    if any(result[k] != observed[k] for k in result):
        raise Refused("executor stdout differs from durable receiver result")
    executor.verify()
    return observed


def work_once(queue: Queue, executor: Executor, current: Any) -> str:
    executor.verify()
    if queue.mode == "adopted":
        registration = queue.outcome_authorities.get(executor.role)
        validate_outcome_authorities(queue.outcome_authorities, queue.root)
        if not registration or any(
            paths_overlap(Path(registration["root"]), p)
            for p in (executor.receipt_root, executor.custody.parent, queue.anchor)
        ):
            raise Refused("independent outcome authority required before dispatch")
    with (
        worker_custody(
            queue.root, executor.role, executor.custody, anchor=queue.anchor
        ),
        queue.db() as db,
    ):
        if STOP:
            raise Refused("stop requested")
        queue.recover(db, executor.role)
        claimed = queue.claim(db, executor.role)
        if claimed is None:
            with queue.transaction(db):
                return queue.dependency_backlog(db, executor.role)
        item, attempt = claimed
        try:
            eligible = current(item)
            if type(eligible) is not bool:
                raise Refused("source revalidation not established")
        except AcceptedWakeUnresolved as exc:
            queue.finish(
                db,
                item,
                attempt,
                "UNKNOWN",
                {
                    "phase": "accepted_wake_reconciliation",
                    "dispatch_started": False,
                    "error_type": type(exc).__name__,
                },
            )
            return "UNKNOWN"
        except Exception as exc:
            queue.defer(db, item, attempt, type(exc).__name__)
            return "DEFERRED"
        if STOP:
            queue.defer(db, item, attempt, "StopBeforeDispatch")
            return "DEFERRED"
        if not eligible:
            status = "UNKNOWN" if item.kind == "STEWARD_WAKE" else "STALE"
            queue.finish(
                db,
                item,
                attempt,
                status,
                {
                    "phase": "revalidate",
                    "current": False,
                    "accepted_wake": item.kind == "STEWARD_WAKE",
                },
            )
            return status
        try:
            result = run_executor(executor, item, attempt)
            queue.authoritative_outcome(item, attempt, result)
        except NotStarted as exc:
            queue.defer(db, item, attempt, type(exc).__name__)
            return "DEFERRED"
        except Exception as exc:
            queue.finish(
                db, item, attempt, "UNKNOWN", {"error_type": type(exc).__name__}
            )
            return "UNKNOWN"
        if item.kind == "STEWARD_WAKE" and result["status"] != "DONE":
            queue.finish(
                db,
                item,
                attempt,
                "UNKNOWN",
                {"phase": "accepted_wake_reconciliation", "recipient_result": result},
            )
            return "UNKNOWN"
        queue.finish(db, item, attempt, result["status"], result)
        return str(result["status"])


def _default_gh_executable() -> str:
    override = os.environ.get("DUTCHBAY_GH_EXECUTABLE", "").strip()
    if override:
        return override
    search_path = os.pathsep.join(
        p
        for p in (
            os.environ.get("PATH", ""),
            os.defpath,
            "/opt/homebrew/bin",
            "/usr/local/bin",
        )
        if p
    )
    return shutil.which("gh", path=search_path) or "gh"


def gh_get(path: str) -> Json:
    # Only fixed validated GitHub endpoints; no shell, writes or ambient host.
    raw = subprocess.check_output(
        [
            _default_gh_executable(),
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
    base = p["base"]["sha"]
    if not hex_id(head, 40) or not hex_id(base, 40):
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
    latest: dict[tuple[int, str], Json] = {}
    for row in rows:
        if row["head_sha"] != head or not all(
            positive(row[k]) for k in ("id", "workflow_id", "run_attempt")
        ):
            raise Refused("invalid run identity")
        event = row.get("event")
        if event not in {"pull_request", "pull_request_target"}:
            continue
        prs = row.get("pull_requests")
        if not isinstance(prs, list) or not prs:
            raise Refused("PR workflow association unavailable")
        matches = [x for x in prs if isinstance(x, dict) and x.get("number") == pr]
        if not matches:
            continue
        if (
            len(matches) != 1
            or matches[0].get("head", {}).get("sha") != head
            or not hex_id(matches[0].get("base", {}).get("sha"), 40)
        ):
            raise Refused("ambiguous PR workflow association")
        # A well-formed historical base is not evidence about the current PR.
        if matches[0]["base"]["sha"] != base:
            continue
        wid = (row["workflow_id"], event)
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
                "event": row["event"],
                "pr": pr,
                "base": base,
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
        or after["base"]["sha"] != base
        or after["state"] != "open"
        or after["merged"] is not False
    ):
        raise Refused("PR changed during CI observation")
    return out


def valid_uuid(value: Any) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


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
        or not valid_uuid(session)
    ):
        raise Refused("invalid registered review subject")
    private(directory, directory=True)
    terminal_bytes = read(directory / "terminal.json", private_parent=True)
    t = parse(terminal_bytes)
    raw = read(directory / "response.json", private_parent=True)
    j = parse(raw)
    event_bytes = read(directory / "events.jsonl", private_parent=True)
    ev = [parse(line) for line in event_bytes.splitlines()]
    if (
        not isinstance(t, dict)
        or not isinstance(j, dict)
        or not {
            "role",
            "session",
            "head",
            "manifest_sha256",
            "exit",
            "turn_completed",
            "response_sha256",
            "events_sha256",
        }
        <= set(t)
        or set(t)
        - {
            "role",
            "session",
            "head",
            "manifest_sha256",
            "exit",
            "turn_completed",
            "response_sha256",
            "events_sha256",
            "started",
            "finished",
        }
        or t.get("exit") != 0
        or type(t["exit"]) is not int
        or t.get("turn_completed") is not True
        or t.get("role") != role
        or t.get("session") != session
        or t.get("head") != head
        or t.get("manifest_sha256") != manifest
        or t.get("response_sha256") != digest(raw)
        or t.get("events_sha256") != digest(event_bytes)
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
        or len(ev) < 3
        or ev[0].get("type") != "thread.started"
        or ev[1].get("type") != "turn.started"
        or sum(e.get("type") == "turn.started" for e in ev) != 1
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
        digest(
            canonical(
                {
                    "response_sha256": digest(raw),
                    "events_sha256": digest(event_bytes),
                    "terminal_sha256": digest(terminal_bytes),
                }
            )
        ),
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
        if rec.get("throughput_profile") == "batch100":
            rows = offer.get("rows")
            if (
                rec.get("transaction_limit") != 100
                or not isinstance(rows, list)
                or not 1 <= len(rows) <= 100
            ):
                raise Refused("invalid batch100 semantic packet")
            if "offered" in rec and rec["offered"] != len(rows):
                raise Refused("supervisor packet count drift")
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


def validate_checkpoint(value: Any) -> None:
    if (
        not isinstance(value, dict)
        or set(value) != {"root", "device", "inode", "epoch", "custody_receipt"}
        or not isinstance(value["root"], str)
        or not positive(value["device"])
        or not positive(value["inode"])
        or not hex_id(value["epoch"], 32)
        or not token(value["custody_receipt"])
    ):
        raise Refused("independent checkpoint registration required")
    p = private(Path(value["root"]), directory=True)
    st = p.stat()
    if (st.st_dev, st.st_ino) != (value["device"], value["inode"]):
        raise Refused("independent checkpoint identity changed")


def paths_overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


@lru_cache(maxsize=128)
def valid_outcome_public_key(encoded: str) -> bool:
    """Check canonical nonidentity prime-subgroup Ed25519 public points.

    Public-data validation only (RFC 8032 point encoding and Edwards group).
    Signature operations remain entirely in the governed crypto backend.
    """
    if not hex_id(encoded):
        return False
    prime = 2**255 - 19
    order = (
        2**252
        + 27742317777372353535851937790883648493  # arch01: Ed25519 group order (RFC 8032)
    )
    d = (
        -121665 * pow(121666, -1, prime)  # arch01: Ed25519 parameter d (RFC 8032)
    ) % prime
    packed = int.from_bytes(bytes.fromhex(encoded), "little")
    sign, y = packed >> 255, packed & (2**255 - 1)
    if y >= prime:
        return False
    denominator = (d * y * y + 1) % prime
    if denominator == 0:
        return False
    x2 = (y * y - 1) * pow(denominator, -1, prime) % prime
    x = pow(x2, (prime + 3) // 8, prime)
    if (x * x - x2) % prime:
        x = x * pow(2, (prime - 1) // 4, prime) % prime
    if (x * x - x2) % prime or (x == 0 and sign):
        return False
    if x % 2 != sign:
        x = (-x) % prime
    if x == 0 and y == 1:
        return False

    def add(
        left: tuple[int, int, int, int], right: tuple[int, int, int, int]
    ) -> tuple[int, int, int, int]:
        x1, y1, z1, t1 = left
        x2_, y2_, z2, t2 = right
        a = (y1 - x1) * (y2_ - x2_) % prime
        b = (y1 + x1) * (y2_ + x2_) % prime
        c = 2 * d * t1 * t2 % prime
        dd = 2 * z1 * z2 % prime
        e, f, g, h = b - a, dd - c, dd + c, b + a
        return (e * f % prime, g * h % prime, f * g % prime, e * h % prime)

    point = (x, y, 1, x * y % prime)
    acc = (0, 1, 1, 0)
    scalar = order
    while scalar:
        if scalar & 1:
            acc = add(acc, point)
        point = add(point, point)
        scalar >>= 1
    return acc[2] != 0 and acc[0] == 0 and (acc[1] - acc[2]) % prime == 0


def validate_outcome_authorities(value: Any, queue_root: Path) -> None:
    if not isinstance(value, dict) or not value or not set(value) <= ROLES:
        raise Refused("adopted outcome authority registrations required")
    roots: list[Path] = []
    keys: set[str] = set()
    for entry in value.values():
        if (
            not isinstance(entry, dict)
            or set(entry) != {"root", "device", "inode", "identity", "public_key"}
            or not isinstance(entry["root"], str)
            or not positive(entry["device"])
            or not positive(entry["inode"])
            or not token(entry["identity"])
            or not isinstance(entry["public_key"], str)
            or not valid_outcome_public_key(entry["public_key"])
            or entry["public_key"] in keys
        ):
            raise Refused("invalid independent outcome authority registration")
        root = private(Path(entry["root"]), directory=True)
        st = root.stat()
        if (st.st_dev, st.st_ino) != (entry["device"], entry["inode"]) or any(
            paths_overlap(root, prior) for prior in [queue_root, *roots]
        ):
            raise Refused("independent outcome authority custody mismatch")
        roots.append(root)
        keys.add(entry["public_key"])


def outcome_payload(item: Action, attempt: str, receipt: Json, identity: str) -> Json:
    return {
        "schema": "camp.action.outcome-attestation.v1",
        "decision": "VERIFIED_AUTHORITATIVE_OUTCOME",
        "authority": identity,
        "action": item.as_dict(),
        "action_id": item.id,
        "attempt": attempt,
        **{
            k: receipt[k]
            for k in (
                "status",
                "result_sha256",
                "receiver_evidence_sha256",
                "source_receipt_sha256",
                "receipt_ref",
            )
        },
    }


def validate_profile(value: Json) -> None:
    repo = PRIVATE_REPO if value["restricted"] else REPO
    if value["mode"] == "adopted":
        queue_root = private(Path(value["root"]), directory=True)
        validate_checkpoint(value["checkpoint"])
        checkpoint_root = Path(value["checkpoint"]["root"])
        if paths_overlap(queue_root, checkpoint_root):
            raise Refused("checkpoint must be outside queue backup boundary")
        validate_outcome_authorities(value["outcome_authorities"], queue_root)
    elif value["checkpoint"] is not None or value["outcome_authorities"]:
        raise Refused("qualification cannot use adopted custody or outcome authority")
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
    resolutions = value["resolutions"]
    if not isinstance(resolutions, list) or len(resolutions) > 100:
        raise Refused("invalid resolution registrations")
    resolution_keys: set[tuple[str, str]] = set()
    for registration in resolutions:
        validate_resolution_registration(registration)
        key = (registration["action_id"], registration["attempt"])
        if key in resolution_keys:
            raise Refused("duplicate resolution registration")
        resolution_keys.add(key)
    if value["mode"] == "qualification" and resolutions:
        raise Refused("qualification cannot register real resolution authority")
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
    if value["mode"] == "adopted":
        authorities = value["outcome_authorities"]
        if set(authorities) != set(roles):
            raise Refused("each adopted executor requires separate outcome authority")
        for entry in value["executors"]:
            executor = executor_from_entry(entry)
            executor.verify()
            verify_worker_custody(
                Path(value["root"]),
                executor.role,
                executor.custody,
                anchor=Path(value["checkpoint"]["root"]),
            )
            root = Path(authorities[entry["role"]]["root"])
            if any(
                paths_overlap(root, other)
                for other in (
                    Path(entry["receipt_root"]),
                    Path(entry["custody"]).parent,
                    Path(value["checkpoint"]["root"]),
                )
            ):
                raise Refused(
                    "outcome authority overlaps executor or checkpoint custody"
                )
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
            if value["mode"] == "adopted" and w["role"] not in roles:
                raise Refused("adopted wake route has no qualified executor")
            roles_seen.add(w["role"])


class AcceptedWakeUnresolved(Refused):
    """A durable accepted obligation cannot be silently retired."""


def journal_range_sha(rows: Sequence[sqlite3.Row]) -> str:
    # Local digest only: neither content nor content-derived instructions leave
    # the collector boundary. The full range is bound, including lifecycle rows.
    h = hashlib.sha256()
    for row in rows:
        payload = row["payload"]
        raw = payload.encode() if isinstance(payload, str) else payload
        if not isinstance(raw, bytes):
            raise Refused("unsupported journal payload representation")
        h.update(
            canonical(
                {
                    "seq": row["seq"],
                    "kind": row["kind"],
                    "issue": row["issue"],
                    "observed": row["observed"],
                    "payload_sha256": digest(raw),
                }
            )
            + b"\n"
        )
    return h.hexdigest()


def wake_identity(journal: Path, endpoint: str, role: str) -> str:
    p = private(journal / "events.sqlite3")
    st = p.stat()
    return digest(
        canonical(
            {
                "device": st.st_dev,
                "inode": st.st_ino,
                "endpoint": endpoint,
                "role": role,
            }
        )
    )[:40]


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
            "checkpoint",
            "outcome_authorities",
            "revision",
            "owner_receipt",
            "qualification_receipts",
            "ci",
            "reviewers",
            "review_scans",
            "receipts",
            "feeds",
            "executors",
            "resolutions",
            "wake",
            "supervisor",
        }
        or value["schema"] != "camp.action.v2"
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


def adoption_authority_body(cfg: Json, profile_sha: str, rec: Json) -> str:
    return canonical(
        {
            "schema": "camp.action.owner-adoption.v1",
            "decision": "AUTHORIZE_ADOPTED_ACTION_RUNTIME",
            "profile_sha256": profile_sha,
            "release": cfg["revision"],
            "subjects": rec["subjects"],
            "owner_receipt": cfg["owner_receipt"],
            "review_receipts": cfg["qualification_receipts"],
            "endpoint_qualifications": rec["endpoint_qualifications"],
            "exclusive_handover_receipt": rec["exclusive_handover_receipt"],
            "checkpoint_epoch": cfg["checkpoint"]["epoch"],
        }
    ).decode()


def verify_owner_adoption(cfg: Json, profile_sha: str, rec: Json) -> None:
    authority = rec["owner_authorization"]
    if (
        not isinstance(authority, dict)
        or set(authority) != {"comment_id", "body_sha256"}
        or not positive(authority["comment_id"])
        or not hex_id(authority["body_sha256"])
    ):
        raise Refused("exact external owner adoption receipt required")
    body = adoption_authority_body(cfg, profile_sha, rec)
    comment = gh_get(f"repos/{REPO}/issues/comments/{authority['comment_id']}")
    if (
        comment.get("id") != authority["comment_id"]
        or comment.get("author_association") != "OWNER"
        or comment.get("user", {}).get("id") != 160489
        or comment.get("issue_url")
        != f"https://api.github.com/repos/{REPO}/issues/2343"
        or comment.get("body") != body
        or digest(body.encode()) != authority["body_sha256"]
    ):
        raise Refused("actual owner adoption authority absent or changed")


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
            "owner_authorization",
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
    verify_owner_adoption(cfg, profile_sha, rec)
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


def poll(queue: Queue | None, cfg: Json) -> Json:
    count = 0
    errors = []
    for name, source in source_batches(cfg):
        try:
            # Complete one source observation before writing its actions.
            items = list(source())
            for item in items:
                if queue is not None:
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
        if w is None:
            raise AcceptedWakeUnresolved("accepted wake route removed")
        try:
            verify_journal(w)
            generation = wake_identity(Path(w["journal"]), w["endpoint"], item.role)
        except (OSError, Refused) as exc:
            raise AcceptedWakeUnresolved(
                "accepted wake journal identity changed"
            ) from exc
        if generation != item.revision:
            raise AcceptedWakeUnresolved("accepted wake journal/endpoint changed")
        match = re.fullmatch(r"journal/([0-9]+)/([0-9]+)", item.subject)
        if not match:
            raise AcceptedWakeUnresolved("invalid accepted range")
        after, through = map(int, match.groups())
        if (
            after < w["activation_after"]
            or not after < through
            or through - after > steward.BATCH_SIZE
        ):
            raise AcceptedWakeUnresolved("accepted wake activation watermark changed")
        with steward.source(Path(w["journal"])) as src:
            src.execute("BEGIN")
            if not steward.fresh(src, time.time()):
                raise Refused("STEWARD source stale")
            rows = src.execute(
                "SELECT seq,kind,issue,observed,payload FROM events WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?",
                (after, through, steward.BATCH_SIZE + 1),
            ).fetchall()
            if [x["seq"] for x in rows] != list(range(after + 1, through + 1)):
                raise AcceptedWakeUnresolved("accepted wake range absent")
            if any(
                x["kind"] not in steward.KINDS | {"STARTED", "STOPPED"} for x in rows
            ):
                raise AcceptedWakeUnresolved("accepted wake event changed")
            events = [steward.metadata(x) for x in rows if x["kind"] in steward.KINDS]
            body = {
                "protocol": 1,
                "role": item.role,
                "endpoint": w["endpoint"],
                "after": after,
                "through": through,
                "events": events,
                "action": "reconcile_read_only",
            }
            bound = digest(
                canonical({"request": body, "range_sha256": journal_range_sha(rows)})
            )
        if (
            wake_identity(Path(w["journal"]), w["endpoint"], item.role) != generation
            or bound != item.evidence_sha256
        ):
            raise AcceptedWakeUnresolved("accepted wake exact source changed")
        return True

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
            "provision",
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
        if cfg["mode"] == "qualification":
            # Observe registered sources without constructing a writable Queue,
            # checkpoint, lock or SQLite database. Status needs a separately
            # qualified read-only snapshot interface; do not provision it here.
            if args.command != "poll":
                raise Refused("qualification profiles permit source observation only")
            result = poll(None, cfg)
            print(canonical(result).decode(), flush=True)
            return 0 if not result["errors"] else 75
        queue = Queue(
            Path(cfg["root"]),
            cfg["restricted"],
            mode=cfg["mode"],
            checkpoint=cfg["checkpoint"],
            outcome_authorities=cfg["outcome_authorities"],
        )
        if args.command == "provision":
            with queue.db(provision=True):
                pass
            print(canonical({"status": "PROVISIONED_OR_VERIFIED"}).decode())
            return 0
        if args.command == "wake":
            req = parse(sys.stdin.buffer.read(MAX_INPUT + 1))
            w = route_for(cfg, req.get("role", "")) if isinstance(req, dict) else None
            if w is None:
                raise Refused("wake route not registered")
            matching = [e for e in cfg["executors"] if e["role"] == w["role"]]
            if len(matching) != 1:
                raise Refused("wake requires one verified executor")
            executor = executor_from_entry(matching[0])
            executor.verify()
            verify_journal(w)
            if STOP:
                raise Refused("stop before wake admission")
            result = queue.wake(
                req,
                endpoint=w["endpoint"],
                role=w["role"],
                journal=Path(w["journal"]),
                revision=cfg["revision"],
                activation_after=w["activation_after"],
                executor=executor,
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
            if (
                args.resolution is None
                or not hex_id(args.resolution_sha256)
                or args.evidence is not None
            ):
                raise Refused("registered terminal resolution request required")
            raw = read(args.resolution)
            rec = parse(raw)
            if (
                digest(raw) != args.resolution_sha256
                or not isinstance(rec, dict)
                or set(rec) != {"schema", "action_id", "attempt", "outcome"}
                or rec["schema"] != "camp.action.resolution.v2"
                or rec["outcome"] not in {"DONE", "STALE", "BLOCKED"}
            ):
                raise Refused("invalid terminal resolution request")
            registrations = [
                x
                for x in cfg["resolutions"]
                if all(x[k] == rec[k] for k in ("action_id", "attempt", "outcome"))
            ]
            if len(registrations) != 1:
                raise Refused("independently pinned resolution registration absent")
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
            executor = executor_from_entry(matches[0])
            queue.resolve_unknown(
                rec["action_id"],
                rec["attempt"],
                rec["outcome"],
                registrations[0],
                executor=executor,
            )
            print(canonical({"status": "RECONCILED"}).decode())
            return 0
        if args.command == "status":
            print(canonical(queue.status_report()).decode())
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
                    executor = executor_from_entry(e)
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
