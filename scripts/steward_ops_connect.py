"""Connected read-only evidence refresh and local pilot inbox; no workflow authority."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import steward_registry as registry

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


def snapshot(source: Path, target: Path) -> None:
    with closing(registry.ro(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst, pages=256, sleep=0.05)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("source snapshot corrupt")


def ingest(history: sqlite3.Connection, journal: sqlite3.Connection) -> dict[str, Any]:
    """Extend only a disposable history copy; new versions have no inferred disposition."""
    journal.row_factory = sqlite3.Row
    health = journal.execute("SELECT * FROM health").fetchone()
    if (
        health is None
        or health["gap"]
        or health["stopped"]
        or not 0 <= time.time() - health["last_success"] <= 180
    ):
        raise ValueError("journal not fresh")
    tip = journal.execute("SELECT max(seq) FROM events").fetchone()[0]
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
                "SELECT sha,updated FROM sources WHERE tracker=? AND id=? AND current_version=1",
                (tr, i),
            ).fetchall()
            if len(prior) > 1 or any(
                y[1] > x["updated"] or (y[1] == x["updated"] and y[0] != h)
                for y in prior
            ):
                raise ValueError("ambiguous source chronology")
            history.execute(
                "UPDATE sources SET current_version=(sha=?) WHERE tracker=? AND id=?",
                (h, tr, i),
            )
            # Same-body edits have one hash identity in the existing history schema.
            history.execute(
                "UPDATE sources SET updated=? WHERE tracker=? AND id=? AND sha=? AND updated<?",
                (x["updated"], tr, i, h, x["updated"]),
            )

    with history:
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
        with closing(sqlite3.connect(hs)) as h, closing(registry.ro(js)) as j:
            result = ingest(h, j)
        # Publish both lanes only after both are fully verified. No mixed source copy retained.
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
            result.update(authority=AUTHORITY, observed_utc=utc())
            (generation / "receipt.json").write_text(canonical(result))
            published = root / generation.name.removeprefix(".")
            generation.rename(published)
            result["generation"] = published.name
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
    c = sqlite3.connect(path, timeout=5)
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA synchronous=FULL")
    if c.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
        c.close()
        raise ValueError("unknown inbox schema")
    c.executescript(SCHEMA)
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
            programme = p["programme"]
            recipient = p["owner"]
            if (
                ROLES.get(programme) != recipient
                or (lane == "general" and programme == "GEO")
                or (lane == "restricted" and programme not in ("GEO", "WHALE"))
            ):
                raise ValueError("invalid package route")
            # Restricted router deliberately emits only minimal routing metadata.
            if lane == "restricted" and set(p) != {
                "obligation",
                "programme",
                "owner",
                "action",
                "authority",
            }:
                raise ValueError("unexpected restricted payload")
            body = {"authority": AUTHORITY, "lane": lane, "package": p}
            c.execute(
                "INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?)",
                (digest(body), recipient, p["obligation"], canonical(body), utc()),
            )
        for p in queue.get("role_c_queue", []):
            if (
                lane != "general"
                or p["owner"] != "Role C"
                or p["eligibility"] != "NOT_ESTABLISHED_BY_ROUTER"
            ):
                raise ValueError("invalid integration observation")
            body = {"authority": AUTHORITY, "lane": lane, "package": p}
            c.execute(
                "INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?)",
                (digest(body), "Role C", str(p["pr"]), canonical(body), utc()),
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
