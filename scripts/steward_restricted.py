"""Read the restricted tracker into the private register (#2670).

The collector reads public trackers only. This reader takes the restricted tracker's
comments straight from GitHub into the owner's register, and nowhere else. It gives no
verdict. No message here quotes a comment, so an error can be shown to anyone.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or not __package__:  # mypy names scripts/ modules by basename
    import steward_registry as registry
    import steward_semantic_ingest as ingest
else:
    from . import steward_registry as registry
    from . import steward_semantic_ingest as ingest

#: ``steward_persist.GitHub.request``: ``gh api`` arguments in, decoded JSON and headers out.
Request = Callable[[list[str]], tuple[Any, dict[str, str]]]
ORIGIN = "RESTRICTED_READ"
PAGE = 100  # arch01: GitHub REST API maximum per_page pagination size


class ReadError(ValueError):
    """The read was incomplete or not what was asked for; nothing was stored."""


def _count(request: Request, issue_path: str) -> int:
    issue, _ = request(["--method", "GET", issue_path])
    count = issue.get("comments") if isinstance(issue, dict) else None
    if type(count) is not int or count < 0:
        raise ReadError("GitHub gave no comment count for the restricted tracker")
    return count


def _comment(value: Any, tracker: int, issue_url: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("issue_url") != issue_url:
        raise ReadError("GitHub returned something other than a comment of the tracker")
    row = {
        "issue": tracker,
        "id": value.get("id"),
        "created": value.get("created_at"),
        "updated": value.get("updated_at"),
        "body": value.get("body"),
    }
    try:
        return ingest.payload(ingest.encode(row), tracker)
    except (TypeError, ValueError) as exc:
        raise ReadError(
            "GitHub returned a comment without a valid number, text or time"
        ) from exc


def read(request: Request, tracker: str) -> list[dict[str, Any]]:
    """Every comment of one restricted tracker, or an error.

    The number of comments must be the same before and after, and equal to what the pages
    held. A missing page would otherwise look like deleted comments.
    """
    if tracker not in registry.PRIVATE_TRACKERS:
        raise ReadError("this reader takes a restricted tracker only")
    path = f"repos/{registry.repository(tracker)}/issues/{tracker}"
    issue_url = f"https://api.github.com/{path}"
    count = _count(request, path)
    rows: dict[int, dict[str, Any]] = {}
    for page in range(1, (count + PAGE - 1) // PAGE + 1):
        values, _ = request(
            ["--method", "GET", f"{path}/comments?per_page={PAGE}&page={page}"]
        )
        if not isinstance(values, list):
            raise ReadError("GitHub returned something other than a page of comments")
        for value in values:
            row = _comment(value, int(tracker), issue_url)
            rows[row["id"]] = row
    if not len(rows) == count == _count(request, path):
        raise ReadError(
            f"the tracker has {count} comments and {len(rows)} were read; it changed "
            "during the read, or a page was incomplete. Run it again"
        )
    return [rows[ident] for ident in sorted(rows)]


def store(
    history: Path, tracker: str, rows: Sequence[dict[str, Any]]
) -> dict[str, int]:
    """Bring the register's copy of the tracker up to date, all of it or none.

    An edited comment gets a new version without a verdict. A comment that is no longer on
    GitHub stays in the register, but not as a current one. The caller holds the lock.
    """
    if tracker not in registry.PRIVATE_TRACKERS:
        raise ReadError("this reader takes a restricted tracker only")
    issue = int(tracker)
    with closing(sqlite3.connect(history, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        obligations = db.execute(
            "SELECT id,parent FROM obligations WHERE restricted=1 ORDER BY id"
        ).fetchall()
        known = db.execute(
            "SELECT id,updated FROM sources WHERE tracker=? AND current_version=1",
            (tracker,),
        ).fetchall()
        new = changed = 0
        for row in rows:
            new += ingest.save(db, issue, row, obligations, ORIGIN)
            changed += ingest.reconcile(db, issue, row["id"], "EDITED", row)
        gone = [old for old in known if int(old["id"]) not in {r["id"] for r in rows}]
        for old in gone:
            ingest.reconcile(
                db,
                issue,
                int(old["id"]),
                "DELETED_OR_HIDDEN",
                {"updated": old["updated"]},
            )
    return {
        "read": len(rows),
        "new versions": new,
        "changed": changed,
        "no longer on GitHub": len(gone),
    }
