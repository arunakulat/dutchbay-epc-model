"""Synthetic controls for the connected STEWARD pilot and landed interfaces."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime

import pytest

from scripts import steward_delivery as router
from scripts import steward_ops_connect as s
from scripts import steward_persist as producer
from scripts import steward_registry as registry

# Match the landed registry test's source layout. The producer of the historical
# store is external to this contract, so the test pins its synthetic schema.
HISTORY = """
PRAGMA user_version=1;
CREATE TABLE sources(tracker TEXT,id TEXT,sha TEXT,created TEXT,updated TEXT,body TEXT,
 candidates TEXT,flags TEXT,origin TEXT,current_version INTEGER,PRIMARY KEY(tracker,id,sha));
CREATE TABLE dispositions(tracker TEXT,id TEXT,sha TEXT,state TEXT,scopes TEXT,reason TEXT,
 PRIMARY KEY(tracker,id,sha));
CREATE TABLE obligations(id TEXT,programme TEXT,wave INTEGER,restricted INTEGER,name TEXT,
 registered_status TEXT,refreshed TEXT);
INSERT INTO obligations VALUES('A1','ANN',1,0,'General','OPEN','t');
INSERT INTO obligations VALUES('G1','WHALE',1,1,'Restricted','OPEN','t');
"""


class SyntheticGitHub:
    """Feed the actual collector without using a transport."""

    def __init__(self, rows):
        self.rows = rows

    def anchors(self):
        return {
            issue: producer.Anchor(
                len(rows),
                rows[-1].id if rows else None,
                rows[-1].updated if rows else None,
            )
            for issue in producer.TRACKERS
            for rows in [self.comments(issue, None)]
        }

    def comments(self, issue, since):
        return sorted(
            (row for row in self.rows if row.issue == issue),
            key=lambda row: (row.created, row.id),
        )


def comment(ident, day, body, issue=1353):
    return producer.decode_comment(
        issue,
        {
            "id": ident,
            "html_url": f"https://github.com/{producer.REPO}/issues/{issue}#issuecomment-{ident}",
            "issue_url": f"https://api.github.com/repos/{producer.REPO}/issues/{issue}",
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": f"2026-12-{day:02}T00:00:00Z",
            "body": body,
            "user": {"login": "synthetic"},
        },
    )


@pytest.fixture
def inputs(tmp_path):
    tmp_path.chmod(0o700)
    history = tmp_path / "history.sqlite3"
    with closing(sqlite3.connect(history)) as h:
        h.executescript(HISTORY)
        for tracker, ident, body in (
            ("1353", "1", "A public body"),
            ("1353", "99", "history only"),
            ("84", "3", "restricted sentinel"),
        ):
            h.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,1)",
                (
                    tracker,
                    ident,
                    registry.sha(body),
                    "2026-12-01T00:00:00Z",
                    "2026-12-01T00:00:00Z",
                    body,
                    "[]",
                    "[]",
                    "synthetic",
                ),
            )
        h.execute(
            "INSERT INTO dispositions VALUES('1353','1',?,'REVIEWED_OPEN','[\"A1\"]','retained rationale')",
            (registry.sha("A public body"),),
        )
        h.commit()
    producer_root = tmp_path / "producer"
    producer_root.mkdir(mode=0o700)
    a1, b2, a3 = (
        comment(1, 1, "A public body"),
        comment(1, 2, "B public body"),
        comment(1, 3, "A public body"),
    )
    removed = comment(2, 1, "deleted synthetic body")
    survivor = comment(5, 1, "other tracker", 1713)
    with producer.connect(producer_root) as j:
        now = time.time()
        for offset, rows in enumerate(
            (
                [a1, removed, survivor],
                [b2, removed, survivor],
                [a3, survivor],
            )
        ):
            producer.collect(
                j, SyntheticGitHub(rows), now - 3 + offset, force_full=True
            )
    return history, producer_root / "events.sqlite3", tmp_path


def evidence_for(inputs):
    history, journal, root = inputs
    evidence = {
        "format": "steward-pilot-source-v2",
        "history_current_observed_through_utc": "2026-12-01T00:00:01Z",
        "source_mode": "DETACHED_EXPORTS",
        "journal_repository": producer.REPO,
        "journal_epoch": "synthetic-epoch-1",
        "history_repositories": {
            tracker: registry.repository(tracker)
            for trackers in registry.LANES.values()
            for tracker in trackers
        },
    }
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        evidence["history_schema_sha256"] = s.digest(s.schema_rows(h))
        evidence["journal_tip"] = j.execute("SELECT max(seq) FROM events").fetchone()[0]
    # Independent synthetic expectations from the fixture observations.
    evidence["census"] = {
        "coverage": "COMPLETE_TRACKER_COMMENT_CENSUS",
        "observed_utc": s.utc(),
        "tip": 7,
        "epoch": "synthetic-epoch-1",
        "trackers": {
            "1353": {
                "count": 1,
                "anchor_id": 1,
                "anchor_updated": "2026-12-03T00:00:00Z",
                "comments_sha256": s.digest(
                    [json.loads(comment(1, 3, "A public body").payload)]
                ),
            },
            "1713": {
                "count": 1,
                "anchor_id": 5,
                "anchor_updated": "2026-12-01T00:00:00Z",
                "comments_sha256": s.digest(
                    [json.loads(comment(5, 1, "other tracker", 1713).payload)]
                ),
            },
            # Every other registered tracker is empty in this fixture, successors included.
            **{
                str(issue): {
                    "count": 0,
                    "anchor_id": None,
                    "anchor_updated": None,
                    "comments_sha256": s.digest([]),
                }
                for issue in producer.TRACKERS
                if issue not in (1353, 1713)
            },
        },
    }
    for key, source in (("history", history), ("journal", journal)):
        copy = root / f"{key}-attested.sqlite3"
        s.snapshot(source, copy)
        evidence[f"{key}_snapshot_sha256"] = s.file_digest(copy)
        copy.unlink()
    return evidence


def test_ingest_reversion_deletion_idempotence_and_retained_disposition(inputs):
    history, journal, _ = inputs
    e = evidence_for(inputs)
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        first = s.ingest(h, j, e)
        assert first["absent_current_demoted_not_deletion_claim"] == 1
        assert first["journal_deleted_or_hidden_events"] == 1
        assert s.ingest(h, j, e)["new_versions"] == 0
        assert h.execute(
            "SELECT body,current_version FROM sources WHERE tracker='1353' ORDER BY body"
        ).fetchall() == [
            ("A public body", 1),
            ("B public body", 0),
            ("deleted synthetic body", 0),
            ("history only", 0),
        ]
        assert h.execute("SELECT state,reason FROM dispositions").fetchone() == (
            "REVIEWED_OPEN",
            "retained rationale",
        )


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        (
            "UPDATE comments SET payload=(SELECT payload FROM events WHERE kind='EDITED' ORDER BY seq LIMIT 1) WHERE id=1",
            "census",
        ),
        (
            "INSERT INTO comments SELECT issue,2,payload FROM events WHERE kind='DELETED_OR_HIDDEN'",
            "census",
        ),
        ("UPDATE anchors SET count=2 WHERE issue=1353", "anchor"),
        ("UPDATE comments SET id=42 WHERE id=1", "comment key"),
        ("DELETE FROM events WHERE seq=2", "epoch"),
        ("UPDATE health SET last_success=0", "fresh"),
        ("ALTER TABLE health RENAME COLUMN last_success TO fake", "schema"),
        ("CREATE TABLE sqliteXunexpected(value)", "schema"),
        (
            "CREATE TRIGGER sqliteXunexpected AFTER UPDATE ON comments BEGIN SELECT 1; END",
            "schema",
        ),
    ],
)
def test_current_census_refuses_contradictions_before_mutation(inputs, mutation, match):
    history, journal, _ = inputs
    e = evidence_for(inputs)
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        j.execute(mutation)
        before = h.execute("SELECT * FROM sources").fetchall()
        with pytest.raises(ValueError, match=match):
            s.ingest(h, j, e)
        assert h.execute("SELECT * FROM sources").fetchall() == before


def test_foreign_repository_comment_refused(inputs):
    history, journal, _ = inputs
    e = evidence_for(inputs)
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        j.execute(
            "UPDATE events SET payload=replace(payload, ?, 'someone/foreign')",
            (producer.REPO,),
        )
        with pytest.raises(producer.PollError, match="url"):
            s.ingest(h, j, e)


def test_pinned_history_with_trigger_is_refused(inputs):
    history, journal, _ = inputs
    with closing(sqlite3.connect(history)) as h:
        h.execute(
            "CREATE TRIGGER sqliteXalter AFTER UPDATE ON sources BEGIN UPDATE dispositions SET state='altered'; END"
        )
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        with pytest.raises(ValueError, match="history schema"):
            s.ingest(h, j, evidence_for(inputs))
        assert h.execute("SELECT state FROM dispositions").fetchone() == (
            "REVIEWED_OPEN",
        )


def observation_envelope(register, live):
    parents, prs = router.refs(router.scope(register, "general"))
    return {
        "format": "steward-pilot-router-observation-v1",
        "repository": producer.REPO,
        "register_sha256": s.digest(register),
        "lane": "general",
        "parent_refs": sorted(parents),
        "pr_refs": sorted(prs | set(live["open_prs"])),
        "live": live,
    }


def test_real_refresh_and_receipt_bound_router_and_inboxes(inputs):
    history, journal, root = inputs
    e = evidence_for(inputs)
    before = [s.file_digest(path) for path in inputs[:2]]
    published = s.refresh(history, journal, root, e, s.digest(e))
    assert published["status"] == "PUBLISHED"
    assert published["journal_comments"] == 2
    assert before == [s.file_digest(path) for path in inputs[:2]]
    assert not list(root.glob(".source-*"))
    generation = root / published["generation"]
    public = generation / "general" / "registry.sqlite3"
    assert b"restricted sentinel" not in public.read_bytes()
    assert (
        registry.exact(public, "general", "1353", "1", registry.sha("B public body"))[
            "current_version"
        ]
        == 0
    )
    assert (
        registry.exact(public, "general", "1353", "1", registry.sha("A public body"))[
            "disposition"
        ]
        == "REVIEWED_OPEN"
    )
    acceptance = {
        "schema": 1,
        "refresh": {"at": s.utc()},
        "entries": {
            "A1": {
                "id": "A1",
                "programme": "ANN",
                "restricted": False,
                "status": "OPEN",
                "linked_prs": [{"number": 5}],
                "candidate_criteria": [{"id": "c", "text": "omit sentinel"}],
            },
            "G1": {
                "id": "G1",
                "programme": "WHALE",
                "restricted": True,
                "wave": 1,
                "status": "OPEN",
            },
        },
    }
    observation = {
        "stable_open_census": True,
        "base": "a" * 40,
        "open_prs": [5],
        "parents": {},
        "prs": {
            "5": {
                "state": "OPEN",
                "number": 5,
                "mergedAt": None,
                "headRefOid": "b" * 40,
                "baseRefOid": "a" * 40,
                "isDraft": True,
            }
        },
        "observed_utc": s.utc(),
    }
    arguments = {
        "generation": generation,
        "receipt_sha256": published["receipt_sha256"],
        "register": acceptance,
        "register_sha256": s.digest(acceptance),
        "observation": observation_envelope(acceptance, observation),
        "observation_sha256": s.digest(observation_envelope(acceptance, observation)),
    }
    snapshot, counts = router.registry_counts(public)
    packages = router.route(router.scope(acceptance, "general"), observation, counts)
    queue = {
        "lane": "general",
        "registry_snapshot": snapshot,
        "acceptance_refresh": acceptance["refresh"]["at"],
        "observed_utc": observation["observed_utc"],
        "base": observation["base"],
        "open_prs": [5],
        "packages": packages,
        "role_c_queue": router.integration_queue(packages, observation),
        "counts": {"ADVANCE_EXISTING_PR_WITHIN_SCOPE": 1},
    }
    with closing(s.inbox(root / "general.sqlite3", "general")) as c:
        for rehash in (False, True):
            forged = deepcopy(queue)
            forged["packages"][0]["action"] = "UNKNOWN_ACTION"
            if rehash:
                item = forged["packages"][0]
                item.pop("work_package_id")
                item["work_package_id"] = router.digest(item)
            with pytest.raises(ValueError, match="exact lane"):
                s.publish(c, "general", forged, **arguments)
        with pytest.raises(ValueError, match="receipt"):
            s.publish(c, "general", queue, **{**arguments, "receipt_sha256": "0" * 64})
        assert c.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0
        assert s.publish(c, "general", queue, **arguments) == 2
        assert s.publish(c, "general", queue, **arguments) == 0
        (a,) = s.pending(c, "Role A")
        assert "omit sentinel" not in json.dumps(a)
        with pytest.raises(ValueError, match="recipient"):
            s.ack(c, "Role B", a["id"])
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
        (role_c,) = s.pending(c, "Role C")
        context = role_c["payload"]["observation"]
        assert context["registry_snapshot"] == snapshot
        assert context["observed_utc"] == observation["observed_utc"]
        assert role_c["payload"]["package"]["registered_obligations"] == ["A1"]
        s.ack(c, "Role A", a["id"])
        assert s.pending(c, "Role A") == []

        acceptance["entries"]["A1"]["linked_prs"] = [{"number": 6}]
        arguments["register_sha256"] = s.digest(acceptance)
        with pytest.raises(ValueError, match="register or scope"):
            s.publish(c, "general", queue, **arguments)
        arguments["observation"] = observation_envelope(acceptance, observation)
        arguments["observation_sha256"] = s.digest(arguments["observation"])
        with pytest.raises(ValueError, match="closed pilot"):
            s.publish(c, "general", queue, **arguments)

        acceptance["entries"]["A1"]["linked_prs"] = []
        arguments["register_sha256"] = s.digest(acceptance)
        arguments["observation"] = observation_envelope(acceptance, observation)
        arguments["observation_sha256"] = s.digest(arguments["observation"])
        packages = router.route(
            router.scope(acceptance, "general"), observation, counts
        )
        next_queue = {
            **queue,
            "packages": packages,
            "role_c_queue": router.integration_queue(packages, observation),
            "counts": {"RECONCILE_PARENT_SOURCE": 1},
        }
        assert s.publish(c, "general", next_queue, **arguments) == 2
        assert {
            tuple(row["payload"]["package"]["registered_obligations"])
            for row in s.pending(c, "Role C")
        } == {("A1",), ()}

    restricted = {
        "lane": "restricted",
        "packages": router.restricted_routes(router.scope(acceptance, "restricted")),
    }
    arguments.pop("observation")
    arguments.pop("observation_sha256")
    with closing(s.inbox(root / "restricted.sqlite3", "restricted")) as c:
        assert s.publish(c, "restricted", restricted, **arguments) == 1
        assert s.pending(c, "Role B")[0]["payload"]["package"]["obligation"] == "G1"
        tampered = deepcopy(restricted)
        tampered["packages"][0]["obligation"] = "A1"
        with pytest.raises(ValueError, match="exact lane"):
            s.publish(c, "restricted", tampered, **arguments)

    with public.open("ab") as f:
        f.write(b"x")
    with pytest.raises(ValueError, match="artifact"):
        s.generation_receipt(generation, published["receipt_sha256"])


def test_refresh_recovers_visible_publication_and_refuses_lock_contention(
    inputs, monkeypatch
):
    history, journal, root = inputs
    e = evidence_for(inputs)
    pin = s.digest(e)
    good_sync = s.sync_dir

    def fail_root(path):
        if path == root:
            raise OSError("synthetic directory fsync interruption")
        good_sync(path)

    with monkeypatch.context() as m:
        m.setattr(s, "sync_dir", fail_root)
        result = s.refresh(history, journal, root, e, pin)
    assert result["status"] == "VISIBLE_DURABILITY_UNCONFIRMED"
    with pytest.raises(ValueError, match="prior receipt pin required"):
        s.refresh(history, journal, root, e, pin)
    recovered = s.refresh(history, journal, root, e, pin, result["receipt_sha256"])
    assert recovered["status"] == "PUBLISHED"
    assert recovered["receipt_sha256"] == result["receipt_sha256"]
    fd = os.open(root, os.O_RDONLY)
    try:
        s.fcntl.flock(fd, s.fcntl.LOCK_EX | s.fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            s.refresh(history, journal, root, e, pin)
    finally:
        os.close(fd)


def test_cli_hydra_json_success_and_refusal(inputs):
    history, journal, root = inputs
    evidence = evidence_for(inputs)
    source = root / "evidence.json"
    source.write_text(s.canonical(evidence))
    command = [
        sys.executable,
        "-m",
        "scripts.steward_ops_connect",
        f"history={history}",
        f"journal={journal}",
        f"root={root}",
        f"evidence={source}",
    ]
    env = {
        **os.environ,
        "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(s.__file__))),
    }
    rejected = subprocess.run(
        [*command, "evidence_sha256=missing"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        rejected.returncode == 1 and json.loads(rejected.stdout)["status"] == "REFUSED"
    )
    accepted = subprocess.run(
        [*command, "evidence_sha256=" + s.digest(evidence)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert accepted.returncode == 0, accepted.stderr
    assert json.loads(accepted.stdout)["status"] == "PUBLISHED"
    assert not list(root.glob("*.log")) and not (root / ".hydra").exists()


def test_resource_and_git_preflight_refuse_before_staging(inputs):
    history, journal, root = inputs
    evidence = evidence_for(inputs)
    git = root / "git"
    git.mkdir(mode=0o700)
    (git / ".git").mkdir()
    with pytest.raises(ValueError, match="Git"):
        s.refresh(history, journal, git, evidence, s.digest(evidence))
    with pytest.raises(ValueError, match="Git"):
        s.inbox(git / "inbox.sqlite3", "general")
    with history.open("r+b") as f:
        f.truncate(s.MAX_SOURCE_BYTES + 1)
    with pytest.raises(ValueError, match="oversized"):
        s.refresh(history, journal, root, evidence, s.digest(evidence))
    assert not list(git.glob(".source-*")) and not list(root.glob(".source-*"))


def test_bad_source_pin_cannot_publish(inputs):
    history, journal, root = inputs
    e = {**evidence_for(inputs), "journal_snapshot_sha256": "1" * 64}
    with pytest.raises(ValueError, match="validation"):
        s.refresh(history, journal, root, e, s.digest(e))
    assert not list(root.glob("generation-*")) and not list(root.glob(".source-*"))


def test_inbox_first_open_recovery_and_shared_name_lane_binding(inputs, monkeypatch):
    _, _, root = inputs
    db = root / "inbox.sqlite3"

    def fail_link(*_):
        raise OSError("synthetic interruption before atomic install")

    with monkeypatch.context() as m:
        m.setattr(s.os, "link", fail_link)
        with pytest.raises(OSError, match="interruption"):
            s.inbox(db, "general")
    assert not db.exists()
    with closing(s.inbox(db, "general")) as c:
        assert not s.pending(c, "Role A")
    with pytest.raises(ValueError, match="lane"):
        s.inbox(db, "restricted")


def test_foreign_and_extra_schema_and_invalid_stored_row_refused(inputs):
    _, _, root = inputs
    foreign = root / "foreign.sqlite3"
    with closing(sqlite3.connect(foreign)) as c:
        c.execute("CREATE TABLE precious(x)")
    original = foreign.read_bytes()
    with pytest.raises(ValueError, match="canonical inbox"):
        s.inbox(foreign, "general")
    assert foreign.read_bytes() == original
    db = root / "inbox.sqlite3"
    with closing(s.inbox(db, "general")) as c:
        c.execute("CREATE TABLE sqliteXunexpected(x)")
    with pytest.raises(ValueError, match="canonical inbox"):
        s.inbox(db, "general")
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("DROP TABLE sqliteXunexpected")
        body = {
            "authority": s.AUTHORITY,
            "lane": "general",
            "package": {"owner": "Role A", "programme": "ANN", "obligation": "A1"},
        }
        c.execute(
            "INSERT INTO inbox VALUES(?,?,?,?,?)",
            ("false", "Role A", "A1", s.canonical(body), s.utc()),
        )
    with pytest.raises(ValueError, match="stored"):
        s.inbox(db, "general")


def test_independent_census_rejects_stale_unproved_and_reset_epochs(inputs):
    history, journal, _ = inputs
    e = evidence_for(inputs)
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        for field, value, match in (
            ("observed_utc", "2026-12-01T00:00:00Z", "stale independent"),
            ("coverage", "UNKNOWN", "complete census"),
            ("epoch", "synthetic-different", "complete census"),
        ):
            changed = deepcopy(e)
            changed["census"][field] = value
            with pytest.raises(ValueError, match=match):
                s.ingest(h, j, changed)
        changed = deepcopy(e)
        changed["census"]["trackers"]["1353"]["comments_sha256"] = "a" * 64
        with pytest.raises(ValueError, match="does not match journal replay"):
            s.ingest(h, j, changed)
        j.execute("DELETE FROM events")
        j.execute("DELETE FROM comments")
        j.execute("DELETE FROM sqlite_sequence")
        j.execute("UPDATE anchors SET count=0,id=NULL,updated=NULL")
        changed = deepcopy(e)
        changed["journal_tip"] = changed["census"]["tip"] = 0
        with pytest.raises(ValueError, match="epoch evidence"):
            s.ingest(h, j, changed)
        assert h.execute(
            "SELECT current_version FROM sources WHERE id='99'"
        ).fetchone() == (1,)


@pytest.mark.parametrize("newer_bound", [False, True])
def test_absent_history_must_predate_both_observations(inputs, newer_bound):
    history, journal, _ = inputs
    e = evidence_for(inputs)
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        cutoff = j.execute("SELECT last_success FROM health").fetchone()[0]
        newer = datetime.fromtimestamp(cutoff + 1, UTC).isoformat()
        if newer_bound:
            e["history_current_observed_through_utc"] = newer
        else:
            h.execute("UPDATE sources SET updated=? WHERE id='99'", (newer,))
            h.commit()
        before = h.execute("SELECT * FROM sources").fetchall()
        with pytest.raises(ValueError, match="may postdate census"):
            s.ingest(h, j, e)
        assert h.execute("SELECT * FROM sources").fetchall() == before


def test_retry_refuses_tampered_receipt_even_with_recomputed_pin(inputs):
    history, journal, root = inputs
    e = evidence_for(inputs)
    pin = s.digest(e)
    result = s.refresh(history, journal, root, e, pin)
    path = root / result["generation"] / "receipt.json"
    altered = json.loads(path.read_text())
    altered["public_census_sha256"] = "8" * 64
    path.write_text(s.canonical(altered))
    with pytest.raises(ValueError, match="receipt mismatch"):
        s.refresh(history, journal, root, e, pin, result["receipt_sha256"])
    with pytest.raises(ValueError, match="identity or census"):
        s.refresh(history, journal, root, e, pin, s.digest(altered))


def test_registry_reads_the_pinned_image_and_refuses_concurrent_mutation(
    inputs, monkeypatch
):
    history, journal, root = inputs
    e = evidence_for(inputs)
    result = s.refresh(history, journal, root, e, s.digest(e))
    generation = root / result["generation"]
    public = generation / "general" / "registry.sqlite3"
    real_digest = registry.logical_digest

    def change_after_open(connection):
        with public.open("ab") as file:
            file.write(b"synthetic modification")
        return real_digest(connection)

    monkeypatch.setattr(registry, "logical_digest", change_after_open)
    with pytest.raises(ValueError, match="changed during verification"):
        s.generation_receipt(generation, result["receipt_sha256"])


def test_cleanup_after_rename_reports_visible_generation(inputs, monkeypatch):
    history, journal, root = inputs
    e = evidence_for(inputs)
    real = s.tempfile.TemporaryDirectory

    class InterruptedCleanup(real):
        def __exit__(self, *args):
            super().__exit__(*args)
            raise OSError("synthetic cleanup interruption")

    monkeypatch.setattr(s.tempfile, "TemporaryDirectory", InterruptedCleanup)
    result = s.refresh(history, journal, root, e, s.digest(e))
    assert result["status"] == "VISIBLE_CLEANUP_UNCONFIRMED"
    assert (root / result["generation"] / "receipt.json").is_file()


def general_message():
    return {
        "format": s.MESSAGE_FORMAT,
        "authority": s.AUTHORITY,
        "lane": "general",
        "package": {
            "programme": "ANN",
            "owner": "Role A",
            "obligation": "A1",
            "action": "ADVANCE_EXISTING_PR_WITHIN_SCOPE",
            "authority": "WORK_PACKAGE_NOT_WRITER_LEASE_OR_ACCEPTANCE",
            "base": "a" * 40,
            "work_package_id": "b" * 64,
        },
        "observation": {
            "generation_receipt_sha256": "c" * 64,
            "register_sha256": "d" * 64,
            "observation_sha256": "e" * 64,
            "observed_utc": s.utc(),
            "registry_snapshot": {
                "built_utc": s.utc(),
                "logical_sha256": "f" * 64,
                "authority": "DERIVED_SNAPSHOT_NOT_ACCEPTANCE",
            },
        },
    }


@pytest.mark.parametrize(
    "bad", ["cross_lane", "extra_snapshot", "action", "mixed_context", "role_c_extra"]
)
def test_recomputed_stored_message_rejected_on_open_pending_and_ack(inputs, bad):
    _, _, root = inputs
    db = root / "inbox.sqlite3"
    body = general_message()
    if bad == "cross_lane":
        body["package"].update(programme="GEO", owner="Role GEO")
    elif bad == "extra_snapshot":
        body["observation"]["registry_snapshot"]["extra"] = {"unexpected": ["text"]}
    elif bad == "action":
        body["package"]["action"] = "ARBITRARY"
    elif bad == "mixed_context":
        body["observation"]["register_sha256"] = ["d" * 64]
    else:
        body["package"] = {
            "owner": "Role C",
            "pr": 5,
            "head": "a" * 40,
            "base": "b" * 40,
            "draft": True,
            "eligibility": "NOT_ESTABLISHED_BY_ROUTER",
            "action": "RECONCILE_EXISTING_PROTECTED_QUEUE",
            "registered_obligations": ["A1"],
            "candidate_obligations": [],
            "extra": {"x": ["unprojected data"]},
        }
    recipient = body["package"]["owner"]
    subject = str(body["package"].get("pr", body["package"].get("obligation")))
    with closing(s.inbox(db, "general")) as c:
        c.execute(
            "INSERT INTO inbox VALUES(?,?,?,?,?)",
            (s.digest(body), recipient, subject, s.canonical(body), s.utc()),
        )
        c.commit()
        with pytest.raises(ValueError, match="stored inbox"):
            s.pending(c, recipient)
        with pytest.raises(ValueError, match="stored inbox"):
            s.ack(c, recipient, s.digest(body))
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
    with pytest.raises(ValueError, match="stored inbox"):
        s.inbox(db, "general")


def test_legacy_message_with_observation_is_retained_but_ineligible(inputs):
    _, _, root = inputs
    db = root / "inbox.sqlite3"
    body = general_message()
    del body["format"]
    with closing(s.inbox(db, "general")) as c, c:
        c.execute(
            "INSERT INTO inbox VALUES(?,?,?,?,?)",
            (s.digest(body), "Role A", "A1", s.canonical(body), s.utc()),
        )
    with closing(s.inbox(db, "general")) as c:
        assert c.execute("SELECT payload FROM inbox").fetchone() == (s.canonical(body),)
        assert s.pending(c, "Role A") == []
        with pytest.raises(ValueError, match="verified message"):
            s.ack(c, "Role A", s.digest(body))


def test_reappearance_advances_timestamp_and_blocks_older_census_regression(inputs):
    """Close Domain O1 / S1-current and Assurance S1 A->B->A and present-key bound regressions."""
    history, journal, root = inputs
    e = evidence_for(inputs)
    with closing(sqlite3.connect(history)) as h, closing(sqlite3.connect(journal)) as j:
        s.ingest(h, j, e)
        row = h.execute(
            "SELECT updated,current_version FROM sources WHERE tracker='1353' AND id='1' AND body='A public body'"
        ).fetchone()
        assert row == ("2026-12-03T00:00:00Z", 1)

    # Now build an earlier same-epoch snapshot where B (2026-12-02) was current and verify ingest refuses to regress A->B.
    older_root = root / "older-producer"
    older_root.mkdir(mode=0o700)
    a1 = comment(1, 1, "A public body")
    b2 = comment(1, 2, "B public body")
    survivor = comment(5, 1, "other tracker", 1713)
    with producer.connect(older_root) as oj:
        now = time.time()
        producer.collect(oj, SyntheticGitHub([a1, survivor]), now - 2, force_full=True)
        producer.collect(oj, SyntheticGitHub([b2, survivor]), now - 1, force_full=True)
    older_journal = older_root / "events.sqlite3"
    older_e = deepcopy(e)
    with closing(sqlite3.connect(older_journal)) as oj:
        older_e["journal_tip"] = oj.execute("SELECT max(seq) FROM events").fetchone()[0]
    older_e["census"]["tip"] = older_e["journal_tip"]
    older_e["census"]["observed_utc"] = s.utc()
    older_e["census"]["trackers"]["1353"] = {
        "count": 1,
        "anchor_id": 1,
        "anchor_updated": "2026-12-02T00:00:00Z",
        "comments_sha256": s.digest([json.loads(b2.payload)]),
    }
    with (
        closing(sqlite3.connect(history)) as h,
        closing(sqlite3.connect(older_journal)) as oj,
    ):
        before = h.execute(
            "SELECT sha,updated,current_version FROM sources ORDER BY tracker,id,sha"
        ).fetchall()
        with pytest.raises(ValueError, match="chronology"):
            s.ingest(h, oj, older_e)
        assert (
            h.execute(
                "SELECT sha,updated,current_version FROM sources ORDER BY tracker,id,sha"
            ).fetchall()
            == before
        )

    # Also verify a present-but-conflicting key refuses when history_current_observed_through_utc postdates incoming update.
    fresh_history = root / "fresh-history.sqlite3"
    with closing(sqlite3.connect(fresh_history)) as fh:
        fh.executescript(HISTORY)
        fh.execute(
            "INSERT INTO sources VALUES('1353','1',?,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z','A public body','[]','[]','synthetic',1)",
            (registry.sha("A public body"),),
        )
        fh.commit()
        bound_e = deepcopy(older_e)
        bound_e["history_schema_sha256"] = s.digest(s.schema_rows(fh))
        bound_e["history_current_observed_through_utc"] = "2026-12-03T00:00:00Z"
        with closing(sqlite3.connect(older_journal)) as oj:
            with pytest.raises(ValueError, match="present history observation"):
                s.ingest(fh, oj, bound_e)
            assert fh.execute(
                "SELECT body,current_version FROM sources WHERE tracker='1353' AND id='1'"
            ).fetchall() == [("A public body", 1)]


@pytest.mark.parametrize("restricted_token", ["GEO-002", "G1"])
def test_role_c_restricted_association_refused_on_open_pending_and_ack(
    inputs, restricted_token
):
    """Close Assurance S2: general Role C associations must belong to the bound general register."""
    history, journal, root = inputs
    e = evidence_for(inputs)
    published = s.refresh(history, journal, root, e, s.digest(e))
    generation = root / published["generation"]
    public = generation / "general" / "registry.sqlite3"
    acceptance = {
        "schema": 1,
        "refresh": {"at": s.utc()},
        "entries": {
            "A1": {
                "id": "A1",
                "programme": "ANN",
                "restricted": False,
                "status": "OPEN",
                "linked_prs": [{"number": 5}],
            },
            "G1": {
                "id": "G1",
                "programme": "WHALE",
                "restricted": True,
                "wave": 1,
                "status": "OPEN",
            },
            "GEO-002": {
                "id": "GEO-002",
                "programme": "GEO",
                "restricted": True,
                "wave": 1,
                "status": "OPEN",
            },
        },
    }
    observation = {
        "stable_open_census": True,
        "base": "a" * 40,
        "open_prs": [5],
        "parents": {},
        "prs": {
            "5": {
                "state": "OPEN",
                "number": 5,
                "mergedAt": None,
                "headRefOid": "b" * 40,
                "baseRefOid": "a" * 40,
                "isDraft": True,
            }
        },
        "observed_utc": s.utc(),
    }
    env = observation_envelope(acceptance, observation)
    snapshot, counts = router.registry_counts(public)
    packages = router.route(router.scope(acceptance, "general"), observation, counts)
    queue = {
        "lane": "general",
        "registry_snapshot": snapshot,
        "acceptance_refresh": acceptance["refresh"]["at"],
        "observed_utc": observation["observed_utc"],
        "base": observation["base"],
        "open_prs": [5],
        "packages": packages,
        "role_c_queue": router.integration_queue(packages, observation),
        "counts": {"ADVANCE_EXISTING_PR_WITHIN_SCOPE": 1},
    }
    db = root / f"general-{restricted_token}.sqlite3"
    with closing(s.inbox(db, "general")) as c:
        s.publish(
            c,
            "general",
            queue,
            generation=generation,
            receipt_sha256=published["receipt_sha256"],
            register=acceptance,
            register_sha256=s.digest(acceptance),
            observation=env,
            observation_sha256=s.digest(env),
        )
        (role_c,) = s.pending(c, "Role C")
        forged_body = deepcopy(role_c["payload"])
        forged_body["package"]["registered_obligations"] = [restricted_token]
        forged_id = s.digest(forged_body)
        c.execute(
            "UPDATE inbox SET id=?, payload=? WHERE id=?",
            (forged_id, s.canonical(forged_body), role_c["id"]),
        )
        c.commit()
        with pytest.raises(ValueError, match="stored inbox"):
            s.pending(c, "Role C")
        with pytest.raises(ValueError, match="stored inbox"):
            s.ack(c, "Role C", forged_id)
        assert c.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
    with pytest.raises(ValueError, match="stored inbox"):
        s.inbox(db, "general")


def test_generation_consumption_refuses_incomplete_receipt_empty_census_and_missing_fts(
    inputs,
):
    """Close Assurance S3: require full source-evidence receipt fields, nonempty general census, and FTS parity."""
    history, journal, root = inputs
    e = evidence_for(inputs)
    published = s.refresh(history, journal, root, e, s.digest(e))
    generation = root / published["generation"]
    receipt_path = generation / "receipt.json"
    original_receipt = json.loads(receipt_path.read_text())

    # 1. Incomplete receipt missing source-evidence fields (epoch, tip, input_snapshot_sha256, independent_census_sha256)
    stripped = {
        k: v
        for k, v in original_receipt.items()
        if k
        in {
            "authority",
            "generation",
            "source_evidence_sha256",
            "lanes",
            "public_census_sha256",
        }
    }
    receipt_path.write_text(s.canonical(stripped))
    with pytest.raises(ValueError, match="closed pilot|receipt mismatch"):
        s.read_generation_receipt(generation, s.digest(stripped))

    # 2. Empty general census digest in receipt
    empty_census_receipt = {
        **original_receipt,
        "public_census_sha256": s.census_digest([]),
    }
    receipt_path.write_text(s.canonical(empty_census_receipt))
    with pytest.raises(ValueError, match="empty general census"):
        s.read_generation_receipt(generation, s.digest(empty_census_receipt))

    # 3. Restore receipt structure but corrupt FTS index in general/registry.sqlite3 and recompute file_sha256 + receipt pin
    public = generation / "general" / "registry.sqlite3"
    public.chmod(0o600)
    with closing(sqlite3.connect(public)) as c:
        c.execute("PRAGMA writable_schema=ON")
        c.execute("DELETE FROM evidence_fts_data")
        c.commit()
    fts_broken_receipt = deepcopy(original_receipt)
    fts_broken_receipt["lanes"]["general"]["file_sha256"] = s.file_digest(public)
    receipt_path.write_text(s.canonical(fts_broken_receipt))
    with pytest.raises(ValueError, match="FTS|integrity"):
        s.generation_receipt(generation, s.digest(fts_broken_receipt))


def test_demoted_key_resurrection_bool_seq_and_duplicate_journal_keys_refused(inputs):
    """Close Round-2 Assurance A-1 (demoted/absent resurrection under newer history bound), A-2 (boolean journal_first_seq), and A-3 (duplicate JSON keys in journal rows)."""
    history, journal, root = inputs
    e = evidence_for(inputs)

    # 1. A-2: boolean journal_first_seq=True rejected even with recomputed receipt pin
    published = s.refresh(history, journal, root, e, s.digest(e))
    generation = root / published["generation"]
    receipt_path = generation / "receipt.json"
    original_receipt = json.loads(receipt_path.read_text())
    bool_seq_receipt = {**original_receipt, "journal_first_seq": True}
    receipt_path.write_text(s.canonical(bool_seq_receipt))
    with pytest.raises(ValueError, match="receipt mismatch"):
        s.read_generation_receipt(generation, s.digest(bool_seq_receipt))
    receipt_path.write_text(s.canonical(original_receipt))

    # 2. A-1: previously demoted current_version=0 row in history.sqlite3 cannot resurrect when history_bound >= absence_cutoff (both ingest and refresh) or when history_bound >= updated
    demoted_history = root / "demoted-history.sqlite3"
    with closing(sqlite3.connect(demoted_history)) as dh:
        dh.executescript(HISTORY)
        dh.execute(
            "INSERT INTO sources VALUES('1353','1',?,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z','A public body','[]','[]','synthetic',0)",
            (registry.sha("A public body"),),
        )
        dh.execute(
            "INSERT INTO sources VALUES('1713','5',?,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z','other tracker','[]','[]','synthetic',1)",
            (registry.sha("other tracker"),),
        )
        dh.commit()

    with closing(sqlite3.connect(journal)) as j:
        cutoff = j.execute("SELECT last_success FROM health").fetchone()[0]
    post_census_bound = datetime.fromtimestamp(cutoff + 20, UTC).isoformat()

    e_demoted = deepcopy(e)
    with closing(sqlite3.connect(demoted_history)) as dh:
        e_demoted["history_schema_sha256"] = s.digest(s.schema_rows(dh))
    e_demoted["history_current_observed_through_utc"] = post_census_bound
    copy_h = root / "demoted-copy.sqlite3"
    s.snapshot(demoted_history, copy_h)
    e_demoted["history_snapshot_sha256"] = s.file_digest(copy_h)
    copy_h.unlink()

    with (
        closing(sqlite3.connect(demoted_history)) as dh,
        closing(sqlite3.connect(journal)) as j,
    ):
        with pytest.raises(ValueError, match="present history observation"):
            s.ingest(dh, j, e_demoted)
        assert dh.execute(
            "SELECT current_version FROM sources WHERE tracker='1353' AND id='1'"
        ).fetchone() == (0,)

    refresh_dest = root / "demoted-refresh-root"
    refresh_dest.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="validation"):
        s.refresh(
            demoted_history, journal, refresh_dest, e_demoted, s.digest(e_demoted)
        )
    assert not list(refresh_dest.glob("generation-*"))

    # Also test pre-existing demoted row with stale updated <= history_bound even when history_bound < absence_cutoff
    e_stale_resurrect = deepcopy(e_demoted)
    e_stale_resurrect["history_current_observed_through_utc"] = "2026-12-03T00:00:00Z"
    with (
        closing(sqlite3.connect(demoted_history)) as dh,
        closing(sqlite3.connect(journal)) as j,
    ):
        with pytest.raises(ValueError, match="present history observation"):
            s.ingest(dh, j, e_stale_resurrect)
        assert dh.execute(
            "SELECT current_version FROM sources WHERE tracker='1353' AND id='1'"
        ).fetchone() == (0,)

    # 3. A-3: duplicate JSON keys in journal comment payload refused
    dup_journal = root / "dup-journal.sqlite3"
    s.snapshot(journal, dup_journal)
    with closing(sqlite3.connect(dup_journal)) as dj:
        raw_payload = dj.execute(
            "SELECT payload FROM comments WHERE issue=1353 AND id=1"
        ).fetchone()[0]
        dup_payload = '{"issue":1353,' + raw_payload.lstrip("{")
        dj.execute(
            "UPDATE comments SET payload=? WHERE issue=1353 AND id=1", (dup_payload,)
        )
        dj.commit()
    with (
        closing(sqlite3.connect(history)) as h,
        closing(sqlite3.connect(dup_journal)) as dj,
    ):
        with pytest.raises(ValueError, match="duplicate JSON key"):
            s.ingest(h, dj, e)


def test_geo_stable_recipient_and_legacy_workspace_history(inputs):
    _, _, root = inputs
    db = root / "geo-inbox.sqlite3"
    package = {
        "programme": "GEO",
        "owner": "Role GEO",
        "obligation": "GEO-001",
        "action": "CONTINUE_EXISTING_SERIAL_STAGE_AND_RECONCILE",
        "authority": "RESTRICTED_ROUTING_ONLY_NO_STAGE_RELEASE",
    }
    body = {
        "format": s.MESSAGE_FORMAT,
        "authority": s.AUTHORITY,
        "lane": "restricted",
        "package": package,
        "observation": {
            "generation_receipt_sha256": "c" * 64,
            "register_sha256": "d" * 64,
        },
    }
    old = deepcopy(body)
    del old["format"]
    old["package"]["owner"] = "Geo Workspace Verification -03"
    old_v2 = deepcopy(body)
    old_v2["package"]["owner"] = "Geo Workspace Verification -03"
    old_v2_upper = deepcopy(body)
    old_v2_upper["package"]["owner"] = "GEO Workspace Verification -03"
    with closing(s.inbox(db, "restricted")) as c, c:
        for msg in (old, old_v2, old_v2_upper, body):
            c.execute(
                "INSERT INTO inbox VALUES(?,?,?,?,?)",
                (
                    s.digest(msg),
                    msg["package"]["owner"],
                    "GEO-001",
                    s.canonical(msg),
                    s.utc(),
                ),
            )
        c.execute(
            "INSERT INTO receipts VALUES(?,?,?,?)",
            (s.digest(old_v2), "Geo Workspace Verification -03", "ACK", s.utc()),
        )
    with closing(s.inbox(db, "restricted")) as c:
        for legacy in (old, old_v2, old_v2_upper):
            assert c.execute(
                "SELECT payload FROM inbox WHERE id=?", (s.digest(legacy),)
            ).fetchone() == (s.canonical(legacy),)
        assert s.pending(c, "Geo Workspace Verification -03") == []
        assert s.pending(c, "GEO Workspace Verification -03") == []
        assert [row["id"] for row in s.pending(c, "Role GEO")] == [s.digest(body)]
        for legacy in (old, old_v2, old_v2_upper):
            with pytest.raises(ValueError, match="verified message"):
                s.ack(c, "Role GEO", s.digest(legacy))
            with pytest.raises(ValueError, match="verified message"):
                s.ack(c, legacy["package"]["owner"], s.digest(legacy))
        assert c.execute("SELECT count(*) FROM receipts").fetchone() == (1,)
    for label in ("Geo Workspace Verification -03", "GEO Workspace Verification -04"):
        invalid = deepcopy(body)
        invalid["package"]["owner"] = label
        with pytest.raises(ValueError, match="recipient"):
            s.validate_message_projection(invalid, "restricted")
    invalid_v2_row = deepcopy(body)
    invalid_v2_row["package"]["owner"] = "GEO Workspace Verification -04"
    with closing(s.inbox(db, "restricted")) as c, c:
        c.execute(
            "INSERT INTO inbox VALUES(?,?,?,?,?)",
            (
                s.digest(invalid_v2_row),
                "GEO Workspace Verification -04",
                "GEO-001",
                s.canonical(invalid_v2_row),
                s.utc(),
            ),
        )
    with pytest.raises(ValueError, match="invalid stored inbox message"):
        s.inbox(db, "restricted")
    s.validate_message_projection(body, "restricted")
