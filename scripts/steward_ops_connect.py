"""Build and exchange local STEWARD pilot observations under explicit evidence pins."""

from __future__ import annotations

import fcntl
import hashlib
import importlib
import json
import math
import multiprocessing
import os
import re
import resource
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import hydra
from hydra.core.config_store import ConfigStore
from omegaconf import DictConfig

# The hosted mypy gate also checks these siblings as top-level scripts.
registry = importlib.import_module("scripts.steward_registry")
persist = importlib.import_module("scripts.steward_persist")
delivery = importlib.import_module("scripts.steward_delivery")

AUTHORITY = "PILOT_NOT_ASSIGNMENT_OR_ACCEPTANCE"
MAX_SOURCE_BYTES = 8 << 20
MAX_FILE_BYTES = 64 << 20
MAX_DOCUMENT_BYTES = 2 << 20
MAX_SQLITE_HEAP = 128 << 20
MAX_INPUT_ROWS = 50_000
MIN_FREE_BYTES = 6 * MAX_FILE_BYTES
REFRESH_SECONDS = 60
HISTORY_COLUMNS = {
    "sources": "tracker id sha created updated body candidates flags origin current_version",
    "dispositions": "tracker id sha state scopes reason",
    "obligations": "id programme wave restricted name registered_status refreshed",
}
SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA user_version=1;
CREATE TABLE IF NOT EXISTS inbox_meta(lane TEXT PRIMARY KEY CHECK(lane IN ('general','restricted')));
CREATE TABLE IF NOT EXISTS inbox(
 id TEXT PRIMARY KEY, recipient TEXT NOT NULL, subject TEXT NOT NULL,
 payload TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS inbox_recipient ON inbox(recipient,created,id);
CREATE TABLE IF NOT EXISTS receipts(
 message_id TEXT NOT NULL REFERENCES inbox(id), recipient TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('ACK')),
 at TEXT NOT NULL, PRIMARY KEY(message_id,recipient,kind));
"""


def canonical(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def utc() -> str:
    return datetime.now(UTC).isoformat()


def private_root(root: Path) -> None:
    """Require a pre-existing owner-only directory outside Git."""
    registry.private_parent(root / "unused")
    # Also reject a dangling .git marker and paths within a bare Git directory.
    for ancestor in (root.resolve(), *root.resolve().parents):
        if os.path.lexists(ancestor / ".git") or (
            (ancestor / "HEAD").is_file()
            and (ancestor / "objects").is_dir()
            and (ancestor / "refs").is_dir()
        ):
            raise ValueError("private destination must be outside Git")


def timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp required")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timezone required")
    return t


def regular_size(path: Path, limit: int) -> int:
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
        raise ValueError("nonregular or oversized pilot input")
    return st.st_size


def file_digest(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    regular_size(path, limit)
    with path.open("rb") as f:
        h = hashlib.sha256()
        left = limit
        while chunk := f.read(min(left + 1, 1 << 20)):
            left -= len(chunk)
            if left < 0:
                raise ValueError("pilot file grew past its limit")
            h.update(chunk)
        return h.hexdigest()


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def schema_rows(c: sqlite3.Connection) -> list[list[Any]]:
    return [
        list(row)
        for row in c.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name,tbl_name"
        )
    ]


def exact_schema(c: sqlite3.Connection, ddl: str) -> bool:
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(ddl)
        return schema_rows(c) == schema_rows(expected)


def validate_history(c: sqlite3.Connection, schema_sha256: str) -> None:
    rows = schema_rows(c)
    if (
        c.execute("PRAGMA user_version").fetchone()[0] != 1
        or any(r[0] not in ("table", "index") for r in rows)
        or any(
            r[0] == "table"
            and (r[3] is None or not re.match(r"CREATE TABLE\s", r[3], re.I))
            for r in rows
        )
        or digest(rows) != schema_sha256
    ):
        raise ValueError("history schema mismatch")
    for row in rows:
        if row[0] == "table":
            for fk in c.execute("SELECT * FROM pragma_foreign_key_list(?)", (row[1],)):
                if fk[5] not in ("NO ACTION", "RESTRICT") or fk[6] not in (
                    "NO ACTION",
                    "RESTRICT",
                ):
                    raise ValueError("history schema permits implicit writes")
    for table, expected in HISTORY_COLUMNS.items():
        columns = c.execute(f"PRAGMA table_xinfo({table})").fetchall()
        if any(r[6] for r in columns) or [r[1] for r in columns] != expected.split():
            raise ValueError("history schema columns mismatch")
        if c.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > MAX_INPUT_ROWS:
            raise ValueError("history row limit exceeded")
    for table, key in (
        ("sources", "tracker,id,sha"),
        ("dispositions", "tracker,id,sha"),
        ("obligations", "id"),
    ):
        if c.execute(
            f"SELECT 1 FROM {table} GROUP BY {key} HAVING count(*) > 1 LIMIT 1"
        ).fetchone():
            raise ValueError("nonunique history key")


def snapshot(source: Path, target: Path) -> None:
    """Back up a bounded, detached SQLite export without opening a live WAL."""
    before = detached_source(source)
    deadline = time.monotonic() + REFRESH_SECONDS

    def progress(status: int, remaining: int, total: int) -> None:
        if total * page_size > MAX_SOURCE_BYTES or time.monotonic() > deadline:
            raise ValueError("snapshot exceeded pilot resource limit")

    uri = source.resolve().as_uri() + "?mode=ro&immutable=1"
    with (
        closing(sqlite3.connect(uri, uri=True)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.execute("PRAGMA trusted_schema=OFF")
        page_size = src.execute("PRAGMA page_size").fetchone()[0]
        pages = src.execute("PRAGMA page_count").fetchone()[0]
        progress(0, pages, pages)
        src.backup(dst, pages=128, sleep=0.02, progress=progress)
        if detached_source(source) != before:
            raise ValueError("detached source changed during backup")
    target.chmod(0o600)
    regular_size(target, MAX_SOURCE_BYTES)


def detached_source(path: Path) -> tuple[int, int, int, int, int]:
    regular_size(path, MAX_SOURCE_BYTES)
    immutable_db(path)
    st = path.lstat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def validate_source_evidence(e: dict[str, Any]) -> None:
    if (
        set(e)
        != {
            "format",
            "journal_repository",
            "journal_epoch",
            "journal_tip",
            "journal_snapshot_sha256",
            "history_snapshot_sha256",
            "history_schema_sha256",
            "history_repositories",
            "source_mode",
        }
        or e["format"] != "steward-pilot-source-v1"
        or e["source_mode"] != "DETACHED_EXPORTS"
        or e["journal_repository"] != persist.REPO
        or type(e["journal_tip"]) is not int
        or not 0 <= e["journal_tip"] <= MAX_INPUT_ROWS
        or e["history_repositories"]
        != {
            tracker: registry.repository(tracker)
            for trackers in registry.LANES.values()
            for tracker in trackers
        }
    ):
        raise ValueError("explicit source repository and epoch evidence required")
    token(e["journal_epoch"])
    for key in (
        "journal_snapshot_sha256",
        "history_snapshot_sha256",
        "history_schema_sha256",
    ):
        hexsha(e[key], 64)


def journal_comment(issue: int, raw: str) -> dict[str, Any]:
    x = json.loads(raw)
    if (
        not isinstance(x, dict)
        or set(x) != {"issue", "id", "created", "updated", "url", "body", "author"}
        or type(x["issue"]) is not int
        or issue not in persist.TRACKERS
        or x["issue"] != issue
    ):
        raise ValueError("journal comment identity mismatch")
    prnum(x["id"])
    # Use the producer's own repository, URL, type and timestamp validation.
    validated = persist.decode_comment(
        issue,
        {
            "id": x["id"],
            "html_url": x["url"],
            "body": x["body"],
            "issue_url": f"https://api.github.com/repos/{persist.REPO}/issues/{issue}",
            "created_at": x["created"],
            "updated_at": x["updated"],
            "user": None if x["author"] is None else {"login": x["author"]},
        },
    )
    if json.loads(validated.payload) != x:
        raise ValueError("noncanonical journal comment")
    return x


def replay_journal(
    j: sqlite3.Connection, expected_tip: int
) -> tuple[dict[tuple[int, int], dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    j.row_factory = sqlite3.Row
    if j.execute("PRAGMA user_version").fetchone()[0] != 1 or not exact_schema(
        j, persist.SCHEMA
    ):
        raise ValueError("journal schema mismatch")
    (health,) = j.execute("SELECT * FROM health WHERE singleton=1").fetchall()
    success = health["last_success"]
    cursor = health["cursor_started"]
    if (
        health["gap"] is not None
        or health["stopped"] != 0
        or isinstance(success, bool)
        or not isinstance(success, (int, float))
        or not 0 <= time.time() - success <= persist.STALE_SECONDS
        or not isinstance(cursor, (int, float))
        or not 0 < cursor <= success
        or not isinstance(health["last_audit"], (int, float))
        or not 0 < health["last_audit"] <= success
    ):
        raise ValueError("journal not fresh")
    observed: dict[tuple[int, int], dict[str, Any]] = {}
    latest: dict[tuple[int, int], dict[str, Any]] = {}
    history = []
    gaps = deletions = tip = 0
    gap_open = stopped = False
    for seq, kind, issue, at, raw in j.execute("SELECT * FROM events ORDER BY seq"):
        if seq != tip + 1 or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise ValueError("journal epoch has an event sequence gap")
        tip = seq
        if kind in ("CREATED", "EDITED", "DELETED_OR_HIDDEN"):
            x = journal_comment(issue, raw)
            key = (issue, x["id"])
            prior = observed.get(key)
            previous = latest.get(key)
            if at > cursor or (
                kind == "CREATED"
                and prior is not None
                or kind == "EDITED"
                and (prior is None or prior == x)
                or kind == "DELETED_OR_HIDDEN"
                and prior != x
            ):
                raise ValueError("journal event conflicts with replay chronology")
            if previous and (
                x["created"] != previous["created"]
                or x["updated"] < previous["updated"]
                or (x["updated"] == previous["updated"] and x != previous)
            ):
                raise ValueError(
                    "journal event regresses or ambiguously changes its version"
                )
            if kind == "DELETED_OR_HIDDEN":
                del observed[key]
                deletions += 1
            else:
                latest[key] = observed[key] = x
                history.append(x)
            continue
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("invalid journal event payload")
        if kind == "ANCHOR_MISSING":
            if (
                issue not in persist.TRACKERS
                or (issue, prnum(data.get("id"))) not in observed
                or at > cursor
            ):
                raise ValueError("invalid missing-anchor event")
        elif issue is not None:
            raise ValueError("invalid journal event scope")
        elif kind == "MONITORING_GAP":
            gaps += 1
            gap_open = True
        elif kind == "RECOVERED":
            if not gap_open or at > success:
                raise ValueError("unmatched journal recovery")
            gap_open = False
        elif kind in ("STARTED", "STOPPED"):
            stopped = kind == "STOPPED"
        else:
            raise ValueError("unknown journal event")
    seq_rows = [tuple(row) for row in j.execute("SELECT name,seq FROM sqlite_sequence")]
    if (
        tip != expected_tip
        or seq_rows != ([("events", tip)] if tip else [])
        or gap_open
        or stopped
    ):
        raise ValueError("journal epoch tip or lifecycle mismatch")
    current = {}
    for issue, ident, raw in j.execute("SELECT issue,id,payload FROM comments"):
        x = journal_comment(issue, raw)
        if x["id"] != ident or (issue, ident) in current:
            raise ValueError("journal current comment key mismatch")
        current[issue, ident] = x
    if current != observed:
        raise ValueError("journal current census disagrees with event replay")
    anchors = {}
    for issue, count, ident, updated in j.execute("SELECT * FROM anchors"):
        rows = [x for (tracker, _), x in current.items() if tracker == issue]
        last = max(rows, key=lambda x: (x["created"], x["id"]), default=None)
        expected = (len(rows), last["id"], last["updated"]) if last else (0, None, None)
        if issue in anchors or (count, ident, updated) != expected:
            raise ValueError("journal anchor coverage mismatch")
        anchors[issue] = count
    if set(anchors) != set(persist.TRACKERS):
        raise ValueError("journal anchor coverage mismatch")
    return (
        current,
        history,
        {
            "journal_first_seq": 1 if tip else None,
            "journal_tip": tip,
            "journal_anchor_counts": {str(k): v for k, v in anchors.items()},
            "journal_gap_event_count": gaps,
            "journal_deleted_or_hidden_events": deletions,
            "journal_comments": len(current),
            "journal_last_success": success,
            "historical_gap_not_repaired": True,
        },
    )


def census_digest(rows: list[tuple[str, str, str]]) -> str:
    return digest(sorted(rows))


def ingest(
    history: sqlite3.Connection, journal: sqlite3.Connection, evidence: dict[str, Any]
) -> dict[str, Any]:
    """Reconcile a verified disposable snapshot; retain exact body versions."""
    validate_source_evidence(evidence)
    validate_history(history, evidence["history_schema_sha256"])
    current, versions, result = replay_journal(journal, evidence["journal_tip"])
    keys = {(str(issue), str(ident)) for issue, ident in current}
    old = history.execute("SELECT count(*) FROM sources").fetchone()[0]
    absent = 0
    with history:
        history.execute("BEGIN IMMEDIATE")
        for tr, ident in history.execute(
            "SELECT DISTINCT tracker,id FROM sources WHERE current_version=1 AND tracker IN ('1353','1713','1714')"
        ).fetchall():
            if (tr, ident) not in keys:
                history.execute(
                    "UPDATE sources SET current_version=0 WHERE tracker=? AND id=?",
                    (tr, ident),
                )
                absent += 1
        for x in versions:
            history.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,0) ON CONFLICT(tracker,id,sha) DO NOTHING",
                (
                    str(x["issue"]),
                    str(x["id"]),
                    registry.sha(x["body"]),
                    x["created"],
                    x["updated"],
                    x["body"],
                    "[]",
                    "[]",
                    "STEWARD_SNAPSHOT_UNREVIEWED",
                ),
            )
        rows = []
        for (issue, ident), x in current.items():
            tr, key = str(issue), str(ident)
            sha = registry.sha(x["body"])
            updated = timestamp(x["updated"])
            for previous_sha, previous_updated in history.execute(
                "SELECT sha,updated FROM sources WHERE tracker=? AND id=?", (tr, key)
            ):
                prior = timestamp(previous_updated)
                if prior > updated or (prior == updated and previous_sha != sha):
                    raise ValueError("ambiguous history chronology")
            history.execute(
                "UPDATE sources SET current_version=(sha=?) WHERE tracker=? AND id=?",
                (sha, tr, key),
            )
            rows.append((tr, key, sha))
        if history.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("history relationship corrupt")
    result.update(
        absent_current_demoted_not_deletion_claim=absent,
        new_versions=history.execute("SELECT count(*) FROM sources").fetchone()[0]
        - old,
        public_census_sha256=census_digest(rows),
    )
    return result


def json_document(path: Path) -> dict[str, Any]:
    regular_size(path, MAX_DOCUMENT_BYTES)
    with path.open("rb") as f:
        raw = f.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("oversized pilot document")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate document field")
        return obj

    value = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("pilot object required")
    return value


def immutable_db(path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(path.with_name(path.name + suffix)):
            raise ValueError("unexpected generation SQLite sidecar")


def registry_census(c: sqlite3.Connection) -> str:
    return census_digest(
        [
            tuple(row)
            for row in c.execute(
                "SELECT tracker,comment_id,sha256 FROM evidence WHERE current_version=1"
            )
        ]
    )


def sync_file(path: Path) -> None:
    with path.open("rb") as f:
        os.fsync(f.fileno())


def build_generation(
    history: Path, journal: Path, staging: Path, name: str, evidence: dict[str, Any]
) -> None:
    """Worker entrypoint with resource limits and no access to the publication name."""
    os.umask(0o077)
    _, hard_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    limit = (
        MAX_FILE_BYTES
        if hard_limit == resource.RLIM_INFINITY
        else min(MAX_FILE_BYTES, hard_limit)
    )
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard_limit))
    generation = staging / "generation"
    generation.mkdir(mode=0o700)
    hs = staging / "history.sqlite3"
    js = staging / "journal.sqlite3"
    with closing(sqlite3.connect(":memory:")) as c:
        cap = c.execute(f"PRAGMA hard_heap_limit={MAX_SQLITE_HEAP}").fetchone()
        if cap is None or not 0 < cap[0] <= MAX_SQLITE_HEAP:
            raise ValueError("SQLite resource limit unavailable")
    for key, source, copy in (("history", history, hs), ("journal", journal, js)):
        snapshot(source, copy)
        if file_digest(copy, MAX_SOURCE_BYTES) != evidence[f"{key}_snapshot_sha256"]:
            raise ValueError("source snapshot differs from its evidence pin")
    with closing(sqlite3.connect(hs)) as h, closing(registry.ro(js)) as j:
        for c in (h, j):
            c.execute("PRAGMA trusted_schema=OFF")
        # Compare schemas before integrity checks and before enabling history writes.
        validate_history(h, evidence["history_schema_sha256"])
        if not exact_schema(j, persist.SCHEMA):
            raise ValueError("journal schema mismatch")
        for c in (h, j):
            if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)] and [
                tuple(row) for row in c.execute("PRAGMA integrity_check")
            ] != [("ok",)]:
                raise ValueError("source integrity failure")
        h.execute("PRAGMA foreign_keys=ON")
        result = ingest(h, j, evidence)
    lanes = {}
    for lane in registry.LANES:
        d = generation / lane
        d.mkdir(mode=0o700)
        db = d / "registry.sqlite3"
        m = registry.build(hs, db, lane)
        # The landed builder already verifies FTS on its private writable copy.
        # Use the bounded read-only scan to tie the published general rows to replay.
        with closing(registry.ro(db)) as c:
            if registry.meta(c) != m:
                raise ValueError("registry metadata mismatch")
            if (
                lane == "general"
                and registry_census(c) != result["public_census_sha256"]
            ):
                raise ValueError("registry differs from replayed public census")
        immutable_db(db)
        lanes[lane] = {
            "versions": m["source_count"],
            "logical_sha256": m["logical_sha256"],
            "built_utc": m["built_utc"],
            "file_sha256": file_digest(db),
        }
        sync_file(db)
        sync_dir(d)
    result.update(
        authority=AUTHORITY,
        observed_utc=utc(),
        generation=name,
        source_evidence_sha256=digest(evidence),
        input_snapshot_sha256={
            key: evidence[f"{key}_snapshot_sha256"] for key in ("history", "journal")
        },
        journal_epoch=evidence["journal_epoch"],
        code_sha256=file_digest(Path(__file__)),
        registry_code_sha256=file_digest(Path(str(registry.__file__))),
        lanes=lanes,
    )
    receipt = generation / "receipt.json"
    receipt.write_text(canonical(result), encoding="utf-8")
    sync_file(receipt)
    sync_dir(generation)


def generation_receipt(path: Path, expected: str | None = None) -> dict[str, Any]:
    private_root(path)
    if not re.fullmatch(r"generation-[0-9a-f]{64}", path.name):
        raise ValueError("published generation required")
    receipt = json_document(path / "receipt.json")
    if (
        receipt["authority"] != AUTHORITY
        or receipt["generation"] != path.name
        or path.name != "generation-" + receipt["source_evidence_sha256"]
        or set(receipt["lanes"]) != set(registry.LANES)
        or (expected is not None and digest(receipt) != hexsha(expected, 64))
    ):
        raise ValueError("generation receipt mismatch")
    for lane, item in receipt["lanes"].items():
        db = path / lane / "registry.sqlite3"
        private_root(db.parent)
        immutable_db(db)
        if file_digest(db) != hexsha(item["file_sha256"], 64):
            raise ValueError("generation artifact differs from receipt")
    return receipt


def publication_result(path: Path, receipt: dict[str, Any]) -> dict[str, Any]:
    status = "PUBLISHED"
    try:
        sync_dir(path.parent)
    except OSError:
        status = "VISIBLE_DURABILITY_UNCONFIRMED"
    return {**receipt, "status": status, "receipt_sha256": digest(receipt)}


def refresh(
    history: Path,
    journal: Path,
    root: Path,
    evidence: dict[str, Any],
    evidence_sha256: str,
) -> dict[str, Any]:
    """Build both lanes in a bounded worker and publish one recoverable generation."""
    private_root(root)
    validate_source_evidence(evidence)
    if digest(evidence) != hexsha(evidence_sha256, 64):
        raise ValueError("source evidence pin mismatch")
    published = root / ("generation-" + evidence_sha256)
    # Lock the directory itself. The scope is one private pilot root.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(published):
            receipt = generation_receipt(published)
            if (
                receipt["journal_epoch"] != evidence["journal_epoch"]
                or receipt["journal_tip"] != evidence["journal_tip"]
                or receipt["input_snapshot_sha256"]
                != {
                    key: evidence[f"{key}_snapshot_sha256"]
                    for key in ("history", "journal")
                }
            ):
                raise ValueError("existing generation source evidence mismatch")
            return publication_result(published, receipt)
        for source in (history, journal):
            regular_size(source, MAX_SOURCE_BYTES)
        if registry.identity(history) == registry.identity(journal):
            raise ValueError("source databases alias")
        if shutil.disk_usage(root).free < MIN_FREE_BYTES:
            raise ValueError("insufficient private staging space")
        with tempfile.TemporaryDirectory(dir=root, prefix=".source-") as t:
            staging = Path(t)
            worker = multiprocessing.get_context("spawn").Process(
                target=run_worker,
                args=(history, journal, staging, published.name, evidence),
            )
            worker.start()
            try:
                worker.join(REFRESH_SECONDS)
                if worker.is_alive():
                    raise TimeoutError("pilot refresh deadline exceeded")
                if worker.exitcode != 0:
                    raise ValueError("pilot source or registry validation failed")
            finally:
                if worker.is_alive():
                    worker.kill()
                    worker.join()
                worker.close()
            generation = staging / "generation"
            receipt = json_document(generation / "receipt.json")
            generation.rename(published)
        return publication_result(published, receipt)
    finally:
        os.close(fd)


def run_worker(
    history: Path, journal: Path, stage: Path, name: str, evidence: dict[str, Any]
) -> None:
    try:
        build_generation(history, journal, stage, name, evidence)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        OverflowError,
        IndexError,
        AttributeError,
        sqlite3.Error,
        persist.PollError,
        RecursionError,
    ):
        raise SystemExit(1) from None


def token(value: Any, limit: int = 100) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", value)
        or len(value) > limit
    ):
        raise ValueError("invalid routing token")
    return value


def hexsha(value: Any, length: int = 40) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        "[0-9a-f]{" + str(length) + "}", value
    ):
        raise ValueError("invalid subject hash")
    return value


def prnum(value: Any) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("invalid positive identifier")
    return value


def pinned_mapping(value: dict[str, Any], expected: str) -> dict[str, Any]:
    # Round-trip to keep the exact evidence stable through the synchronous route.
    raw = canonical(value).encode()
    if len(raw) > MAX_DOCUMENT_BYTES or hashlib.sha256(raw).hexdigest() != hexsha(
        expected, 64
    ):
        raise ValueError("routing input differs from its evidence pin")
    return dict(json.loads(raw))


def verified_queue(
    lane: str,
    generation: Path,
    receipt_sha256: str,
    register: dict[str, Any],
    register_sha256: str,
    observation: dict[str, Any] | None = None,
    observation_sha256: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Replay landed routing against independent pins and its exact lane inputs."""
    receipt = generation_receipt(generation, hexsha(receipt_sha256, 64))
    register = pinned_mapping(register, register_sha256)
    entries = delivery.scope(register, lane)
    context = {
        "generation_receipt_sha256": receipt_sha256,
        "register_sha256": register_sha256,
    }
    if lane == "restricted":
        if observation is not None or observation_sha256 is not None:
            raise ValueError("unexpected restricted observation")
        return {"lane": lane, "packages": delivery.restricted_routes(entries)}, context
    if observation is None or observation_sha256 is None:
        raise ValueError("general router observation pin required")
    live = pinned_mapping(observation, observation_sha256)
    observed = live["observed_utc"]
    timestamp(observed)
    db = generation / lane / "registry.sqlite3"
    snapshot, counts = delivery.registry_counts(db)
    item = receipt["lanes"][lane]
    with closing(registry.ro(db)) as c:
        if registry_census(c) != receipt["public_census_sha256"]:
            raise ValueError("generation public census mismatch")
    if (
        snapshot["logical_sha256"] != item["logical_sha256"]
        or snapshot["built_utc"] != item["built_utc"]
        or file_digest(db) != item["file_sha256"]
    ):
        raise ValueError("router registry observation mismatch")
    packages = delivery.route(entries, live, counts)
    queue = {
        "lane": lane,
        "registry_snapshot": snapshot,
        "acceptance_refresh": register["refresh"].get("at"),
        "observed_utc": observed,
        "base": live["base"],
        "open_prs": live["open_prs"],
        "packages": packages,
        "role_c_queue": delivery.integration_queue(packages, live),
        "counts": {},
    }
    for p in packages:
        action = p["action"]
        queue["counts"][action] = queue["counts"].get(action, 0) + 1
    context.update(
        observation_sha256=observation_sha256,
        observed_utc=observed,
        registry_snapshot=snapshot,
    )
    return queue, context


def project_package(p: dict[str, Any], lane: str) -> dict[str, Any]:
    programme, owner = p["programme"], p["owner"]
    if (
        delivery.ROLES.get(programme) != owner
        or (lane == "general" and programme not in ("ANN", "WHALE"))
        or (lane == "restricted" and programme not in ("GEO", "WHALE"))
    ):
        raise ValueError("invalid package route")
    out = {
        "programme": programme,
        "owner": owner,
        "obligation": token(p["obligation"]),
        "action": token(p["action"]),
        "authority": p["authority"],
    }
    if lane == "general":
        core = {k: v for k, v in p.items() if k != "work_package_id"}
        package_id = hexsha(p["work_package_id"], 64)
        if delivery.digest(core) != package_id:
            raise ValueError("router package digest mismatch")
        out.update(work_package_id=package_id, base=hexsha(p["base"]))
        if p["parent_issue"] is not None:
            out["parent_issue"] = prnum(p["parent_issue"])
    return out


def obligation_tokens(values: list[str]) -> list[str]:
    result = [token(value) for value in values]
    if result != sorted(set(result)):
        raise ValueError("noncanonical integration associations")
    return result


def project_integration(p: dict[str, Any]) -> dict[str, Any]:
    if (
        p["owner"] != "Role C"
        or p["eligibility"] != "NOT_ESTABLISHED_BY_ROUTER"
        or p["action"] != "RECONCILE_EXISTING_PROTECTED_QUEUE"
        or type(p["draft"]) is not bool
    ):
        raise ValueError("invalid integration observation")
    return {
        "owner": "Role C",
        "pr": prnum(p["pr"]),
        "head": hexsha(p["head"]),
        "base": hexsha(p["base"]),
        "draft": p["draft"],
        "eligibility": p["eligibility"],
        "action": p["action"],
        "registered_obligations": obligation_tokens(p["registered_obligations"]),
        "candidate_obligations": obligation_tokens(p["candidate_obligations"]),
    }


def checked_message(row: tuple[str, str, str, str, str], lane: str) -> dict[str, Any]:
    ident, recipient, subject, payload, created = row
    regular = json.loads(payload)
    package = regular["package"]
    timestamp(created)
    if (
        canonical(regular) != payload
        or digest(regular) != ident
        or regular["lane"] != lane
        or regular["authority"] != AUTHORITY
        or recipient != package["owner"]
        or subject
        != str(
            package.get("pr") if recipient == "Role C" else package.get("obligation")
        )
        or (
            lane != "general"
            if recipient == "Role C"
            else delivery.ROLES.get(package.get("programme")) != recipient
        )
    ):
        raise ValueError("invalid stored inbox message")
    if "observation" in regular:
        context = regular["observation"]
        hexsha(context["generation_receipt_sha256"], 64)
        hexsha(context["register_sha256"], 64)
        if lane == "general":
            hexsha(context["observation_sha256"], 64)
            timestamp(context["observed_utc"])
            hexsha(context["registry_snapshot"]["logical_sha256"], 64)
    return dict(regular)


def validate_inbox(c: sqlite3.Connection, lane: str) -> None:
    if c.execute("PRAGMA user_version").fetchone()[0] != 1 or not exact_schema(
        c, SCHEMA
    ):
        raise ValueError("existing file is not canonical inbox")
    if c.execute("SELECT lane FROM inbox_meta").fetchall() != [(lane,)]:
        raise ValueError("inbox lane mismatch or missing binding")
    if (
        c.execute("PRAGMA quick_check").fetchall() != [("ok",)]
        or c.execute("PRAGMA foreign_key_check").fetchone() is not None
        or c.execute(
            "SELECT 1 FROM receipts r JOIN inbox i ON r.message_id=i.id WHERE r.recipient!=i.recipient LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise ValueError("inbox integrity failure")
    for row in c.execute("SELECT id,recipient,subject,payload,created FROM inbox"):
        checked_message(row, lane)


def initialize_inbox(path: Path, lane: str) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".inbox-") as t:
        prepared = Path(t) / "prepared.sqlite3"
        with closing(sqlite3.connect(prepared)) as c:
            c.execute("PRAGMA synchronous=FULL")
            c.executescript(SCHEMA)
            with c:
                c.execute("INSERT INTO inbox_meta VALUES(?)", (lane,))
        prepared.chmod(0o600)
        sync_file(prepared)
        try:
            # One complete database wins, with no overwrite of a competing lane or foreign file.
            os.link(prepared, path)
        except FileExistsError:
            return
        prepared.unlink()


def inbox(path: Path, lane: str) -> sqlite3.Connection:
    """Open a validated inbox or atomically install a lane-bound empty inbox."""
    if lane not in registry.LANES:
        raise ValueError("unknown inbox lane")
    private_root(path.parent)
    if not os.path.lexists(path):
        initialize_inbox(path, lane)
    regular_size(path, MAX_FILE_BYTES)
    st = path.lstat()
    c = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=5)
    try:
        c.execute("PRAGMA trusted_schema=OFF")
        c.execute("PRAGMA foreign_keys=ON")
        with c:
            c.execute("BEGIN")
            validate_inbox(c, lane)
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError("private inbox file required")
        sync_dir(
            path.parent
        )  # also repairs directory durability after a prior interrupted install
        c.execute("PRAGMA synchronous=FULL")
        pages = MAX_FILE_BYTES // c.execute("PRAGMA page_size").fetchone()[0]
        c.execute(f"PRAGMA max_page_count={pages}")
    except BaseException:
        c.close()
        raise
    return c


def bound_lane(c: sqlite3.Connection) -> str:
    row = c.execute("SELECT lane FROM inbox_meta").fetchone()
    if row is None or row[0] not in registry.LANES:
        raise ValueError("inbox lane binding missing")
    return str(row[0])


def publish(
    c: sqlite3.Connection,
    lane: str,
    queue: dict[str, Any],
    *,
    generation: Path,
    receipt_sha256: str,
    register: dict[str, Any],
    register_sha256: str,
    observation: dict[str, Any] | None = None,
    observation_sha256: str | None = None,
) -> int:
    """Store one exact router observation as an atomic, recipient-bound batch."""
    if lane != bound_lane(c) or queue.get("lane") != lane:
        raise ValueError("lane mismatch")
    expected, context = verified_queue(
        lane,
        generation,
        receipt_sha256,
        register,
        register_sha256,
        observation,
        observation_sha256,
    )
    if canonical(queue) != canonical(expected):
        raise ValueError("queue differs from exact lane router output")
    items = [project_package(p, lane) for p in expected["packages"]]
    items.extend(project_integration(p) for p in expected.get("role_c_queue", []))
    before = c.total_changes
    with c:
        for item in items:
            body = {
                "authority": AUTHORITY,
                "lane": lane,
                "package": item,
                "observation": context,
            }
            c.execute(
                "INSERT INTO inbox VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                (
                    digest(body),
                    item["owner"],
                    str(item.get("pr", item.get("obligation"))),
                    canonical(body),
                    utc(),
                ),
            )
    return c.total_changes - before


def pending(c: sqlite3.Connection, recipient: str) -> list[dict[str, Any]]:
    """Return verified-format pending messages for the named local recipient."""
    lane = bound_lane(c)
    result = []
    for row in c.execute(
        "SELECT id,recipient,subject,payload,created FROM inbox i WHERE recipient=? AND NOT EXISTS"
        "(SELECT 1 FROM receipts r WHERE r.message_id=i.id AND r.recipient=i.recipient) ORDER BY created,id",
        (recipient,),
    ):
        body = checked_message(row, lane)
        if "observation" in body:
            result.append({"id": row[0], "payload": body})
    return result


def ack(c: sqlite3.Connection, recipient: str, message_id: str) -> None:
    """Record an explicit local ACK from the authorized recipient."""
    lane = bound_lane(c)
    with c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT id,recipient,subject,payload,created FROM inbox WHERE id=? AND recipient=?",
            (message_id, recipient),
        ).fetchone()
        if row is None or "observation" not in checked_message(row, lane):
            raise ValueError("recipient or verified message mismatch")
        c.execute(
            "INSERT INTO receipts VALUES(?,?, 'ACK',?) ON CONFLICT DO NOTHING",
            (message_id, recipient, utc()),
        )


ConfigStore.instance().store(
    name="steward_ops_connect",
    node={
        "history": "???",
        "journal": "???",
        "root": "???",
        "evidence": "???",
        "evidence_sha256": "???",
        "defaults": [
            "_self_",
            {"override /hydra/job_logging": "disabled"},
            {"override /hydra/hydra_logging": "disabled"},
        ],
        "hydra": {
            "output_subdir": None,
            "run": {"dir": "."},
            "job": {"chdir": False},
        },
    },
)


@hydra.main(version_base="1.3", config_path=None, config_name="steward_ops_connect")
def main(cfg: DictConfig) -> None:
    """Run a receipt-pinned pilot refresh and emit a JSON result."""
    try:
        inputs = tuple(
            str(cfg.get(key) or "")
            for key in ("history", "journal", "root", "evidence", "evidence_sha256")
        )
        if not all(inputs):
            raise ValueError("source paths and independent evidence pin required")
        history, journal, root, evidence, pin = inputs
        result = refresh(
            Path(history), Path(journal), Path(root), json_document(Path(evidence)), pin
        )
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        OverflowError,
        IndexError,
        AttributeError,
        sqlite3.Error,
        RecursionError,
    ):
        print(
            '{"status":"REFUSED","reason":"invalid, stale, busy or unbound pilot input"}'
        )
        raise SystemExit(1) from None
    print(canonical(result))
    if result["status"] != "PUBLISHED":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
