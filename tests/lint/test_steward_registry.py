"""Synthetic-only tests for the derived registry."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from scripts import steward_registry as reg


@pytest.fixture
def sources(tmp_path):
    p = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(p)) as c:
        c.executescript("""
        PRAGMA user_version=1;
        CREATE TABLE sources(tracker TEXT,id TEXT,sha TEXT,created TEXT,updated TEXT,body TEXT,
          candidates TEXT,flags TEXT,origin TEXT,current_version INTEGER,PRIMARY KEY(tracker,id,sha));
        CREATE TABLE dispositions(tracker TEXT,id TEXT,sha TEXT,state TEXT,scopes TEXT,reason TEXT,
          PRIMARY KEY(tracker,id,sha));
        CREATE TABLE obligations(id TEXT,programme TEXT,wave INTEGER,restricted INTEGER,name TEXT,
          registered_status TEXT,refreshed TEXT);
        INSERT INTO obligations VALUES('W1','WHALE',1,0,'General task','OPEN','t');
        INSERT INTO obligations VALUES('G1','GEO',1,1,'Restricted task','WITHHOLD','t');
        """)
        for tr, i, body, current, scopes in (
            ("1353", "1", "old evidence token", 0, ["W1"]),
            ("1353", "1", "new evidence token", 1, ["W1", "G1"]),
            ("1714", "2", "general acknowledgement", 1, ["W1"]),
            ("84", "3", "restricted unique sentinel", 1, ["G1", "W1"]),
        ):
            c.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    tr,
                    i,
                    reg.sha(body),
                    "t",
                    "t",
                    body,
                    json.dumps(scopes),
                    "[]",
                    "fixture",
                    current,
                ),
            )
        c.execute(
            "INSERT INTO dispositions VALUES(?,?,?,?,?,?)",
            (
                "1353",
                "1",
                reg.sha("new evidence token"),
                "REVIEWED_OPEN",
                '["W1"]',
                "restricted rationale sentinel",
            ),
        )
        c.commit()
    return p


def target(tmp_path, lane):
    d = tmp_path / lane
    d.mkdir(mode=0o700, exist_ok=True)
    d.chmod(0o700)
    return d / "registry.sqlite3"


def test_build_exact_versions_and_current_search(tmp_path, sources):
    p = target(tmp_path, "general")
    m = reg.build(sources, p, "general")
    assert m["source_count"] == 3
    assert len(reg.query(p, "general", "evidence")["rows"]) == 1
    assert len(reg.query(p, "general", "evidence", history=True)["rows"]) == 2
    assert (
        reg.exact(p, "general", "1353", "1", reg.sha("old evidence token"))[
            "current_version"
        ]
        == 0
    )


def test_separate_boundaries_and_links(tmp_path, sources):
    pub, priv = target(tmp_path, "general"), target(tmp_path, "restricted")
    reg.build(sources, pub, "general")
    reg.build(sources, priv, "restricted")
    assert not reg.query(pub, "general", "sentinel", history=True)["rows"]
    assert len(reg.query(priv, "restricted", "sentinel")["rows"]) == 1
    assert b"restricted unique sentinel" not in pub.read_bytes()
    assert b"restricted rationale sentinel" not in pub.read_bytes()
    assert b"Restricted task" not in pub.read_bytes()
    assert b"General task" not in priv.read_bytes()
    x = reg.exact(pub, "general", "1353", "1", reg.sha("new evidence token"))
    assert x["scope_links"] == [
        {"obligation_id": "W1", "relation": "CANDIDATE"},
        {"obligation_id": "W1", "relation": "RECORDED_DISPOSITION"},
    ]
    with pytest.raises(ValueError):
        reg.exact(pub, "general", "84", "3", reg.sha("restricted unique sentinel"))
    with pytest.raises(ValueError):
        reg.query(priv, "general", "sentinel")


def test_logical_rebuild_and_source_unchanged(tmp_path, sources):
    p = target(tmp_path, "general")
    before = sources.read_bytes()
    a = reg.build(sources, p, "general")
    b = reg.build(sources, p, "general")
    assert a["logical_sha256"] == b["logical_sha256"]
    assert sources.read_bytes() == before


def test_failed_rebuild_preserves_previous(tmp_path, sources):
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    before = p.read_bytes()
    with closing(sqlite3.connect(sources)) as c:
        c.execute("UPDATE sources SET body='corrupted' WHERE tracker='1353'")
        c.commit()
    with pytest.raises(ValueError, match="source body hash"):
        reg.build(sources, p, "general")
    assert p.read_bytes() == before


def test_unknown_source_boundary_refused(tmp_path, sources):
    with closing(sqlite3.connect(sources)) as c:
        c.execute("UPDATE sources SET tracker='999' WHERE tracker='84'")
        c.commit()
    with pytest.raises(ValueError, match="unknown source boundary"):
        reg.build(sources, target(tmp_path, "general"), "general")


def test_dest_refuses_alias_and_wrong_lane(tmp_path, sources):
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    with pytest.raises(ValueError):
        reg.build(sources, p, "restricted")
    alias = p.parent / "alias.sqlite3"
    alias.hardlink_to(sources)
    with pytest.raises(ValueError):
        reg.build(sources, alias, "general")
    with pytest.raises(ValueError):
        reg.build(sources, sources, "general")


def test_query_limits_and_exact_hash(tmp_path, sources):
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    with pytest.raises(ValueError):
        reg.query(p, "general", "evidence", 101)
    with pytest.raises(ValueError):
        reg.exact(p, "general", "1353", "1", "wrong")


def test_unowned_destination_refused(tmp_path, sources):
    d = tmp_path / "shared"
    d.mkdir()
    d.chmod(0o755)
    with pytest.raises(ValueError, match="owner-only"):
        reg.build(sources, d / "registry.sqlite3", "general")


def test_fts_integrity_and_metadata(tmp_path, sources):
    p = target(tmp_path, "general")
    m = reg.build(sources, p, "general")
    with closing(reg.ro(p)) as c:
        assert reg.verify(c, "general") == m
    assert m["authority"] == "DERIVED_SNAPSHOT_NOT_ACCEPTANCE"
    assert m["omitted_non_obligation_links"] == 1


def test_rebuild_after_source_edit(tmp_path, sources):
    p = target(tmp_path, "general")
    m = reg.build(sources, p, "general")
    with closing(sqlite3.connect(sources)) as c:
        c.execute("UPDATE sources SET current_version=0 WHERE tracker='1353'")
        c.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                "1353",
                "1",
                reg.sha("third version"),
                "t",
                "t2",
                "third version",
                "[]",
                "[]",
                "fixture",
                1,
            ),
        )
        c.commit()
    n = reg.build(sources, p, "general")
    assert n["source_count"] == 4 and n["logical_sha256"] != m["logical_sha256"]
    assert not reg.query(p, "general", "evidence")["rows"]
    assert len(reg.query(p, "general", "third")["rows"]) == 1


def test_imported_state_preserved(tmp_path, sources):
    with closing(sqlite3.connect(sources)) as c:
        c.execute("UPDATE dispositions SET state='IMPORTED_LEDGER_DISPOSITION'")
        c.commit()
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    assert (
        reg.exact(p, "general", "1353", "1", reg.sha("new evidence token"))[
            "disposition"
        ]
        == "IMPORTED_LEDGER_DISPOSITION"
    )


def test_verify_rejects_fts_content_divergence(tmp_path, sources):
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    with closing(sqlite3.connect(p)) as c:
        c.execute("INSERT INTO evidence_fts(evidence_fts) VALUES('delete-all')")
        c.commit()
    with closing(reg.ro(p)) as c, pytest.raises(sqlite3.DatabaseError):
        reg.verify(c, "general")


def test_busy_rebuild_preserves_snapshot(tmp_path, sources):
    import fcntl

    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    before = p.read_bytes()
    with (p.parent / ("." + p.name + ".lock")).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="busy"):
            reg.build(sources, p, "general")
    assert p.read_bytes() == before


def test_snapshot_provenance_even_empty(tmp_path, sources):
    p = target(tmp_path, "general")
    m = reg.build(sources, p, "general")
    result = reg.query(p, "general", "notfound")
    assert result["rows"] == []
    assert result["snapshot"] == m
    assert len(m["source_lane_sha256"]) == 64
    assert (
        reg.exact(p, "general", "1353", "1", reg.sha("new evidence token"))["snapshot"]
        == m
    )


def test_malformed_scope_and_duplicate_current_refused(tmp_path, sources):
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    before = p.read_bytes()
    with closing(sqlite3.connect(sources)) as c:
        c.execute("UPDATE sources SET candidates=NULL WHERE tracker='1353'")
        c.commit()
    with pytest.raises(ValueError):
        reg.build(sources, p, "general")
    with closing(sqlite3.connect(sources)) as c:
        c.execute(
            "UPDATE sources SET candidates='[]',current_version=1 WHERE tracker='1353'"
        )
        c.commit()
    with pytest.raises(sqlite3.IntegrityError):
        reg.build(sources, p, "general")
    assert p.read_bytes() == before


def test_reject_git_destination_and_corrupt_metadata(tmp_path, sources):
    d = tmp_path / "checkout"
    d.mkdir(mode=0o700)
    (d / ".git").mkdir()
    with pytest.raises(ValueError, match="Git worktree"):
        reg.build(sources, d / "registry.sqlite3", "general")
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    with closing(sqlite3.connect(p)) as c:
        c.execute("UPDATE metadata SET value=? WHERE key='authority'", ('"ACCEPT"',))
        c.commit()
    with pytest.raises(ValueError, match="metadata digest"):
        reg.query(p, "general", "evidence")


def test_readonly_full_verify_does_not_change_bytes(tmp_path, sources):
    p = target(tmp_path, "general")
    reg.build(sources, p, "general")
    before = p.read_bytes()
    with closing(reg.ro(p)) as c:
        assert reg.verify(c, "general")["source_count"] == 3
    assert p.read_bytes() == before


def test_cli_malformed_source_refused_without_traceback(tmp_path, sources):
    p = target(tmp_path, "general")
    with closing(sqlite3.connect(sources)) as c:
        c.execute("UPDATE sources SET body=NULL WHERE tracker='1353'")
        c.commit()

    # The CLI deliberately sets a restrictive process-wide umask. Exercise its
    # actual entry point in a child, never change the pytest process's mask.
    previous = os.umask(0o022)
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.steward_registry",
                "--lane",
                "general",
                "--db",
                str(p),
                "build",
                "--source",
                str(sources),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(previous)
    assert result.returncode == 1
    assert json.loads(result.stdout)["status"] == "REFUSED"
    assert not result.stderr and str(sources) not in result.stdout
