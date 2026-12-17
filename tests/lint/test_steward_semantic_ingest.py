"""Real SQLite transactions on synthetic public/restricted source fixtures."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_semantic_ingest as s
from scripts.steward_persist import SCHEMA


def fixture(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path.resolve()
    root.chmod(0o700)
    journal, history = root / "events.sqlite3", root / "historical-work.sqlite3"
    with sqlite3.connect(journal) as j:
        j.executescript(SCHEMA + "\nPRAGMA user_version=1;")
        for i in (10, 11):
            j.execute("INSERT INTO anchors VALUES(?,0,NULL,NULL)", (i,))
    template = (
        Path(__file__).resolve().parents[2]
        / "scripts/camp_runtime/templates/camp_history_work.py.txt"
    )
    schema = re.search(r'SCHEMA = """(.*?)"""', template.read_text(), re.S)
    assert schema is not None
    with sqlite3.connect(history) as h:
        h.executescript(schema[1])
        h.execute(
            "INSERT INTO obligations VALUES(?,?,?,?,?,?,?,?,?)",
            ("PUBLIC-01", "FIXTURE", 1, 0, "Public", '{"number":123}', None, 0, None),
        )
        h.execute(
            "INSERT INTO obligations VALUES(?,?,?,?,?,?,?,?,?)",
            ("PRIVATE-01", "FIXTURE", 1, 1, "Restricted", "null", None, 0, None),
        )
        body = "private fixture"
        h.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,1)",
            (
                "84",
                "1",
                s.digest(body),
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                body,
                "[]",
                "[]",
                "FIXTURE",
            ),
        )
        h.execute(
            "INSERT INTO dispositions VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "84",
                "1",
                s.digest(body),
                "fixture",
                "REVIEWED_OPEN",
                "[]",
                "Private fixture disposition",
                "[]",
                "Retain",
            ),
        )
    journal.chmod(0o600)
    history.chmod(0o600)
    return journal, history


def emit(
    journal: Path, issue: int, ident: int, body: str, seconds: int, kind: str
) -> int:
    row = {
        "issue": issue,
        "id": ident,
        "body": body,
        "created": "2026-01-01T00:00:00Z",
        "updated": f"2026-01-01T00:00:{seconds:02d}Z",
    }
    with sqlite3.connect(journal) as j:
        cur = j.execute(
            "INSERT INTO events(kind,issue,observed,payload) VALUES(?,?,?,?)",
            (kind, issue, seconds, json.dumps(row)),
        )
        if kind == "DELETED_OR_HIDDEN":
            j.execute("DELETE FROM comments WHERE issue=? AND id=?", (issue, ident))
        else:
            j.execute(
                "INSERT INTO comments VALUES(?,?,?) ON CONFLICT(issue,id) DO UPDATE SET payload=excluded.payload",
                (issue, ident, json.dumps(row)),
            )
        j.execute(
            "UPDATE anchors SET count=(SELECT count(*) FROM comments WHERE issue=?) WHERE issue=?",
            (issue, issue),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid


def project(
    journal: Path, history: Path, public: tuple[int, ...] = (10, 11)
) -> dict[str, Any]:
    return s.project(journal, history, public_trackers=public, restricted_tracker=84)


def rows(db: Path, query: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(db) as c:
        return c.execute(query).fetchall()


def test_observation_replay_and_independent_semantics(tmp_path: Path) -> None:
    j, h = fixture(tmp_path)
    first = emit(j, 10, 1, "HOLD #123 PRIVATE-01", 1, "CREATED")
    assert project(j, h)["through"] == first
    assert project(j, h)["new_source_versions"] == 0
    assert rows(h, "SELECT candidates,flags FROM sources WHERE tracker='10'") == [
        ('["PUBLIC-01"]', '["hold"]')
    ]
    with sqlite3.connect(h) as c:
        c.execute(
            "INSERT INTO dispositions VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "10",
                "1",
                s.digest("HOLD #123 PRIVATE-01"),
                "fixture",
                "REVIEWED_OPEN",
                "[]",
                "Source reviewed by actual reviewer",
                "[]",
                "Retain",
            ),
        )
    old = rows(h, "SELECT * FROM dispositions ORDER BY tracker")
    emit(j, 10, 1, "intermediate edit", 2, "EDITED")
    latest = emit(j, 10, 1, "latest edit", 3, "EDITED")
    result = project(j, h)
    assert result["through"] == latest and result["new_source_versions"] == 2
    assert result["pending_current"] == {"10": 1}
    assert rows(
        h,
        "SELECT body,current_version FROM sources WHERE tracker='10' ORDER BY created,updated",
    ) == [("HOLD #123 PRIVATE-01", 0), ("intermediate edit", 0), ("latest edit", 1)]
    assert rows(h, "SELECT * FROM dispositions ORDER BY tracker") == old
    emit(j, 10, 1, "latest edit", 3, "DELETED_OR_HIDDEN")
    assert project(j, h)["pending_current"] == {}
    assert rows(h, "SELECT count(*) FROM sources WHERE tracker='10'") == [(3,)]
    assert rows(h, "SELECT sum(current_version) FROM sources WHERE tracker='10'") == [
        (0,)
    ]
    assert rows(j, "SELECT * FROM acknowledgements") == []
    assert rows(h, "SELECT * FROM dispositions ORDER BY tracker") == old


def test_successor_and_lock_retry(tmp_path: Path) -> None:
    j, h = fixture(tmp_path)
    first = emit(j, 10, 1, "initial", 1, "CREATED")
    assert project(j, h)["through"] == first
    with sqlite3.connect(j) as c:
        c.execute("INSERT INTO anchors VALUES(12,0,NULL,NULL)")
    end = emit(j, 12, 2, "successor", 2, "CREATED")
    with pytest.raises(s.ProjectionError):
        project(j, h)
    lock = h.parent / "historical-work.lock"
    with lock.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            project(j, h, (10, 11, 12))
    assert project(j, h, (10, 11, 12))["through"] == end
    assert project(j, h, (10, 11, 12))["new_source_versions"] == 0


@pytest.mark.parametrize(
    "fault", ["restricted", "unknown", "identity", "census", "anchor"]
)
def test_failure_rolls_back_source_and_cursor(tmp_path: Path, fault: str) -> None:
    j, h = fixture(tmp_path)
    first = emit(j, 10, 1, "initial", 1, "CREATED")
    assert project(j, h)["through"] == first
    before = (
        rows(h, "SELECT * FROM sources ORDER BY tracker,id,sha"),
        rows(h, "SELECT * FROM meta"),
    )
    emit(j, 11, 2, "valid event before failure", 2, "CREATED")
    with sqlite3.connect(j) as c:
        if fault in {"restricted", "unknown"}:
            c.execute(
                "INSERT INTO events(kind,issue,observed,payload) VALUES('CREATED',?,3,'{}')",
                (84 if fault == "restricted" else 99,),
            )
        elif fault == "identity":
            c.execute(
                "INSERT INTO events(kind,issue,observed,payload) VALUES('EDITED',11,3,?)",
                (json.dumps({"issue": 10, "id": 2, "body": "bad"}),),
            )
        elif fault == "census":
            c.execute("UPDATE anchors SET count=9 WHERE issue=11")
        else:
            c.execute("UPDATE events SET payload='{}' WHERE seq=?", (first,))
    with pytest.raises(s.ProjectionError):
        project(j, h)
    assert (
        rows(h, "SELECT * FROM sources ORDER BY tracker,id,sha"),
        rows(h, "SELECT * FROM meta"),
    ) == before


def test_replaced_journal_refused(tmp_path: Path) -> None:
    j, h = fixture(tmp_path)
    emit(j, 10, 1, "initial", 1, "CREATED")
    project(j, h)
    backup = j.with_name("replacement.sqlite3")
    with sqlite3.connect(j) as src, sqlite3.connect(backup) as dst:
        src.backup(dst)
    backup.chmod(0o600)
    os.replace(backup, j)
    with pytest.raises(s.ProjectionError, match="continuity"):
        project(j, h)


def test_post_commit_refresh_failure_retries_even_without_delta(tmp_path: Path) -> None:
    j, h = fixture(tmp_path)
    seq = emit(j, 10, 1, "event at commit", 1, "CREATED")
    calls: list[int] = []

    def refresh() -> None:
        calls.append(1)
        assert rows(h, "SELECT count(*) FROM sources WHERE tracker='10'") == [(1,)]
        if len(calls) == 1:
            raise OSError("synthetic registry write failure")

    with pytest.raises(OSError):
        s.post_commit(
            j,
            h,
            public_trackers=(10, 11),
            restricted_tracker=84,
            refresh_general=refresh,
        )
    result = s.post_commit(
        j, h, public_trackers=(10, 11), restricted_tracker=84, refresh_general=refresh
    )
    assert result["through"] == seq and result["new_source_versions"] == 0
    assert result["general_registry_refreshed"] is True and len(calls) == 2


def test_corrupted_cursor_no_implicit_reset(tmp_path: Path) -> None:
    j, h = fixture(tmp_path)
    emit(j, 10, 1, "event", 1, "CREATED")
    project(j, h)
    with sqlite3.connect(h) as c:
        c.execute("UPDATE meta SET value='{}' WHERE key=?", (s.CURSOR,))
    with pytest.raises(s.ProjectionError, match="persisted projection cursor"):
        project(j, h)
