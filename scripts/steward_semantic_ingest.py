"""Post-commit STEWARD source projection; no review, ACK or execution authority."""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or not __package__:  # mypy names scripts/ modules by basename
    import steward_volume as volume
else:
    from . import steward_volume as volume

CURSOR = "semantic_event_cursor_v1"
# Kept beside the cursor, not in it: an older release refuses unknown cursor fields.
VOLUME = "semantic_event_volume_uuid_v1"
CONTENT = {"CREATED", "EDITED", "DELETED_OR_HIDDEN"}
CONTROL = {"STARTED", "STOPPED", "MONITORING_GAP", "RECOVERED", "ANCHOR_MISSING"}


class ProjectionError(ValueError):
    """The projection cannot advance safely."""


def encode(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def identity(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_dev, info.st_ino]


def private_file(path: Path) -> None:
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        raise ProjectionError("canonical existing file required")
    for info in (path.stat(), path.parent.stat()):
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProjectionError("private owned state required")


def payload(raw: str, issue: int, ident: int | None = None) -> dict[str, Any]:
    row = json.loads(raw)
    if (
        not isinstance(row, dict)
        or type(row.get("issue")) is not int
        or row["issue"] != issue
        or type(row.get("id")) is not int
        or row["id"] < 1
        or (ident is not None and row["id"] != ident)
        or not isinstance(row.get("body"), str)
    ):
        raise ProjectionError("invalid source identity")
    for k in ("created", "updated"):
        dt.datetime.strptime(row[k], "%Y-%m-%dT%H:%M:%SZ")
    if row["created"] > row["updated"]:
        raise ProjectionError("invalid source timestamp order")
    return row


def anchor(j: sqlite3.Connection, seq: int) -> str | None:
    row = j.execute("SELECT * FROM events WHERE seq=?", (seq,)).fetchone()
    return None if row is None else digest(encode(list(row)))


def save(
    h: sqlite3.Connection,
    issue: int,
    row: dict[str, Any],
    obligations: Sequence[sqlite3.Row],
    origin: str = "STEWARD_EVENT",
) -> int:
    body, ident = row["body"], str(row["id"])
    sha = digest(body)
    prior = h.execute(
        "SELECT body FROM sources WHERE tracker=? AND id=? AND sha=?",
        (str(issue), ident, sha),
    ).fetchone()
    if prior is not None:
        if prior[0] != body:
            raise ProjectionError("existing source hash/body mismatch")
        return 0
    refs = {int(v) for v in re.findall(r"(?<!\w)#(\d{3,})(?!\d)", body)}
    candidates = []
    for ob in obligations:
        parent = json.loads(ob["parent"])
        if re.search(
            r"(?<![\w-])" + re.escape(ob["id"]) + r"(?![\w-])", body, re.I
        ) or (isinstance(parent, dict) and parent.get("number") in refs):
            candidates.append(ob["id"])
    # Flags and candidates are retrieval hints only, never dispositions.
    flags = [
        name
        for name, pat in {
            "hold": r"\b(?:WITHHOLD|HOLD|DO NOT MERGE|NOT_READY)\b",
            "owner": r"\bowner\b",
            "ack": r"\bACK\b",
            "closure": r"\b(?:closure|closed|landed|merged)\b",
        }.items()
        if re.search(pat, body, re.I)
    ]
    h.execute(
        "INSERT INTO sources(tracker,id,sha,created,updated,body,candidates,flags,origin,current_version) VALUES(?,?,?,?,?,?,?,?,?,0)",
        (
            str(issue),
            ident,
            sha,
            row["created"],
            row["updated"],
            body,
            encode(candidates),
            encode(flags),
            origin,
        ),
    )
    return 1


def reconcile(
    h: sqlite3.Connection, issue: int, ident: int, kind: str, row: dict[str, Any]
) -> int:
    key = (str(issue), str(ident))
    prior = h.execute(
        "SELECT sha,updated FROM sources WHERE tracker=? AND id=? AND current_version=1",
        key,
    ).fetchall()
    if len(prior) > 1 or (prior and prior[0]["updated"] > row["updated"]):
        raise ProjectionError("history current version conflict")
    target = None if kind == "DELETED_OR_HIDDEN" else digest(row["body"])
    changed = int((prior[0]["sha"] if prior else None) != target)
    if changed:
        h.execute("UPDATE sources SET current_version=0 WHERE tracker=? AND id=?", key)
    if target is not None:
        h.execute(
            "UPDATE sources SET current_version=1,created=?,updated=? WHERE tracker=? AND id=? AND sha=?",
            (row["created"], row["updated"], *key, target),
        )
    return changed


def project(
    journal: Path,
    history: Path,
    *,
    public_trackers: Sequence[int],
    restricted_tracker: int,
) -> dict[str, Any]:
    """Consume the committed delta under the canonical history lock.

    The caller invokes immediately after successful collection and on startup.
    Failure leaves the prior cursor intact; retry without changing raw health.
    """
    allowed = set(public_trackers)
    if (
        not allowed
        or len(allowed) != len(public_trackers)
        or restricted_tracker in allowed
        or any(
            type(i) is not int or i < 1 for i in (*public_trackers, restricted_tracker)
        )
    ):
        raise ProjectionError("invalid explicit public lineage")
    for p in (journal, history):
        private_file(p)
    if journal == history or identity(journal) == identity(history):
        raise ProjectionError("independent databases required")
    lock = history.parent / "historical-work.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ProjectionError("private history lock required")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal_id = identity(journal)
        journal_volume = volume.volume_uuid(journal)
        with (
            closing(
                sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True, timeout=3)
            ) as j,
            closing(
                sqlite3.connect(history.as_uri() + "?mode=rw", uri=True, timeout=3)
            ) as h,
        ):
            j.row_factory = h.row_factory = sqlite3.Row
            j.execute("PRAGMA query_only=ON")
            h.execute("PRAGMA foreign_keys=ON")
            h.execute("PRAGMA synchronous=FULL")
            j.execute("BEGIN")
            if any(c.execute("PRAGMA user_version").fetchone()[0] != 1 for c in (j, h)):
                raise ProjectionError("unsupported database schema")
            anchors = dict(j.execute("SELECT issue,count FROM anchors"))
            counts = dict(
                j.execute("SELECT issue,count(*) FROM comments GROUP BY issue")
            )
            if (
                set(anchors) != allowed
                or set(counts) - allowed
                or any(counts.get(i, 0) != n for i, n in anchors.items())
            ):
                raise ProjectionError("journal lineage or anchor census mismatch")
            tip = j.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
            with h:
                h.execute("BEGIN IMMEDIATE")
                rec = h.execute(
                    "SELECT value FROM meta WHERE key=?", (CURSOR,)
                ).fetchone()
                prior = json.loads(rec[0]) if rec is not None else None
                if rec is not None and (
                    not isinstance(prior, dict)
                    or set(prior)
                    != {
                        "identity",
                        "through",
                        "anchor",
                        "public_trackers",
                        "restricted_tracker",
                    }
                    or type(prior.get("through")) is not int
                    or not isinstance(prior.get("public_trackers"), list)
                ):
                    raise ProjectionError("invalid persisted projection cursor")
                after = prior["through"] if prior is not None else 0
                known = h.execute(
                    "SELECT value FROM meta WHERE key=?", (VOLUME,)
                ).fetchone()
                known_volume = None if known is None else known[0]
                if prior is not None and (
                    not volume.same_file(
                        prior["identity"], journal_id, known_volume, journal_volume
                    )
                    or not 0 <= after <= tip
                    or prior["restricted_tracker"] != restricted_tracker
                    or not set(prior["public_trackers"]) <= allowed
                    or anchor(j, after) != prior["anchor"]
                ):
                    raise ProjectionError("journal continuity or lineage mismatch")
                obligations = h.execute(
                    "SELECT id,parent FROM obligations WHERE restricted=0 ORDER BY id"
                ).fetchall()
                latest: dict[tuple[int, int], tuple[str, dict[str, Any]]] = {}
                observed = added = 0
                for e in j.execute(
                    "SELECT * FROM events WHERE seq>? ORDER BY seq", (after,)
                ):
                    issue, kind = e["issue"], e["kind"]
                    if kind in CONTROL:
                        if issue is not None and issue not in allowed:
                            raise ProjectionError("unregistered journal event")
                        continue
                    if kind not in CONTENT or issue not in allowed:
                        raise ProjectionError("unregistered journal event")
                    row = payload(e["payload"], issue)
                    added += save(h, issue, row, obligations)
                    observed += 1
                    latest[(issue, row["id"])] = (kind, row)
                changed = 0
                for (issue, ident), (kind, row) in latest.items():
                    actual = j.execute(
                        "SELECT payload FROM comments WHERE issue=? AND id=?",
                        (issue, ident),
                    ).fetchone()
                    if kind == "DELETED_OR_HIDDEN":
                        if actual is not None:
                            raise ProjectionError("deletion/current source conflict")
                    elif actual is None or payload(actual[0], issue, ident) != row:
                        raise ProjectionError("latest event/current source conflict")
                    changed += reconcile(h, issue, ident, kind, row)
                current: dict[tuple[int, int], tuple[str, str]] = {}
                for row in h.execute(
                    "SELECT tracker,id,sha,body FROM sources WHERE current_version=1 AND tracker<>?",
                    (str(restricted_tracker),),
                ):
                    key = (int(row["tracker"]), int(row["id"]))
                    if key in current or key[0] not in allowed:
                        raise ProjectionError(
                            "history lineage/current version conflict"
                        )
                    current[key] = (row["sha"], row["body"])
                visible = 0
                for raw in j.execute("SELECT issue,id,payload FROM comments"):
                    row = payload(raw["payload"], raw["issue"], raw["id"])
                    if current.get((raw["issue"], raw["id"])) != (
                        digest(row["body"]),
                        row["body"],
                    ):
                        raise ProjectionError("visible journal source not projected")
                    visible += 1
                if identity(journal) != journal_id:
                    raise ProjectionError("journal replaced during projection")
                cursor = {
                    "identity": journal_id,
                    "through": tip,
                    "anchor": anchor(j, tip),
                    "public_trackers": sorted(allowed),
                    "restricted_tracker": restricted_tracker,
                }
                if prior != cursor:
                    h.execute(
                        "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (CURSOR, encode(cursor)),
                    )
                if journal_volume is not None and journal_volume != known_volume:
                    h.execute(
                        "INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                        (VOLUME, journal_volume),
                    )
                pending = dict(
                    h.execute(
                        "SELECT s.tracker,count(*) FROM sources s LEFT JOIN dispositions d USING(tracker,id,sha) WHERE s.current_version=1 AND s.tracker<>? AND d.id IS NULL GROUP BY s.tracker",
                        (str(restricted_tracker),),
                    )
                )
            return {
                "status": "PROJECTED_SOURCE_ONLY",
                "through": tip,
                "comment_events": observed,
                "new_source_versions": added,
                "current_changed": changed,
                "visible_exact": visible,
                "pending_current": pending,
                "semantic_review_certified": False,
                "role_acknowledged": False,
            }


def post_commit(
    journal: Path,
    history: Path,
    *,
    public_trackers: Sequence[int],
    restricted_tracker: int,
    refresh_general: Callable[[], None],
) -> dict[str, Any]:
    """Collector-facing hook: commit source delta, then refresh general search.

    The supplied trusted callback must raise unless its general registry
    refresh and verification succeeded. Retry even on a no-op replay if
    refresh failed after the source cursor was durably committed.
    """
    result = project(
        journal,
        history,
        public_trackers=public_trackers,
        restricted_tracker=restricted_tracker,
    )
    refresh_general()
    return result | {"general_registry_refreshed": True}


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--journal", type=Path, required=True)
    p.add_argument("--history", type=Path, required=True)
    p.add_argument("--public-tracker", type=int, action="append", required=True)
    p.add_argument("--restricted-tracker", type=int, required=True)
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        result = project(
            a.journal,
            a.history,
            public_trackers=a.public_tracker,
            restricted_tracker=a.restricted_tracker,
        )
    except BlockingIOError:
        print(encode({"status": "BUSY_RETRY"}))
        return 75
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        print(encode({"status": "PROJECTION_REFUSED"}))
        return 2
    print(encode(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
