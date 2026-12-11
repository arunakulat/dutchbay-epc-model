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
    j.executescript("""CREATE TABLE health(last_success,gap,stopped);
    CREATE TABLE events(seq,kind,issue,payload);
    CREATE TABLE comments(issue,id,payload);""")
    j.execute("INSERT INTO health VALUES(?,NULL,0)", (time.time(),))
    old = {"issue": 1353, "id": 1, "body": "old", "created": "a", "updated": "a"}
    new = {**old, "body": "new", "updated": "b"}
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
            }
        ],
        "role_c_queue": [
            {
                "owner": "Role C",
                "pr": 5,
                "head": "a" * 40,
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
