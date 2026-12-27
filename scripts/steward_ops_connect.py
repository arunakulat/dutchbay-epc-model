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
MESSAGE_FORMAT = "steward-pilot-message-v2"
GENERAL_ACTIONS = {
    delivery.CLAIM,
    "RECONCILE_MALFORMED_PR_LINK",
    "ADVANCE_EXISTING_PR_WITHIN_SCOPE",
    "RECONCILE_POSSIBLE_EXISTING_PR",
    "RECONCILE_PARENT_SOURCE",
    "RECONCILE_MISSING_PR_SUBJECT",
    "RECONCILE_LANDED_COMPONENT_AND_RESIDUAL",
    "RECONCILE_CLOSED_OR_UNMAPPED_PARENT",
}
RESTRICTED_ACTIONS = {
    "GEO": {"CONTINUE_EXISTING_SERIAL_STAGE_AND_RECONCILE"},
    "WHALE": {"ORIGINAL_TEN_EXISTING_SCOPE_RECONCILE", delivery.FIRST_WAVE},
}
MAX_SOURCE_BYTES = 8 << 20
MAX_FILE_BYTES = 64 << 20
MAX_DOCUMENT_BYTES = 2 << 20
MAX_SQLITE_HEAP = 128 << 20
MAX_INPUT_ROWS = 50_000  # arch01: operational input row count cap
MIN_FREE_BYTES = 6 * MAX_FILE_BYTES
REFRESH_SECONDS = 60  # arch01: operational UI/status refresh interval (seconds)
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
        src.backup(
            dst,
            pages=128,
            sleep=0.02,  # arch01: SQLite online backup page sleep interval (seconds)
            progress=progress,
        )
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
            "history_current_observed_through_utc",
            "census",
            "source_mode",
        }
        or e["format"] != "steward-pilot-source-v2"
        or e["source_mode"] != "DETACHED_EXPORTS"
        or e["journal_repository"] != persist.REPO
        or type(e["journal_tip"]) is not int
        or not 0 < e["journal_tip"] <= MAX_INPUT_ROWS
        or e["history_repositories"]
        != {
            tracker: registry.repository(tracker)
            for trackers in registry.LANES.values()
            for tracker in trackers
        }
    ):
        raise ValueError("explicit source repository and epoch evidence required")
    token(e["journal_epoch"])
    timestamp(e["history_current_observed_through_utc"])
    census = e["census"]
    if (
        not isinstance(census, dict)
        or set(census) != {"coverage", "observed_utc", "epoch", "tip", "trackers"}
        or census["coverage"] != "COMPLETE_TRACKER_COMMENT_CENSUS"
        or census["epoch"] != e["journal_epoch"]
        or type(census["tip"]) is not int
        or census["tip"] != e["journal_tip"]
        or not isinstance(census["trackers"], dict)
        or set(census["trackers"]) != {str(issue) for issue in persist.TRACKERS}
    ):
        raise ValueError("independent complete census evidence required")
    timestamp(census["observed_utc"])
    for key in (
        "journal_snapshot_sha256",
        "history_snapshot_sha256",
        "history_schema_sha256",
    ):
        hexsha(e[key], 64)


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def journal_comment(issue: int, raw: str) -> dict[str, Any]:
    x = json.loads(raw, object_pairs_hook=_unique_json_pairs)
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
        data = json.loads(raw, object_pairs_hook=_unique_json_pairs)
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


def check_census(
    current: dict[tuple[int, int], dict[str, Any]],
    replay: dict[str, Any],
    evidence: dict[str, Any],
) -> datetime:
    census = evidence["census"]
    observed = timestamp(census["observed_utc"])
    if (
        not current
        or not 0 <= time.time() - observed.timestamp() <= persist.STALE_SECONDS
    ):
        raise ValueError("empty or stale independent census")
    for issue in persist.TRACKERS:
        comments = sorted(
            (row for (tracker, _), row in current.items() if tracker == issue),
            key=lambda row: row["id"],
        )
        last = max(comments, key=lambda row: (row["created"], row["id"]), default=None)
        expected = {
            "count": len(comments),
            "anchor_id": last["id"] if last else None,
            "anchor_updated": last["updated"] if last else None,
            "comments_sha256": digest(comments),
        }
        if canonical(census["trackers"][str(issue)]) != canonical(expected):
            raise ValueError("independent census does not match journal replay")
    # Both independently timed observations must be late enough to justify absence.
    cutoff = min(observed, datetime.fromtimestamp(replay["journal_last_success"], UTC))
    if any(timestamp(row["updated"]) > cutoff for row in current.values()):
        raise ValueError("current comment postdates census observation")
    return cutoff


def ingest(
    history: sqlite3.Connection, journal: sqlite3.Connection, evidence: dict[str, Any]
) -> dict[str, Any]:
    """Reconcile a verified disposable snapshot; retain exact body versions."""
    validate_source_evidence(evidence)
    validate_history(history, evidence["history_schema_sha256"])
    current, versions, result = replay_journal(journal, evidence["journal_tip"])
    absence_cutoff = check_census(current, result, evidence)
    keys = {(str(issue), str(ident)) for issue, ident in current}
    history_bound = timestamp(evidence["history_current_observed_through_utc"])
    old = history.execute("SELECT count(*) FROM sources").fetchone()[0]
    absent = 0
    with history:
        history.execute("BEGIN IMMEDIATE")
        preexisting_keys = {
            (tr, ident)
            for tr, ident in history.execute(
                "SELECT DISTINCT tracker,id FROM sources WHERE tracker IN "
                f"({','.join('?' * len(registry.PUBLIC_TRACKERS))})",
                registry.PUBLIC_TRACKERS,
            ).fetchall()
        }
        for tr, ident in history.execute(
            "SELECT DISTINCT tracker,id FROM sources WHERE current_version=1 AND tracker IN "
            f"({','.join('?' * len(registry.PUBLIC_TRACKERS))})",
            registry.PUBLIC_TRACKERS,
        ).fetchall():
            if (tr, ident) not in keys:
                if history_bound >= absence_cutoff or any(
                    timestamp(updated) >= absence_cutoff
                    for (updated,) in history.execute(
                        "SELECT updated FROM sources WHERE tracker=? AND id=?",
                        (tr, ident),
                    )
                ):
                    raise ValueError("absent history observation may postdate census")
                history.execute(
                    "UPDATE sources SET current_version=0 WHERE tracker=? AND id=?",
                    (tr, ident),
                )
                absent += 1
        for x in versions:
            tr, key = str(x["issue"]), str(x["id"])
            sha = registry.sha(x["body"])
            existing = history.execute(
                "SELECT created,updated,body FROM sources WHERE tracker=? AND id=? AND sha=?",
                (tr, key, sha),
            ).fetchone()
            if existing is None:
                history.execute(
                    "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,0)",
                    (
                        tr,
                        key,
                        sha,
                        x["created"],
                        x["updated"],
                        x["body"],
                        "[]",
                        "[]",
                        "STEWARD_SNAPSHOT_UNREVIEWED",
                    ),
                )
            else:
                if existing[0] != x["created"] or existing[2] != x["body"]:
                    raise ValueError("conflicting retained history source identity")
                if timestamp(x["updated"]) > timestamp(existing[1]):
                    history.execute(
                        "UPDATE sources SET updated=? WHERE tracker=? AND id=? AND sha=?",
                        (x["updated"], tr, key, sha),
                    )
        rows = []
        for (issue, ident), x in current.items():
            tr, key = str(issue), str(ident)
            sha = registry.sha(x["body"])
            updated = timestamp(x["updated"])
            existing_current = [
                row[0]
                for row in history.execute(
                    "SELECT sha FROM sources WHERE tracker=? AND id=? AND current_version=1",
                    (tr, key),
                )
            ]
            if existing_current != [sha] and (
                history_bound >= absence_cutoff
                or ((tr, key) in preexisting_keys and history_bound >= updated)
            ):
                raise ValueError("present history observation may postdate census")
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
        independent_census_sha256=digest(evidence["census"]),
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


RECEIPT_FIELDS = {
    "authority",
    "observed_utc",
    "generation",
    "source_evidence_sha256",
    "input_snapshot_sha256",
    "journal_epoch",
    "journal_first_seq",
    "journal_tip",
    "journal_anchor_counts",
    "journal_gap_event_count",
    "journal_deleted_or_hidden_events",
    "journal_comments",
    "journal_last_success",
    "historical_gap_not_repaired",
    "absent_current_demoted_not_deletion_claim",
    "new_versions",
    "public_census_sha256",
    "independent_census_sha256",
    "code_sha256",
    "registry_code_sha256",
    "lanes",
}


def read_generation_receipt(path: Path, expected: str) -> dict[str, Any]:
    private_root(path)
    if not re.fullmatch(r"generation-[0-9a-f]{64}", path.name):
        raise ValueError("published generation required")
    receipt = json_document(path / "receipt.json")
    if digest(receipt) != hexsha(expected, 64):
        raise ValueError("generation receipt mismatch")
    closed_fields(receipt, RECEIPT_FIELDS)
    if (
        receipt["authority"] != AUTHORITY
        or receipt["generation"] != path.name
        or path.name != "generation-" + receipt["source_evidence_sha256"]
        or not isinstance(receipt["lanes"], dict)
        or set(receipt["lanes"]) != set(registry.LANES)
        or type(receipt["journal_first_seq"]) is not int
        or receipt["journal_first_seq"] != 1
        or type(receipt["journal_tip"]) is not int
        or not 0 < receipt["journal_tip"] <= MAX_INPUT_ROWS
        or type(receipt["journal_comments"]) is not int
        or not 0 < receipt["journal_comments"] <= MAX_INPUT_ROWS
        or isinstance(receipt["journal_last_success"], bool)
        or not isinstance(receipt["journal_last_success"], (int, float))
        or not math.isfinite(receipt["journal_last_success"])
        or receipt["journal_last_success"] <= 0
        or receipt["historical_gap_not_repaired"] is not True
        or any(
            type(receipt[k]) is not int or receipt[k] < 0
            for k in (
                "journal_gap_event_count",
                "journal_deleted_or_hidden_events",
                "absent_current_demoted_not_deletion_claim",
                "new_versions",
            )
        )
        or not isinstance(receipt["journal_anchor_counts"], dict)
        or set(receipt["journal_anchor_counts"]) != {str(i) for i in persist.TRACKERS}
        or any(
            type(v) is not int or v < 0
            for v in receipt["journal_anchor_counts"].values()
        )
        or sum(receipt["journal_anchor_counts"].values()) != receipt["journal_comments"]
    ):
        raise ValueError("generation receipt mismatch")
    timestamp(receipt["observed_utc"])
    token(receipt["journal_epoch"])
    for key in (
        "source_evidence_sha256",
        "public_census_sha256",
        "independent_census_sha256",
        "code_sha256",
        "registry_code_sha256",
    ):
        evidence_hash(receipt[key])
    if receipt["public_census_sha256"] == census_digest([]):
        raise ValueError("empty general census in generation receipt")
    snapshots = receipt["input_snapshot_sha256"]
    closed_fields(snapshots, {"history", "journal"})
    evidence_hash(snapshots["history"])
    evidence_hash(snapshots["journal"])
    for lane_name, item in receipt["lanes"].items():
        closed_fields(item, {"versions", "logical_sha256", "built_utc", "file_sha256"})
        if type(item["versions"]) is not int or item["versions"] < (
            1 if lane_name == "general" else 0
        ):
            raise ValueError("generation lane count invalid")
        timestamp(item["built_utc"])
        evidence_hash(item["logical_sha256"])
        evidence_hash(item["file_sha256"])
    return receipt


def registry_view(
    path: Path, lane: str, receipt: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    """Verify and query one private image made from the exact pinned SQLite bytes."""
    db = path / lane / "registry.sqlite3"
    private_root(db.parent)
    immutable_db(db)
    regular_size(db, MAX_FILE_BYTES)
    fd = os.open(db, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
            raise ValueError("invalid generation artifact")
        raw = stream.read(MAX_FILE_BYTES + 1)
        after = db.lstat()
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(before, key) != getattr(after, key) for key in fields):
            raise ValueError("generation artifact changed during read")
    immutable_db(db)
    item = receipt["lanes"][lane]
    if len(raw) > MAX_FILE_BYTES or hashlib.sha256(raw).hexdigest() != hexsha(
        item["file_sha256"], 64
    ):
        raise ValueError("generation artifact differs from receipt")
    try:
        with closing(sqlite3.connect(":memory:")) as c:
            c.deserialize(raw)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA trusted_schema=OFF")
            c.execute("PRAGMA query_only=ON")
            if not exact_schema(c, registry.SCHEMA):
                raise ValueError("generation registry schema mismatch")
            meta = registry.verify(c, lane)
            if (
                meta["built_utc"] != item["built_utc"]
                or meta["source_count"] != item["versions"]
                or meta["logical_sha256"] != item["logical_sha256"]
                or (
                    lane == "general"
                    and (
                        c.execute(
                            "SELECT count(*) FROM evidence WHERE current_version=1"
                        ).fetchone()[0]
                        != receipt["journal_comments"]
                        or registry_census(c) != receipt["public_census_sha256"]
                    )
                )
            ):
                raise ValueError("generation registry identity or census mismatch")
            snapshot = {
                key: meta[key] for key in ("built_utc", "logical_sha256", "authority")
            }
            counts: dict[str, dict[str, int]] = {}
            if lane == "general":
                for key, relation, count in c.execute(
                    "SELECT obligation_id,relation,count(*) FROM scope_links GROUP BY obligation_id,relation"
                ):
                    counts.setdefault(key, {})[relation] = count
    except sqlite3.Error as exc:
        raise ValueError("generation registry integrity or FTS mismatch") from exc
    after = db.lstat()
    if any(getattr(before, key) != getattr(after, key) for key in fields):
        raise ValueError("generation artifact changed during verification")
    immutable_db(db)
    return snapshot, counts


def generation_receipt(path: Path, expected: str) -> dict[str, Any]:
    """Verify independently pinned receipt and both lanes before reuse."""
    receipt = read_generation_receipt(path, expected)
    for lane in registry.LANES:
        registry_view(path, lane, receipt)
    return receipt


def publication_result(
    path: Path, receipt: dict[str, Any], *, cleanup_failed: bool = False
) -> dict[str, Any]:
    status = "VISIBLE_CLEANUP_UNCONFIRMED" if cleanup_failed else "PUBLISHED"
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
    prior_receipt_sha256: str | None = None,
) -> dict[str, Any]:
    """Build both lanes in a bounded worker and publish one recoverable generation."""
    private_root(root)
    validate_source_evidence(evidence)
    if digest(evidence) != hexsha(evidence_sha256, 64):
        raise ValueError("source evidence pin mismatch")
    published = root / ("generation-" + evidence_sha256)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(published):
            if prior_receipt_sha256 is None:
                raise ValueError("independently recorded prior receipt pin required")
            receipt = generation_receipt(published, prior_receipt_sha256)
            if (
                receipt["journal_epoch"] != evidence["journal_epoch"]
                or receipt["journal_tip"] != evidence["journal_tip"]
                or receipt["independent_census_sha256"] != digest(evidence["census"])
                or receipt["input_snapshot_sha256"]
                != {
                    key: evidence[f"{key}_snapshot_sha256"]
                    for key in ("history", "journal")
                }
            ):
                raise ValueError("existing generation source evidence mismatch")
            return publication_result(published, receipt)
        if prior_receipt_sha256 is not None:
            raise ValueError("prior generation unavailable")
        for source in (history, journal):
            regular_size(source, MAX_SOURCE_BYTES)
        if registry.identity(history) == registry.identity(journal):
            raise ValueError("source databases alias")
        if shutil.disk_usage(root).free < MIN_FREE_BYTES:
            raise ValueError("insufficient private staging space")
        installed = None
        try:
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
                for child in staging.iterdir():
                    if child != generation:
                        child.unlink()
                generation.rename(published)
                installed = receipt
        except OSError:
            if installed is None:
                raise
            return publication_result(published, installed, cleanup_failed=True)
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


def token(
    value: Any,
    limit: int = 100,  # arch01: operational token string length cap
) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", value)
        or len(value) > limit
    ):
        raise ValueError("invalid routing token")
    return value


def hexsha(
    value: Any,
    length: int = 40,  # arch01: Git SHA-1 hex digest character length
) -> str:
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


def closed_fields(value: Any, fields: set[str]) -> None:
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError("invalid closed pilot document")


def checked_router_observation(
    envelope: dict[str, Any], entries: dict[str, Any], register_sha256: str
) -> dict[str, Any]:
    closed_fields(
        envelope,
        {
            "format",
            "repository",
            "lane",
            "register_sha256",
            "parent_refs",
            "pr_refs",
            "live",
        },
    )
    live = envelope["live"]
    closed_fields(
        live,
        {"stable_open_census", "base", "open_prs", "parents", "prs", "observed_utc"},
    )
    if (
        envelope["format"] != "steward-pilot-router-observation-v1"
        or envelope["repository"] != persist.REPO
        or envelope["lane"] != "general"
        or envelope["register_sha256"] != register_sha256
        or live["stable_open_census"] is not True
        or not isinstance(live["open_prs"], list)
    ):
        raise ValueError("router observation register or scope mismatch")
    hexsha(live["base"])
    timestamp(live["observed_utc"])
    open_prs = [prnum(value) for value in live["open_prs"]]
    parents, prs = delivery.refs(entries)
    all_prs = sorted(set(prs) | set(open_prs))
    if (
        open_prs != sorted(set(open_prs))
        or len(open_prs) > 100
        or canonical(envelope["parent_refs"]) != canonical(sorted(parents))
        or canonical(envelope["pr_refs"]) != canonical(all_prs)
    ):
        raise ValueError("router observation query coverage mismatch")
    closed_fields(live["parents"], {str(n) for n in parents})
    closed_fields(live["prs"], {str(n) for n in all_prs})
    for row in live["parents"].values():
        closed_fields(row, {"state", "body_sha256", "updated"})
        if row["state"] not in ("OPEN", "CLOSED"):
            raise ValueError("invalid observed parent status")
        hexsha(row["body_sha256"], 64)
        timestamp(row["updated"])
    for key, row in live["prs"].items():
        closed_fields(
            row, {"number", "state", "headRefOid", "baseRefOid", "isDraft", "mergedAt"}
        )
        state = row["state"]
        if (
            prnum(row["number"]) != int(key)
            or state not in ("OPEN", "CLOSED", "MERGED")
            or (int(key) in open_prs) != (state == "OPEN")
            or type(row["isDraft"]) is not bool
            or (row["mergedAt"] is not None) != (state == "MERGED")
        ):
            raise ValueError("invalid observed PR subject or status")
        hexsha(row["headRefOid"])
        hexsha(row["baseRefOid"])
        if state == "MERGED":
            timestamp(row["mergedAt"])
    return dict(live)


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
    receipt = read_generation_receipt(generation, receipt_sha256)
    register = pinned_mapping(register, register_sha256)
    entries = delivery.scope(register, lane)
    context: dict[str, Any] = {
        "generation_receipt_sha256": receipt_sha256,
        "register_sha256": register_sha256,
    }
    if lane == "restricted":
        if observation is not None or observation_sha256 is not None:
            raise ValueError("unexpected restricted observation")
        for observed_lane in registry.LANES:
            registry_view(generation, observed_lane, receipt)
        return {"lane": lane, "packages": delivery.restricted_routes(entries)}, context
    if observation is None or observation_sha256 is None:
        raise ValueError("general router observation pin required")
    envelope = pinned_mapping(observation, observation_sha256)
    live = checked_router_observation(envelope, entries, register_sha256)
    observed = live["observed_utc"]
    snapshot, counts = registry_view(generation, lane, receipt)
    registry_view(generation, "restricted", receipt)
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
    if not isinstance(values, list):
        raise ValueError("integration associations must be a list")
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


def _pinned_lane_obligations(
    lane: str,
    register: dict[str, Any] | None,
    register_sha256: str | None,
) -> tuple[str | None, set[str] | None]:
    if register is None and register_sha256 is None:
        return None, None
    if register is None or register_sha256 is None:
        raise ValueError("register and register_sha256 must be supplied together")
    checked = pinned_mapping(register, register_sha256)
    return register_sha256, set(delivery.scope(checked, lane))


def validate_message_projection(
    body: dict[str, Any],
    lane: str,
    *,
    allowed_obligations: set[str] | None = None,
    expected_register_sha256: str | None = None,
) -> None:
    closed_fields(body, {"format", "authority", "lane", "package", "observation"})
    if body["format"] != MESSAGE_FORMAT:
        raise ValueError("unknown inbox message format")
    package = body["package"]
    if package["owner"] == "Role C":
        if lane != "general" or canonical(project_integration(package)) != canonical(
            package
        ):
            raise ValueError("invalid stored integration projection")
        assoc = set(package["registered_obligations"]) | set(
            package["candidate_obligations"]
        )
        if set(package["registered_obligations"]) & set(
            package["candidate_obligations"]
        ):
            raise ValueError("overlapping stored integration associations")
        if any(re.match(r"^GEO(?:$|[-_.0-9])", ob, re.I) for ob in assoc):
            raise ValueError("restricted GEO obligation in general Role C message")
        if allowed_obligations is not None and not assoc <= allowed_obligations:
            raise ValueError(
                "Role C integration associations outside bound general register"
            )
    else:
        fields = {"programme", "owner", "obligation", "action", "authority"}
        if lane == "general":
            fields.update(("work_package_id", "base"))
            if "parent_issue" in package:
                fields.add("parent_issue")
                prnum(package["parent_issue"])
        closed_fields(package, fields)
        programme = token(package["programme"])
        action = token(package["action"])
        obligation = token(package["obligation"])
        if (
            delivery.ROLES.get(programme) is None
            or delivery.ROLES[programme] != package["owner"]
        ):
            raise ValueError("invalid stored package recipient")
        if lane == "general":
            if (
                programme not in ("ANN", "WHALE")
                or re.match(r"^GEO(?:$|[-_.0-9])", obligation, re.I) is not None
                or (
                    action not in GENERAL_ACTIONS
                    and (programme, action) != ("WHALE", delivery.FIRST_WAVE)
                )
                or package["authority"] != "WORK_PACKAGE_NOT_WRITER_LEASE_OR_ACCEPTANCE"
            ):
                raise ValueError("invalid stored general lane action or authority")
            evidence_hash(package["work_package_id"])
            hexsha(package["base"])
        elif (
            action not in RESTRICTED_ACTIONS.get(programme, ())
            or package["authority"] != "RESTRICTED_ROUTING_ONLY_NO_STAGE_RELEASE"
        ):
            raise ValueError("invalid stored restricted lane action or authority")
        if allowed_obligations is not None and obligation not in allowed_obligations:
            raise ValueError("package obligation outside bound lane register")
    context = body["observation"]
    fields = {"generation_receipt_sha256", "register_sha256"}
    if lane == "general":
        fields.update(("observation_sha256", "observed_utc", "registry_snapshot"))
    closed_fields(context, fields)
    evidence_hash(context["generation_receipt_sha256"])
    evidence_hash(context["register_sha256"])
    if (
        expected_register_sha256 is not None
        and context["register_sha256"] != expected_register_sha256
    ):
        raise ValueError("stored message register_sha256 differs from pinned register")
    if lane == "general":
        evidence_hash(context["observation_sha256"])
        timestamp(context["observed_utc"])
        snapshot = context["registry_snapshot"]
        closed_fields(snapshot, {"logical_sha256", "built_utc", "authority"})
        evidence_hash(snapshot["logical_sha256"])
        timestamp(snapshot["built_utc"])
        if snapshot["authority"] != "DERIVED_SNAPSHOT_NOT_ACCEPTANCE":
            raise ValueError("invalid stored registry authority")


def evidence_hash(value: Any) -> None:
    if hexsha(value, 64) == "0" * 64:
        raise ValueError("empty evidence hash")


def _cohort_general_obligations(
    c: sqlite3.Connection, observation: dict[str, Any]
) -> set[str]:
    """General obligations published in this inbox for the exact router observation."""
    allowed: set[str] = set()
    target = canonical(observation)
    for row in c.execute(
        "SELECT id,recipient,subject,payload,created FROM inbox WHERE recipient IN ('Role A','Role B')"
    ):
        body = checked_message(row, "general")
        if body is not None and canonical(body["observation"]) == target:
            allowed.add(body["package"]["obligation"])
    return allowed


def checked_message(
    row: tuple[str, str, str, str, str],
    lane: str,
    *,
    c: sqlite3.Connection | None = None,
    allowed_obligations: set[str] | None = None,
    expected_register_sha256: str | None = None,
) -> dict[str, Any] | None:
    ident, recipient, subject, payload, created = row
    try:
        body = json.loads(payload)
        package = body["package"]
        timestamp(created)
        if (
            canonical(body) != payload
            or digest(body) != ident
            or body["lane"] != lane
            or body["authority"] != AUTHORITY
            or recipient != package["owner"]
            or subject
            != str(
                package.get("pr")
                if recipient == "Role C"
                else package.get("obligation")
            )
        ):
            raise ValueError("incorrect stored message binding")
        if "format" not in body:
            fields = {"authority", "lane", "package"}
            if "observation" in body:
                fields.add("observation")
            closed_fields(body, fields)
            return None  # Legacy bytes and ACKs remain in the database.
        if (
            lane == "restricted"
            and body.get("format") == MESSAGE_FORMAT
            and isinstance(package, dict)
            and package.get("programme") == "GEO"
            and package.get("owner")
            in ("Geo Workspace Verification -03", "GEO Workspace Verification -03")
        ):
            normalized = dict(body)
            normalized["package"] = {**package, "owner": delivery.ROLES["GEO"]}
            validate_message_projection(
                normalized,
                lane,
                allowed_obligations=allowed_obligations,
                expected_register_sha256=expected_register_sha256,
            )
            return None  # Legacy v2 workspace-named GEO rows and ACKs remain intact.
        effective_allowed = allowed_obligations
        if recipient == "Role C" and lane == "general" and c is not None:
            cohort = _cohort_general_obligations(c, body["observation"])
            effective_allowed = (
                cohort if effective_allowed is None else (effective_allowed & cohort)
            )
        validate_message_projection(
            body,
            lane,
            allowed_obligations=effective_allowed,
            expected_register_sha256=expected_register_sha256,
        )
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError) as exc:
        raise ValueError("invalid stored inbox message") from exc
    return dict(body)


def validate_inbox(
    c: sqlite3.Connection,
    lane: str,
    *,
    allowed_obligations: set[str] | None = None,
    expected_register_sha256: str | None = None,
) -> None:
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
    rows = c.execute(
        "SELECT id,recipient,subject,payload,created FROM inbox"
    ).fetchall()
    for row in rows:
        checked_message(
            row,
            lane,
            c=c,
            allowed_obligations=allowed_obligations,
            expected_register_sha256=expected_register_sha256,
        )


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


def inbox(
    path: Path,
    lane: str,
    *,
    register: dict[str, Any] | None = None,
    register_sha256: str | None = None,
) -> sqlite3.Connection:
    """Open a validated inbox or atomically install a lane-bound empty inbox."""
    if lane not in registry.LANES:
        raise ValueError("unknown inbox lane")
    expected_reg_sha, allowed = _pinned_lane_obligations(
        lane, register, register_sha256
    )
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
            validate_inbox(
                c,
                lane,
                allowed_obligations=allowed,
                expected_register_sha256=expected_reg_sha,
            )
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
    allowed = set(delivery.scope(pinned_mapping(register, register_sha256), lane))
    items = [project_package(p, lane) for p in expected["packages"]]
    items.extend(project_integration(p) for p in expected.get("role_c_queue", []))
    before = c.total_changes
    with c:
        for item in items:
            body = {
                "format": MESSAGE_FORMAT,
                "authority": AUTHORITY,
                "lane": lane,
                "package": item,
                "observation": context,
            }
            validate_message_projection(
                body,
                lane,
                allowed_obligations=allowed,
                expected_register_sha256=register_sha256,
            )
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


def pending(
    c: sqlite3.Connection,
    recipient: str,
    *,
    register: dict[str, Any] | None = None,
    register_sha256: str | None = None,
) -> list[dict[str, Any]]:
    """Return verified-format pending messages for the named local recipient."""
    lane = bound_lane(c)
    expected_reg_sha, allowed = _pinned_lane_obligations(
        lane, register, register_sha256
    )
    result = []
    rows = c.execute(
        "SELECT id,recipient,subject,payload,created FROM inbox i WHERE recipient=? AND NOT EXISTS"
        "(SELECT 1 FROM receipts r WHERE r.message_id=i.id AND r.recipient=i.recipient) ORDER BY created,id",
        (recipient,),
    ).fetchall()
    for row in rows:
        body = checked_message(
            row,
            lane,
            c=c,
            allowed_obligations=allowed,
            expected_register_sha256=expected_reg_sha,
        )
        if body is not None:
            result.append({"id": row[0], "payload": body})
    return result


def ack(
    c: sqlite3.Connection,
    recipient: str,
    message_id: str,
    *,
    register: dict[str, Any] | None = None,
    register_sha256: str | None = None,
) -> None:
    """Record an explicit local ACK from the authorized recipient."""
    lane = bound_lane(c)
    expected_reg_sha, allowed = _pinned_lane_obligations(
        lane, register, register_sha256
    )
    with c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT id,recipient,subject,payload,created FROM inbox WHERE id=? AND recipient=?",
            (message_id, recipient),
        ).fetchone()
        if (
            row is None
            or checked_message(
                row,
                lane,
                c=c,
                allowed_obligations=allowed,
                expected_register_sha256=expected_reg_sha,
            )
            is None
        ):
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
        "prior_receipt_sha256": None,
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
            Path(history),
            Path(journal),
            Path(root),
            json_document(Path(evidence)),
            pin,
            cfg.get("prior_receipt_sha256"),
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
