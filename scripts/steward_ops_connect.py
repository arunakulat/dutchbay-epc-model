"""Connected read-only evidence refresh and local pilot inbox; no workflow authority."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# scripts/ is a namespace in module execution but CI checks scripts as source roots.
# Resolve the single canonical module at runtime rather than duplicate mypy identities.
registry = importlib.import_module("scripts.steward_registry")

ROLES = {"ANN": "Role A", "WHALE": "Role B", "GEO": "Geo Workspace Verification -03"}
AUTHORITY = "PILOT_NOT_ASSIGNMENT_OR_ACCEPTANCE"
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
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def utc() -> str:
    return datetime.now(UTC).isoformat()


def private_root(root: Path) -> None:
    if (
        root.is_symlink()
        or not root.is_dir()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise ValueError("private directory required")


def timestamp(value: str) -> datetime:
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timezone required")
    return t


def file_digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def snapshot(source: Path, target: Path) -> None:
    identity = registry.identity(source)
    started = time.monotonic()

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() - started > 60:
            raise TimeoutError("snapshot deadline exceeded")

    with closing(registry.ro(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst, pages=256, sleep=0.05, progress=progress)
        if registry.identity(source) != identity:
            raise ValueError("source changed during backup")
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("source snapshot corrupt")


def ingest(history: sqlite3.Connection, journal: sqlite3.Connection) -> dict[str, Any]:
    """Extend only a disposable history copy; new versions have no inferred disposition."""
    journal.row_factory = sqlite3.Row
    if journal.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("journal schema mismatch")
    health_rows = journal.execute("SELECT * FROM health").fetchall()
    health = health_rows[0] if len(health_rows) == 1 else None
    if (
        health is None
        or health["gap"]
        or health["stopped"]
        or not 0 <= time.time() - health["last_success"] <= 180
    ):
        raise ValueError("journal not fresh")
    first, tip = journal.execute("SELECT min(seq),max(seq) FROM events").fetchone()
    anchors = {x[0]: x[1] for x in journal.execute("SELECT issue,count FROM anchors")}
    actual = dict(journal.execute("SELECT issue,count(*) FROM comments GROUP BY issue"))
    if (
        set(anchors) != {1353, 1713, 1714}
        or set(actual) - set(anchors)
        or any(count != actual.get(issue, 0) for issue, count in anchors.items())
        or first is None
        or tip is None
        or sum(anchors.values()) == 0
    ):
        raise ValueError("journal anchor coverage mismatch")
    current_keys = {
        (str(x[0]), str(x[1])) for x in journal.execute("SELECT issue,id FROM comments")
    }
    absent_current = 0
    old = history.execute("SELECT count(*) FROM sources").fetchone()[0]
    if history.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("history schema mismatch")

    def append(issue: int, raw: str, current: bool) -> None:
        if issue not in (1353, 1713, 1714):
            raise ValueError("unexpected journal scope")
        x = json.loads(raw)
        if x["issue"] != issue or type(x["id"]) is not int or x["id"] <= 0:
            raise ValueError("source identity mismatch")
        if any(not isinstance(x[k], str) for k in ("body", "created", "updated")):
            raise ValueError("source type mismatch")
        created = timestamp(x["created"])
        updated = timestamp(x["updated"])
        if updated < created:
            raise ValueError("invalid source chronology")
        tr, i, h = str(issue), str(x["id"]), registry.sha(x["body"])
        # Retain previously adjudicated source rows unchanged apart from the current flag.
        history.execute(
            "INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?,?,?,?,0)",
            (
                tr,
                i,
                h,
                x["created"],
                x["updated"],
                x["body"],
                "[]",
                "[]",
                "STEWARD_SNAPSHOT_UNREVIEWED",
            ),
        )
        if current:
            prior = history.execute(
                "SELECT sha,updated FROM sources WHERE tracker=? AND id=?",
                (tr, i),
            ).fetchall()
            if any(
                timestamp(y[1]) > updated or (timestamp(y[1]) == updated and y[0] != h)
                for y in prior
            ):
                raise ValueError("ambiguous source chronology")
            history.execute(
                "UPDATE sources SET current_version=(sha=?) WHERE tracker=? AND id=?",
                (h, tr, i),
            )
            # Same-body observations preserve the original adjudicated source metadata.
            # The journal observation timestamp remains in the source snapshot receipt.

    with history:
        # Absence is not a deletion claim: a complete current journal census can
        # distinguish current observations from retained historical-only versions.
        for tr, i in history.execute(
            "SELECT DISTINCT tracker,id FROM sources WHERE current_version=1 AND tracker IN ('1353','1713','1714')"
        ).fetchall():
            if (tr, i) not in current_keys:
                history.execute(
                    "UPDATE sources SET current_version=0 WHERE tracker=? AND id=?",
                    (tr, i),
                )
                absent_current += 1
        for issue, raw in journal.execute(
            "SELECT issue,payload FROM events WHERE kind IN ('CREATED','EDITED') ORDER BY seq"
        ):
            append(issue, raw, False)
        for issue, i, raw in journal.execute("SELECT issue,id,payload FROM comments"):
            if json.loads(raw)["id"] != i:
                raise ValueError("comment key mismatch")
            append(issue, raw, True)
        if history.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("history relationship corrupt")
    return {
        "journal_tip": tip,
        "journal_first_seq": first,
        "journal_anchor_counts": {str(k): v for k, v in anchors.items()},
        "absent_current_demoted_not_deletion_claim": absent_current,
        "journal_gap_event_count": journal.execute(
            "SELECT count(*) FROM events WHERE kind='MONITORING_GAP'"
        ).fetchone()[0],
        "journal_deleted_or_hidden_events": journal.execute(
            "SELECT count(*) FROM events WHERE kind='DELETED_OR_HIDDEN'"
        ).fetchone()[0],
        "journal_comments": journal.execute("SELECT count(*) FROM comments").fetchone()[
            0
        ],
        "new_versions": history.execute("SELECT count(*) FROM sources").fetchone()[0]
        - old,
        "journal_last_success": health["last_success"],
        "historical_gap_not_repaired": True,
    }


def refresh(history: Path, journal: Path, root: Path) -> dict[str, Any]:
    """Build a complete isolated generation; previous generations remain readable."""
    private_root(root)
    with tempfile.TemporaryDirectory(dir=root, prefix=".source-") as t:
        temp = Path(t)
        hs = temp / "history.sqlite3"
        js = temp / "journal.sqlite3"
        snapshot(history, hs)
        snapshot(journal, js)
        input_hashes = {"history": file_digest(hs), "journal": file_digest(js)}
        with closing(sqlite3.connect(hs)) as h, closing(registry.ro(js)) as j:
            result = ingest(h, j)
        # Publish both lanes only after verification; crash residue in private staging is possible.
        generation = Path(tempfile.mkdtemp(prefix=".generation-", dir=root))
        try:
            for lane in registry.LANES:
                d = generation / lane
                d.mkdir(mode=0o700)
                m = registry.build(hs, d / "registry.sqlite3", lane)
                with closing(registry.ro(d / "registry.sqlite3")) as c:
                    if registry.verify(c, lane) != m:
                        raise ValueError("registry verification mismatch")
                result[lane] = {
                    "versions": m["source_count"],
                    "logical_sha256": m["logical_sha256"],
                }
            published = root / generation.name.removeprefix(".")
            result.update(
                authority=AUTHORITY,
                observed_utc=utc(),
                generation=published.name,
                input_snapshot_sha256=input_hashes,
                code_sha256=file_digest(Path(__file__)),
                registry_code_sha256=file_digest(Path(str(registry.__file__))),
            )
            receipt = generation / "receipt.json"
            receipt.write_text(canonical(result))
            for lane in registry.LANES:
                with (generation / lane / "registry.sqlite3").open("rb") as f:
                    os.fsync(f.fileno())
                sync_dir(generation / lane)
            with receipt.open("rb") as f:
                os.fsync(f.fileno())
            sync_dir(generation)
            generation.rename(published)
            sync_dir(root)
            return result
        except BaseException:
            # Partial generations remain hidden and private for inspection; never serve them.
            raise


def inbox(path: Path, lane: str) -> sqlite3.Connection:
    if lane not in ("general", "restricted"):
        raise ValueError("unknown inbox lane")
    private_root(path.parent)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("invalid inbox path")
    existing = path.exists()
    c = sqlite3.connect(path, timeout=5)
    try:
        if existing:
            # No schema DDL on existing databases. Compare the exact canonical schema.
            with closing(sqlite3.connect(":memory:")) as oracle:
                oracle.executescript(SCHEMA)
                sql = "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
                if (
                    c.execute("PRAGMA user_version").fetchone()[0] != 1
                    or c.execute(sql).fetchall() != oracle.execute(sql).fetchall()
                ):
                    raise ValueError("existing file is not canonical inbox")
        else:
            c.executescript(SCHEMA)
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA synchronous=FULL")
    except BaseException:
        c.close()
        raise
    try:
        c.execute("BEGIN IMMEDIATE")
        lanes = c.execute("SELECT lane FROM inbox_meta").fetchall()
        if not lanes:
            if c.execute("SELECT count(*) FROM inbox").fetchone()[0]:
                raise ValueError("unbound existing inbox")
            c.execute("INSERT INTO inbox_meta VALUES(?)", (lane,))
        elif lanes != [(lane,)]:
            raise ValueError("inbox lane mismatch")
        c.commit()
        path.chmod(0o600)
        return c
    except BaseException:
        c.close()
        raise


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
    if type(value) is not int or not 0 < value < 10**10:
        raise ValueError("invalid PR number")
    return value


def project_package(p: dict[str, Any], lane: str) -> dict[str, Any]:
    programme = p["programme"]
    owner = p["owner"]
    if (
        ROLES.get(programme) != owner
        or (lane == "general" and programme == "GEO")
        or (lane == "restricted" and programme not in ("GEO", "WHALE"))
    ):
        raise ValueError("invalid package route")
    out = {
        "programme": programme,
        "owner": owner,
        "obligation": token(p["obligation"]),
        "action": token(p["action"]),
    }
    if lane == "restricted":
        if (
            set(p) != {"obligation", "programme", "owner", "action", "authority"}
            or p["authority"] != "RESTRICTED_ROUTING_ONLY_NO_STAGE_RELEASE"
        ):
            raise ValueError("unexpected restricted payload")
        out["authority"] = p["authority"]
    else:
        # Retain the original package identity; retrieve complete authorized source
        # separately, never persist arbitrary free text in a cross-role message.
        out["work_package_id"] = hexsha(p["work_package_id"], 64)
        out["base"] = hexsha(p["base"])
        out["authority"] = "WORK_PACKAGE_NOT_WRITER_LEASE_OR_ACCEPTANCE"
        if p.get("parent_issue") is not None:
            out["parent_issue"] = prnum(p["parent_issue"])
    return out


def project_integration(p: dict[str, Any]) -> dict[str, Any]:
    if (
        p["owner"] != "Role C"
        or p["eligibility"] != "NOT_ESTABLISHED_BY_ROUTER"
        or type(p["draft"]) is not bool
    ):
        raise ValueError("invalid integration observation")
    return {
        "owner": "Role C",
        "pr": prnum(p["pr"]),
        "head": hexsha(p["head"]),
        "base": hexsha(p["base"]),
        "draft": p["draft"],
        "eligibility": "NOT_ESTABLISHED_BY_ROUTER",
        "action": "RECONCILE_EXISTING_PROTECTED_QUEUE",
    }


def publish(c: sqlite3.Connection, lane: str, queue: dict[str, Any]) -> int:
    """Persist exact observed packages; repeat imports are idempotent, never ACK."""
    if (
        lane not in ("general", "restricted")
        or queue["lane"] != lane
        or c.execute("SELECT lane FROM inbox_meta").fetchall() != [(lane,)]
    ):
        raise ValueError("lane mismatch")
    before = c.total_changes
    with c:
        for p in queue["packages"]:
            item = project_package(p, lane)
            body = {"authority": AUTHORITY, "lane": lane, "package": item}
            c.execute(
                "INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?)",
                (
                    digest(body),
                    item["owner"],
                    item["obligation"],
                    canonical(body),
                    utc(),
                ),
            )
        for p in queue.get("role_c_queue", []):
            if lane != "general":
                raise ValueError("restricted integration observation refused")
            item = project_integration(p)
            body = {"authority": AUTHORITY, "lane": lane, "package": item}
            c.execute(
                "INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?)",
                (digest(body), "Role C", str(item["pr"]), canonical(body), utc()),
            )
    return c.total_changes - before


def pending(c: sqlite3.Connection, recipient: str) -> list[dict[str, Any]]:
    return [
        {"id": r[0], "payload": json.loads(r[1])}
        for r in c.execute(
            "SELECT id,payload FROM inbox i WHERE recipient=? AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.message_id=i.id AND r.recipient=i.recipient) ORDER BY created,id",
            (recipient,),
        )
    ]


def ack(c: sqlite3.Connection, recipient: str, message_id: str) -> None:
    """Called only by the actual authorized recipient; local UID is not identity authentication."""
    with c:
        if (
            c.execute(
                "SELECT 1 FROM inbox WHERE id=? AND recipient=?",
                (message_id, recipient),
            ).fetchone()
            is None
        ):
            raise ValueError("recipient or message mismatch")
        c.execute(
            "INSERT OR IGNORE INTO receipts VALUES(?,?, 'ACK',?)",
            (message_id, recipient, utc()),
        )


def main() -> int:
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--history", type=Path, required=True)
    p.add_argument("--journal", type=Path, required=True)
    p.add_argument("--root", type=Path, required=True)
    a = p.parse_args()
    try:
        print(canonical(refresh(a.history, a.journal, a.root)))
        return 0
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error):
        print('{"status":"REFUSED","reason":"invalid or stale synchronization source"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
