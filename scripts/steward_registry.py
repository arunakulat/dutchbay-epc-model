"""Rebuildable, lane-separated STEWARD evidence search. No workflow authority."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if not TYPE_CHECKING and __package__:
    from . import tracker_lineage as _lineage
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import tracker_lineage as _lineage

PUBLIC_TRACKERS = tuple(str(n) for n in _lineage.load_registry().all_trackers())
PRIVATE_TRACKERS = ("84",)
LANES = {"general": PUBLIC_TRACKERS, "restricted": PRIVATE_TRACKERS}
STATES = {
    "REVIEWED_OPEN",
    "REVIEWED_HISTORICAL",
    "REVIEWED_STANDING_DIRECTIVE",
    "REVIEWED_SUPERSEDED",
    "REVIEWED_SCOPED_RECEIPT",
    "IMPORTED_LEDGER_DISPOSITION",
}
SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA user_version=2;
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE evidence(
 rowid INTEGER PRIMARY KEY, repository TEXT NOT NULL, tracker TEXT NOT NULL,
 comment_id TEXT NOT NULL, sha256 TEXT NOT NULL, created TEXT NOT NULL,
 updated TEXT NOT NULL, body TEXT NOT NULL, origin TEXT NOT NULL,
 current_version INTEGER NOT NULL CHECK(current_version IN (0,1)),
 disposition TEXT, UNIQUE(repository,tracker,comment_id,sha256));
CREATE INDEX evidence_current ON evidence(tracker,current_version,updated,comment_id);
CREATE UNIQUE INDEX evidence_one_current ON evidence(repository,tracker,comment_id) WHERE current_version=1;
CREATE INDEX evidence_disposition ON evidence(disposition,current_version);
CREATE TABLE obligations(id TEXT PRIMARY KEY, programme TEXT, wave INTEGER,
 name TEXT, recorded_status TEXT, refreshed TEXT);
CREATE TABLE scope_links(evidence_id INTEGER NOT NULL REFERENCES evidence(rowid),
 obligation_id TEXT NOT NULL REFERENCES obligations(id),
 relation TEXT NOT NULL CHECK(relation IN ('CANDIDATE','RECORDED_DISPOSITION')),
 PRIMARY KEY(evidence_id,obligation_id,relation));
CREATE INDEX scope_by_obligation ON scope_links(obligation_id,relation,evidence_id);
CREATE VIRTUAL TABLE evidence_fts USING fts5(body,content='evidence',content_rowid='rowid');
"""


def sha(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def ro(path: Path) -> sqlite3.Connection:
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing or symlink database")
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


def identity(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_dev, st.st_ino


def private_parent(path: Path) -> None:
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ValueError("pre-existing private destination directory required")
    if any(
        (ancestor / ".git").exists()
        for ancestor in (parent.resolve(), *parent.resolve().parents)
    ):
        raise ValueError("registry destination inside Git worktree")
    st = parent.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("destination directory must be owner-only")


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def meta(c: sqlite3.Connection) -> dict[str, Any]:
    m = {r[0]: json.loads(r[1]) for r in c.execute("SELECT key,value FROM metadata")}
    checksum = m.pop("metadata_sha256")
    if sha(canonical(m)) != checksum:
        raise ValueError("registry metadata digest mismatch")
    m["metadata_sha256"] = checksum
    if (
        m["format"] != "steward-registry-v2"
        or m["authority"] != "DERIVED_SNAPSHOT_NOT_ACCEPTANCE"
    ):
        raise ValueError("registry format or authority mismatch")
    if c.execute("PRAGMA user_version").fetchone()[0] != 2:
        raise ValueError("registry schema mismatch")
    return m


def list_of_strings(raw: str) -> list[str]:
    if not isinstance(raw, str):
        raise ValueError("invalid scope JSON type")
    value = json.loads(raw)
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        raise ValueError("invalid source scope list")
    return value


def repository(tracker: str) -> str:
    if tracker in PUBLIC_TRACKERS:
        return "arunakulat/dutchbay-epc-model"
    if tracker in PRIVATE_TRACKERS:
        return "arunakulat/DutchBay_RAG"
    raise ValueError("unknown tracker")


def logical_digest(c: sqlite3.Connection) -> str:
    h = hashlib.sha256()
    for query in (
        "SELECT repository,tracker,comment_id,sha256,created,updated,origin,current_version,disposition "
        "FROM evidence ORDER BY repository,tracker,comment_id,sha256",
        "SELECT * FROM obligations ORDER BY id",
        "SELECT e.repository,e.tracker,e.comment_id,e.sha256,l.obligation_id,l.relation "
        "FROM scope_links l JOIN evidence e ON e.rowid=l.evidence_id "
        "ORDER BY 1,2,3,4,5,6",
    ):
        for row in c.execute(query):
            h.update(
                (
                    json.dumps(list(row), ensure_ascii=False, separators=(",", ":"))
                    + "\n"
                ).encode()
            )
    return h.hexdigest()


def verify(
    c: sqlite3.Connection, lane: str, *, check_fts: bool = False
) -> dict[str, Any]:
    if not c.in_transaction:
        c.execute("BEGIN")
    m = meta(c)
    if m["lane"] != lane:
        raise ValueError("registry format or lane mismatch")
    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("registry integrity failure")
    if c.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("registry foreign key failure")
    for row in c.execute("SELECT repository,tracker,sha256,body FROM evidence"):
        if row["tracker"] not in LANES[lane] or row["repository"] != repository(
            row["tracker"]
        ):
            raise ValueError("cross-lane source")
        if sha(row["body"]) != row["sha256"]:
            raise ValueError("registry body hash mismatch")
    if c.execute("SELECT count(*) FROM evidence").fetchone()[0] != m["source_count"]:
        raise ValueError("registry count mismatch")
    if logical_digest(c) != m["logical_sha256"]:
        raise ValueError("registry logical digest mismatch")
    if (
        c.execute("SELECT count(*) FROM obligations").fetchone()[0]
        != m["obligation_count"]
    ):
        raise ValueError("obligation count mismatch")
    if check_fts:
        c.execute(
            "INSERT INTO evidence_fts(evidence_fts,rank) VALUES('integrity-check',1)"
        )
    else:
        # SQLite FTS5 external-content parity requires an INSERT-form check.
        # Use an isolated in-memory backup; the original remains read-only.
        with closing(sqlite3.connect(":memory:")) as copy:
            c.backup(copy)
            copy.execute(
                "INSERT INTO evidence_fts(evidence_fts,rank) VALUES('integrity-check',1)"
            )
    return m


def _builder_digest() -> str:
    """Identify the code that derives the index, so a changed builder rebuilds."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _open_lane(
    src: sqlite3.Connection, lane: str
) -> tuple[list[sqlite3.Row], sqlite3.Cursor]:
    """Check the source boundaries and select exactly what one lane is built from."""
    if src.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("unsupported source schema")
    present = {r[0] for r in src.execute("SELECT DISTINCT tracker FROM sources")}
    if not present <= set(PUBLIC_TRACKERS + PRIVATE_TRACKERS):
        raise ValueError("unknown source boundary")
    if src.execute(
        "SELECT 1 FROM obligations WHERE restricted IS NULL OR restricted NOT IN (0,1)"
    ).fetchone():
        raise ValueError("unknown obligation boundary")
    obs = list(
        src.execute(
            "SELECT id,programme,wave,name,registered_status,refreshed FROM obligations WHERE restricted=? ORDER BY id",
            (int(lane == "restricted"),),
        )
    )
    marks = ",".join("?" for _ in LANES[lane])
    rows = src.execute(
        "SELECT s.*,d.state AS disposition,d.scopes AS recorded_scopes FROM sources s "
        "LEFT JOIN dispositions d USING(tracker,id,sha) "
        f"WHERE s.tracker IN ({marks}) ORDER BY s.tracker,s.id,s.sha",
        LANES[lane],
    )
    return obs, rows


def _provenance_line(row: sqlite3.Row) -> bytes:
    return (canonical(list(row)) + "\n").encode()


def _is_current(source: Path, previous: dict[str, Any], lane: str) -> bool:
    """True when a rebuild would derive the same index from the same source file.

    ``previous`` must come from ``verify``. The boundary checks still raise here.
    A row that cannot be digested is left for the full build to refuse.
    """
    if previous.get("source_identity") != list(identity(source)) or (
        previous.get("builder_sha256") != _builder_digest()
    ):
        return False
    provenance = hashlib.sha256()
    with closing(ro(source)) as src:
        src.execute("BEGIN")
        obs, rows = _open_lane(src, lane)
        try:
            for ob in obs:
                provenance.update(_provenance_line(ob))
            for row in rows:
                provenance.update(_provenance_line(row))
        except (TypeError, ValueError):
            return False
    return bool(provenance.hexdigest() == previous.get("source_lane_sha256"))


def build(source: Path, dest: Path, lane: str) -> dict[str, Any]:
    """Serialize rebuilds and atomically publish a validated derived index.

    An existing index that verifies and whose input is unchanged is left in place
    and its metadata returned; ``built_utc`` then stays the time it was derived.
    """
    if lane not in LANES:
        raise ValueError("unknown lane")
    private_parent(dest)
    if source.is_symlink() or not source.is_file():
        raise ValueError("missing or symlink source")
    if dest.is_symlink() or source.resolve() == dest.resolve():
        raise ValueError("unsafe registry destination")
    if dest.exists() and identity(source) == identity(dest):
        raise ValueError("registry destination aliases source")
    lock = dest.parent / ("." + dest.name + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
            or st.st_nlink != 1
        ):
            raise ValueError("unsafe registry lock")
        if (st.st_dev, st.st_ino) == identity(source):
            raise ValueError("lock aliases source")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ValueError("registry rebuild busy") from e
        return _build_locked(source, dest, lane)
    finally:
        os.close(fd)


def _build_locked(source: Path, dest: Path, lane: str) -> dict[str, Any]:
    if dest.is_symlink() or source.resolve() == dest.resolve():
        raise ValueError("unsafe registry destination")
    previous_identity = identity(dest) if dest.exists() else None
    if dest.exists():
        if identity(source) == identity(dest):
            raise ValueError("registry destination aliases source")
        with closing(ro(dest)) as previous:
            verified = verify(previous, lane)
    original = identity(source)
    if previous_identity is not None and _is_current(source, verified, lane):
        if identity(source) != original:
            raise ValueError("source identity changed")
        if dest.is_symlink() or identity(dest) != previous_identity:
            raise ValueError("registry destination changed during rebuild")
        return verified
    fd, name = tempfile.mkstemp(prefix=".registry-", suffix=".sqlite3", dir=dest.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        with closing(ro(source)) as src, closing(sqlite3.connect(tmp)) as out:
            src.execute("BEGIN")
            obs, rows = _open_lane(src, lane)
            out.row_factory = sqlite3.Row
            out.executescript(SCHEMA)
            out.executemany(
                "INSERT INTO obligations VALUES(?,?,?,?,?,?)", (tuple(x) for x in obs)
            )
            allowed = {r["id"] for r in obs}
            count = omitted = 0
            provenance = hashlib.sha256()
            for ob in obs:
                provenance.update(_provenance_line(ob))
            for row in rows:
                for key in (
                    "tracker",
                    "id",
                    "sha",
                    "created",
                    "updated",
                    "body",
                    "candidates",
                    "origin",
                ):
                    if not isinstance(row[key], str):
                        raise ValueError("invalid source column type")
                if row["current_version"] not in (0, 1):
                    raise ValueError("invalid current version")
                provenance.update(_provenance_line(row))
                if sha(row["body"]) != row["sha"]:
                    raise ValueError("source body hash mismatch")
                # Free-text review rationales, evidence lists, and private parent data are
                # intentionally not exported by this first metadata-only relationship layer.
                state = row["disposition"]
                if state is not None and state not in STATES:
                    # Preserve unknown source states as unclassified, not as acceptance.
                    state = "UNCLASSIFIED_RECORDED_STATE"
                cur = out.execute(
                    "INSERT INTO evidence(repository,tracker,comment_id,sha256,created,updated,body,origin,current_version,disposition)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        repository(row["tracker"]),
                        row["tracker"],
                        row["id"],
                        row["sha"],
                        row["created"],
                        row["updated"],
                        row["body"],
                        row["origin"],
                        row["current_version"],
                        state,
                    ),
                )
                for relation, values in (
                    ("CANDIDATE", list_of_strings(row["candidates"])),
                    (
                        "RECORDED_DISPOSITION",
                        (
                            list_of_strings(row["recorded_scopes"])
                            if row["recorded_scopes"]
                            else []
                        ),
                    ),
                ):
                    for scope in sorted(set(values)):
                        if scope in allowed:
                            out.execute(
                                "INSERT INTO scope_links VALUES(?,?,?)",
                                (cur.lastrowid, scope, relation),
                            )
                        else:
                            omitted += 1
                count += 1
            out.execute("INSERT INTO evidence_fts(evidence_fts) VALUES('rebuild')")
            m = {
                "format": "steward-registry-v2",
                "source_identity": list(original),
                "source_lane_sha256": provenance.hexdigest(),
                "builder_sha256": _builder_digest(),
                "lane": lane,
                "built_utc": datetime.now(UTC).isoformat(),
                "source_count": count,
                "obligation_count": len(obs),
                "omitted_non_obligation_links": omitted,
                "logical_sha256": logical_digest(out),
                "authority": "DERIVED_SNAPSHOT_NOT_ACCEPTANCE",
            }
            m["metadata_sha256"] = sha(canonical(m))
            out.executemany(
                "INSERT INTO metadata VALUES(?,?)",
                ((k, json.dumps(v)) for k, v in m.items()),
            )
            verify(out, lane, check_fts=True)
            out.commit()
        if identity(source) != original:
            raise ValueError("source identity changed")
        if (
            dest.is_symlink()
            or (identity(dest) if dest.exists() else None) != previous_identity
        ):
            raise ValueError("registry destination changed during rebuild")
        tmp.chmod(0o600)
        with tmp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, dest)
        fd = os.open(dest.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return m
    finally:
        tmp.unlink(missing_ok=True)


def query(
    db: Path,
    lane: str,
    expression: str,
    limit: int = 10,  # arch01: default CLI query result limit
    *,
    history: bool = False,
) -> dict[str, Any]:
    if not expression.strip() or len(expression) > 1000 or not 1 <= limit <= 100:
        raise ValueError("bounded nonempty query required")
    with closing(ro(db)) as c:
        c.execute("BEGIN")
        snapshot = meta(c)
        if snapshot["lane"] != lane:
            raise ValueError("registry lane mismatch")
        marks = ",".join("?" for _ in LANES[lane])
        rows = c.execute(
            "SELECT e.repository,e.tracker,e.comment_id,e.sha256,e.updated,e.current_version,e.disposition "
            "FROM evidence_fts JOIN evidence e ON e.rowid=evidence_fts.rowid "
            f"WHERE evidence_fts MATCH ? AND (? OR e.current_version=1) AND e.tracker IN ({marks}) "
            "ORDER BY bm25(evidence_fts),e.tracker,e.comment_id,e.sha256 LIMIT ?",
            (expression, int(history), *LANES[lane], limit),
        )
        return {"snapshot": snapshot, "rows": [dict(r) for r in rows]}


def exact(
    db: Path, lane: str, tracker: str, comment_id: str, digest: str
) -> dict[str, Any]:
    if tracker not in LANES[lane]:
        raise ValueError("cross-lane exact retrieval refused")
    with closing(ro(db)) as c:
        c.execute("BEGIN")
        snapshot = meta(c)
        if snapshot["lane"] != lane:
            raise ValueError("registry lane mismatch")
        row = c.execute(
            "SELECT * FROM evidence WHERE tracker=? AND comment_id=? AND sha256=?",
            (tracker, comment_id, digest),
        ).fetchone()
        if row is None or sha(row["body"]) != digest:
            raise ValueError("exact source version unavailable or altered")
        if row["repository"] != repository(tracker):
            raise ValueError("registry repository mismatch")
        result = dict(row)
        result["snapshot"] = snapshot
        result["scope_links"] = [
            dict(x)
            for x in c.execute(
                "SELECT obligation_id,relation FROM scope_links WHERE evidence_id=? ORDER BY 1,2",
                (row["rowid"],),
            )
        ]
        return result


def main() -> int:
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lane", required=True, choices=LANES)
    p.add_argument("--db", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--source", required=True, type=Path)
    q = sub.add_parser("search")
    q.add_argument("expression")
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--history", action="store_true")
    e = sub.add_parser("exact")
    e.add_argument("tracker")
    e.add_argument("comment_id")
    e.add_argument("sha256")
    sub.add_parser("verify")
    a = p.parse_args()
    result: dict[str, Any] | list[dict[str, Any]]
    try:
        if a.command == "build":
            result = build(a.source, a.db, a.lane)
        elif a.command == "search":
            result = query(a.db, a.lane, a.expression, a.limit, history=a.history)
        elif a.command == "exact":
            result = exact(a.db, a.lane, a.tracker, a.comment_id, a.sha256)
        else:
            with closing(ro(a.db)) as c:
                result = verify(c, a.lane)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
        # Do not put query text, paths, private bodies, or raw SQLite errors in logs.
        print(
            json.dumps(
                {
                    "status": "REFUSED",
                    "reason": "invalid source, registry, boundary or query",
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
