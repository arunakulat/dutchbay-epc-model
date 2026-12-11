"""Synthetic connected-refresh and inbox semantics."""

import json
import sqlite3
import time
from contextlib import closing

import pytest

from scripts import steward_ops_connect as s


def databases(tmp_path):
    h = sqlite3.connect(tmp_path / "history")
    h.executescript("""PRAGMA user_version=1;
    CREATE TABLE sources(tracker,id,sha,created,updated,body,candidates,flags,origin,current_version,PRIMARY KEY(tracker,id,sha));
    """)
    j = sqlite3.connect(tmp_path / "journal")
    j.executescript(
        """PRAGMA user_version=1; CREATE TABLE anchors(issue,count); INSERT INTO anchors VALUES(1353,1),(1713,0),(1714,0); CREATE TABLE health(last_success,gap,stopped);
    CREATE TABLE events(seq,kind,issue,payload);
    CREATE TABLE comments(issue,id,payload);"""
    )
    j.execute("INSERT INTO health VALUES(?,NULL,0)", (time.time(),))
    old = {
        "issue": 1353,
        "id": 1,
        "body": "old",
        "created": "2026-12-01T00:00:00Z",
        "updated": "2026-12-01T00:00:00Z",
    }
    new = {**old, "body": "new", "updated": "2026-12-02T00:00:00Z"}
    j.executemany(
        "INSERT INTO events VALUES(?,?,?,?)",
        [(1, "CREATED", 1353, json.dumps(old)), (2, "EDITED", 1353, json.dumps(new))],
    )
    j.execute("INSERT INTO comments VALUES(1353,1,?)", (json.dumps(new),))
    j.commit()
    return h, j


def test_ingest_versions_idempotent(tmp_path):
    h, j = databases(tmp_path)
    with closing(h), closing(j):
        assert s.ingest(h, j)["new_versions"] == 2
        assert h.execute(
            "SELECT body,current_version FROM sources ORDER BY body"
        ).fetchall() == [("new", 1), ("old", 0)]
        assert s.ingest(h, j)["new_versions"] == 0


def test_stale_and_bad_source(tmp_path):
    h, j = databases(tmp_path)
    with closing(h), closing(j):
        j.execute("UPDATE health SET last_success=0")
        with pytest.raises(ValueError, match="fresh"):
            s.ingest(h, j)
        j.execute("UPDATE health SET last_success=?", (time.time(),))
        j.execute("UPDATE comments SET id=2")
        with pytest.raises(ValueError, match="key"):
            s.ingest(h, j)
        assert h.execute("SELECT count(*) FROM sources").fetchone()[0] == 0


def queue():
    return {
        "lane": "general",
        "packages": [
            {
                "programme": "ANN",
                "owner": "Role A",
                "obligation": "A1",
                "action": "investigate",
                "base": "a" * 40,
                "work_package_id": "b" * 64,
            }
        ],
        "role_c_queue": [
            {
                "owner": "Role C",
                "pr": 5,
                "head": "a" * 40,
                "base": "a" * 40,
                "draft": True,
                "eligibility": "NOT_ESTABLISHED_BY_ROUTER",
            }
        ],
    }


def test_inbox_receipts_idempotent_and_recipient_bound(tmp_path):
    tmp_path.chmod(0o700)
    p = tmp_path / "inbox.sqlite3"
    with closing(s.inbox(p, "general")) as c:
        assert s.publish(c, "general", queue()) == 2
        assert s.publish(c, "general", queue()) == 0
        m = s.pending(c, "Role A")[0]["id"]
        with pytest.raises(ValueError):
            s.ack(c, "Role B", m)
        assert len(s.pending(c, "Role A")) == 1
        s.ack(c, "Role A", m)
        s.ack(c, "Role A", m)
    with closing(s.inbox(p, "general")) as c:
        assert not s.pending(c, "Role A") and len(s.pending(c, "Role C")) == 1
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 1


def test_boundary_transaction_rollback(tmp_path):
    tmp_path.chmod(0o700)
    with closing(s.inbox(tmp_path / "inbox.sqlite3", "general")) as c:
        q = queue()
        q["packages"].append(
            {
                "programme": "GEO",
                "owner": "Geo Workspace Verification -03",
                "obligation": "G1",
            }
        )
        with pytest.raises(ValueError):
            s.publish(c, "general", q)
        assert c.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0


def test_inbox_lane_binding(tmp_path):
    tmp_path.chmod(0o700)
    p = tmp_path / "inbox.sqlite3"
    with closing(s.inbox(p, "general")) as c:
        assert s.publish(c, "general", queue()) == 2
        with pytest.raises(ValueError, match="lane"):
            s.publish(c, "restricted", {"lane": "restricted", "packages": []})
    with pytest.raises(ValueError, match="lane"):
        s.inbox(p, "restricted")


def test_absent_current_demoted_and_history_preserved(tmp_path):
    h, j = databases(tmp_path)
    with closing(h), closing(j):
        s.ingest(h, j)
        h.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,1)",
            (
                "1353",
                "2",
                "x",
                "2026-12-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
                "historic",
                "[]",
                "[]",
                "test",
            ),
        )
        h.commit()
        assert s.ingest(h, j)["absent_current_demoted_not_deletion_claim"] == 1
        assert h.execute(
            "SELECT current_version FROM sources WHERE id='2'"
        ).fetchone() == (0,)


def test_anchor_mismatch_refused(tmp_path):
    h, j = databases(tmp_path)
    with closing(h), closing(j):
        j.execute("UPDATE anchors SET count=99 WHERE issue=1353")
        with pytest.raises(ValueError, match="anchor"):
            s.ingest(h, j)


def test_non_inbox_untouched(tmp_path):
    tmp_path.chmod(0o700)
    p = tmp_path / "not-inbox.sqlite3"
    with closing(sqlite3.connect(p)) as c:
        c.execute("CREATE TABLE precious(x)")
        c.commit()
    old = p.read_bytes()
    with pytest.raises(ValueError, match="canonical inbox"):
        s.inbox(p, "general")
    assert p.read_bytes() == old


def test_projection_drops_arbitrary_payload(tmp_path):
    tmp_path.chmod(0o700)
    q = queue()
    q["packages"][0]["candidate_criteria"] = [{"text": "private sentinel"}]
    with closing(s.inbox(tmp_path / "inbox.sqlite3", "general")) as c:
        assert s.publish(c, "general", q) == 2
        assert "private sentinel" not in json.dumps(s.pending(c, "Role A"))
        q["packages"][0]["action"] = "malformed secret text"
        with pytest.raises(ValueError):
            s.publish(c, "general", q)
        assert c.execute("SELECT count(*) FROM inbox").fetchone()[0] == 2
