"""CAMP action queue: transaction and real subprocess qualification oracles."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_action_queue as q
from scripts import steward_dispatch as sd

HEAD = "a" * 40
BASE = "b" * 40
TREE = "c" * 40
MANIFEST = "d" * 64
SESSION = "01a263c1-7755-7932-b5e9-574e06a9991b"


def write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def folder(path: Path) -> Path:
    path.mkdir(mode=0o700)
    return path.resolve()


@pytest.fixture
def queue(tmp_path: Path) -> q.Queue:
    return q.Queue(folder(tmp_path / "queue"), False)


def action(
    kind: str = "CI_FAILURE",
    source: str = "ci/11/1",
    role: str = "role-c",
    deps: tuple[str, ...] = (),
) -> q.Action:
    return q.Action(kind, role, q.REPO, "pr/2349", HEAD, source, "e" * 64, False, deps)


def executor(tmp_path: Path, role: str = "role-c", mode: str = "ok") -> q.Executor:
    root = folder(tmp_path / f"executor-{role}-{mode}")
    custody = write(root / "custody", b"")
    receipts = folder(root / "receipts")
    script = root / "worker.py"
    script.write_text("""import json,sys,os,time,pathlib,hashlib
x=json.load(sys.stdin)
mode=sys.argv[1]
if mode=='hang':time.sleep(30)
if mode=='bad':print('{}');sys.exit(0)
assert 'GH_TOKEN' not in os.environ
result={'schema':'camp.action.result.v1','action_id':x['action_id'],'attempt':x['attempt'],'evidence_sha256':x['action']['evidence_sha256'],'status':'DONE','receiver_evidence_sha256':'f'*64,'receipt_ref':'fixture-reconciled'}
raw=json.dumps(result,sort_keys=True,separators=(',',':')).encode()
if mode!='missing-result':
 p=pathlib.Path(sys.argv[2])/(x['attempt']+'.json')
 p.write_bytes(raw);p.chmod(0o600)
print(json.dumps({'protocol':1,'action_id':x['action_id'],'attempt':x['attempt'],'evidence_sha256':x['action']['evidence_sha256'],'status':'DONE','result_sha256':hashlib.sha256(raw).hexdigest()}))
""")
    script.chmod(0o600)
    py = Path(sys.executable).resolve()
    return q.Executor(
        role,
        py,
        q.digest(py.read_bytes()),
        (str(script), mode, str(receipts)),
        custody,
        "fixture-receipt",
        1 if mode == "hang" else 5,
        receipts,
        ((script, q.digest(script.read_bytes())),),
    )


def test_dedup_and_real_worker(
    queue: q.Queue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "synthetic-must-not-forward")
    item = action()
    assert queue.enqueue(item) == queue.enqueue(item)
    assert queue.counts() == {"PENDING": 1}
    e = executor(tmp_path)
    assert q.work_once(queue, e, lambda _: True) == "DONE"
    assert q.work_once(queue, e, lambda _: True) == "IDLE"
    assert queue.counts() == {"DONE": 1}
    with queue.db() as db:
        row = db.execute("select body,receipt from actions").fetchone()
        assert q.Action.from_dict(q.parse(row[0])) == item
        assert q.parse(row[1])["action_id"] == item.id
        assert db.execute("select count(*) from attempts").fetchone()[0] == 1


def test_dependency_waits_for_exact_done(queue: q.Queue, tmp_path: Path) -> None:
    before = action("PRODUCER_COMPLETE", "producer/a", "role-b")
    after = action("DEPENDENCY_RELEASE", "gate/a", "role-a", (before.id,))
    queue.enqueue(after)
    ea = executor(tmp_path, "role-a")
    assert q.work_once(queue, ea, lambda _: True) == "IDLE"
    queue.enqueue(before)
    assert q.work_once(queue, executor(tmp_path, "role-b"), lambda _: True) == "DONE"
    assert q.work_once(queue, ea, lambda _: True) == "DONE"


@pytest.mark.parametrize("mode", ["bad", "hang", "missing-result"])
def test_ambiguous_no_replay_or_overtake(
    queue: q.Queue, tmp_path: Path, mode: str
) -> None:
    item = action()
    queue.enqueue(item)
    queue.enqueue(action(source="ci/12/1"))
    e = executor(tmp_path, mode=mode)
    assert q.work_once(queue, e, lambda _: True) == "UNKNOWN"
    with pytest.raises(q.Refused, match="overtaking"):
        q.work_once(queue, e, lambda _: True)
    with queue.db() as db:
        row = db.execute(
            "select attempt from actions where id=?", (item.id,)
        ).fetchone()
    queue.resolve_unknown(item.id, row[0], "DONE", "7" * 64)
    assert queue.counts() == {"DONE": 1, "PENDING": 1}


def test_crash_recovery_and_no_implicit_retry(queue: q.Queue, tmp_path: Path) -> None:
    item = action()
    queue.enqueue(item)
    with queue.db() as db:
        claimed = queue.claim(db, "role-c")
        assert claimed is not None
    with pytest.raises(q.Refused, match="overtaking"):
        q.work_once(queue, executor(tmp_path), lambda _: True)
    assert queue.counts() == {"UNKNOWN": 1}
    with pytest.raises(q.Refused, match="not found"):
        queue.resolve_unknown(item.id, "1" * 32, "PENDING", "2" * 64)
    queue.resolve_unknown(item.id, claimed[1], "PENDING", "2" * 64)
    assert queue.counts() == {"PENDING": 1}


def test_stale_and_transient_source_failure(queue: q.Queue, tmp_path: Path) -> None:
    item = action()
    queue.enqueue(item)
    e = executor(tmp_path)

    def fail(_: q.Action) -> bool:
        raise OSError("fixture")

    assert q.work_once(queue, e, fail) == "DEFERRED"
    assert queue.counts() == {"PENDING": 1}
    assert q.work_once(queue, e, lambda _: False) == "IDLE"
    with queue.db() as db:
        db.execute("update actions set not_before=0 where id=?", (item.id,))
    assert q.work_once(queue, e, lambda _: False) == "STALE"
    assert queue.counts() == {"STALE": 1}


def test_custody_busy_does_not_claim(queue: q.Queue, tmp_path: Path) -> None:
    queue.enqueue(action())
    e = executor(tmp_path)
    with q.lock(e.custody), pytest.raises(q.Refused, match="custody busy"):
        q.work_once(queue, e, lambda _: True)
    assert queue.counts() == {"PENDING": 1}


def test_queue_boundary_and_schema(queue: q.Queue) -> None:
    with pytest.raises(q.Refused, match="boundary"):
        queue.enqueue(replace(action(), repo=q.PRIVATE_REPO, restricted=True))
    with pytest.raises(q.Refused, match="confidentiality"):
        q.Queue(queue.root, True).counts() if queue.counts() is not None else None
    with pytest.raises(q.Refused, match="schema"):
        q.Action.from_dict({**action().as_dict(), "body": "private"})
    with pytest.raises(q.Refused, match="predecessor"):
        action("DEPENDENCY_RELEASE").verify()
    with pytest.raises(q.Refused, match="route"):
        action(role="role-a").verify()
    with pytest.raises(q.Refused, match="duplicate"):
        q.parse(b'{"state":"DONE","state":"UNKNOWN"}')


def journal(tmp_path: Path) -> Path:
    root = folder(tmp_path / "journal")
    p = root / "events.sqlite3"
    with sqlite3.connect(p) as db:
        db.executescript("""PRAGMA user_version=1;
        CREATE TABLE events(seq INTEGER PRIMARY KEY,kind TEXT,issue INTEGER,observed REAL,payload TEXT);
        CREATE TABLE health(singleton INTEGER PRIMARY KEY,stopped INTEGER,gap TEXT,last_success REAL);
        """)
        now = time.time()
        db.execute(
            "insert into events values(1,'STARTED',NULL,?,'private-not-forwarded')",
            (now - 1,),
        )
        db.execute(
            "insert into events values(2,'CREATED',1714,?,'private-not-forwarded')",
            (now,),
        )
        db.execute("insert into health values(1,0,NULL,?)", (now,))
    p.chmod(0o600)
    return root


def test_actual_dispatcher_protocol_and_dedup(queue: q.Queue, tmp_path: Path) -> None:
    root = journal(tmp_path)
    state = folder(tmp_path / "dispatch")
    script = Path(sys.executable).resolve()
    endpoint = sd.Endpoint(
        "role-c", "fixture-endpoint", script, q.digest(script.read_bytes()), ()
    )
    reqs = []

    def send(ep: sd.Endpoint, req: dict[str, Any]) -> dict[str, Any]:
        assert ep == endpoint
        reqs.append(req)
        return queue.wake(
            req, endpoint=ep.identity, role=ep.role, journal=root, revision=HEAD
        )

    old = os.umask(0o077)
    try:
        with sd.source(root) as events, sd.ledger(state) as db:
            sd.register(db, events, endpoint, after=1)
            assert sd.tick(db, events, endpoint, time.time(), send=send) == "DELIVERED"
            assert db.execute("select cursor from routes").fetchone()[0] == 2
    finally:
        os.umask(old)
    assert len(reqs) == 1 and queue.counts() == {"PENDING": 1}
    req = reqs[0]
    assert (
        queue.wake(
            req,
            endpoint=endpoint.identity,
            role=endpoint.role,
            journal=root,
            revision=HEAD,
        )["status"]
        == "accepted"
    )
    req = {**req, "attempt": "9" * 64}
    queue.wake(
        req, endpoint=endpoint.identity, role=endpoint.role, journal=root, revision=HEAD
    )
    assert queue.counts() == {"PENDING": 1}
    with queue.db() as db:
        raw = db.execute("select body from actions").fetchone()[0]
        assert b"private-not-forwarded" not in raw
        item = q.Action.from_dict(q.parse(raw))
    st = (root / "events.sqlite3").stat()
    cfg = {
        "wake": {
            "endpoint": endpoint.identity,
            "role": endpoint.role,
            "journal": str(root),
            "journal_device": st.st_dev,
            "journal_inode": st.st_ino,
        },
        "revision": HEAD,
    }
    assert q.current_action(item, cfg)
    with pytest.raises(q.Refused, match="identity changed"):
        q.current_action(
            item, {**cfg, "wake": {**cfg["wake"], "journal_inode": st.st_ino + 1}}
        )
    forged = {**req, "events": [{"seq": 2, "kind": "EDITED", "issue": 1714}]}
    with pytest.raises(q.Refused, match="metadata mismatch"):
        queue.wake(
            forged,
            endpoint=endpoint.identity,
            role=endpoint.role,
            journal=root,
            revision=HEAD,
        )


def test_stale_journal_refuses_wake(queue: q.Queue, tmp_path: Path) -> None:
    root = journal(tmp_path)
    with sqlite3.connect(root / "events.sqlite3") as db:
        db.execute("update health set last_success=0")
    req = {
        "protocol": 1,
        "role": "role-c",
        "endpoint": "fixture",
        "attempt": "8" * 64,
        "after": 1,
        "through": 2,
        "events": [{"seq": 2, "kind": "CREATED", "issue": 1714}],
        "action": "reconcile_read_only",
    }
    with pytest.raises(q.Refused, match="stale"):
        queue.wake(req, endpoint="fixture", role="role-c", journal=root, revision=HEAD)
    assert queue.counts() == {}


def ci_api(
    *, recovered: bool = False, drift: bool = False, incomplete: bool = False
) -> Any:
    count = 0

    def read(path: str) -> dict[str, Any]:
        nonlocal count
        if path.endswith("/pulls/2349"):
            count += 1
            return {
                "number": 2349,
                "state": "open",
                "merged": False,
                "head": {"sha": BASE if drift and count > 1 else HEAD},
                "base": {"sha": BASE},
            }
        if "/actions/runs?" in path:
            old = {
                "id": 11,
                "workflow_id": 1,
                "run_attempt": 1,
                "head_sha": HEAD,
                "status": "completed",
                "conclusion": "failure",
            }
            rows = [old]
            if recovered:
                rows.append({**old, "id": 12, "conclusion": "success"})
            return {"total_count": len(rows) + int(incomplete), "workflow_runs": rows}
        if "/attempts/1/jobs?" in path:
            return {
                "total_count": 1,
                "jobs": [
                    {
                        "run_id": 11,
                        "head_sha": HEAD,
                        "id": 13,
                        "status": "completed",
                        "conclusion": "failure",
                    }
                ],
            }
        raise AssertionError(path)

    return read


def test_ci_exact_run_job_and_recovered_run() -> None:
    rows = q.ci_events(q.REPO, 2349, read_api=ci_api())
    assert (
        len(rows) == 1 and rows[0].source == "ci/11/1/13" and rows[0].revision == HEAD
    )
    assert q.ci_events(q.REPO, 2349, read_api=ci_api(recovered=True)) == []
    with pytest.raises(q.Refused, match="changed"):
        q.ci_events(q.REPO, 2349, read_api=ci_api(drift=True))
    with pytest.raises(q.Refused, match="incomplete"):
        q.ci_events(q.REPO, 2349, read_api=ci_api(incomplete=True))


def review(tmp_path: Path, disposition: str) -> Path:
    root = folder(tmp_path / "review")
    j = {
        "role": "domain",
        "reviewer_session": SESSION,
        "candidate_commit": HEAD,
        "candidate_tree": TREE,
        "base_sha": BASE,
        "merge_base_sha": BASE,
        "subject_manifest_sha256": MANIFEST,
        "disposition": disposition,
    }
    raw = q.canonical(j)
    write(root / "response.json", raw)
    write(
        root / "terminal.json",
        q.canonical(
            {
                "role": "domain",
                "session": SESSION,
                "head": HEAD,
                "manifest_sha256": MANIFEST,
                "exit": 0,
                "turn_completed": True,
                "response_sha256": q.digest(raw),
            }
        ),
    )
    events = [
        {"type": "thread.started", "thread_id": SESSION},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": raw.decode()},
        },
        {"type": "turn.completed"},
    ]
    write(root / "events.jsonl", b"\n".join(q.canonical(x) for x in events))
    return root


@pytest.mark.parametrize("disposition", ["WITHHOLD", "ACCEPT"])
def test_exact_reviewer_terminal(tmp_path: Path, disposition: str) -> None:
    root = review(tmp_path, disposition)
    args = dict(
        repo=q.REPO,
        pr=2349,
        head=HEAD,
        tree=TREE,
        base=BASE,
        manifest=MANIFEST,
        role="domain",
        session=SESSION,
    )
    item = q.reviewer_event(root, **args)
    assert (item is not None) == (disposition == "WITHHOLD")
    if item:
        assert item.kind == "REVIEW_WITHHOLD"
    write(root / "response.json", b"{}")
    with pytest.raises(q.Refused, match="terminal"):
        q.reviewer_event(root, **args)


@pytest.mark.parametrize(
    "kind", ["PRODUCER_COMPLETE", "WRITER_HANDBACK", "DEPENDENCY_RELEASE"]
)
def test_registered_content_addressed_feed(
    queue: q.Queue, tmp_path: Path, kind: str
) -> None:
    root = folder(tmp_path / "feed")
    evidence_root = folder(tmp_path / "evidence")
    evidence = b"actual bounded fixture producer receipt"
    item = replace(
        action(
            kind,
            "producer/event-1",
            "role-b",
            ("1" * 64,) if kind == "DEPENDENCY_RELEASE" else (),
        ),
        evidence_sha256=q.digest(evidence),
    )
    entry = {
        "directory": str(root),
        "evidence_root": str(evidence_root),
        "source": "producer",
        "kind": kind,
        "role": "role-b",
        "repo": q.REPO,
    }
    assert (
        q.publish_feed(entry, item, evidence)
        == q.publish_feed(entry, item, evidence)
        == item.id
    )
    assert list(q.feed_events(entry)) == [item]
    queue.enqueue(item)
    queue.enqueue(item)
    assert queue.counts() == {"PENDING": 1}
    with pytest.raises(q.Refused, match="producer identity"):
        list(q.feed_events({**entry, "source": "wrong"}))
    with pytest.raises(q.Refused, match="binding mismatch"):
        q.publish_feed(entry, item, b"wrong")
    write(evidence_root / item.evidence_sha256, b"tampered")
    with pytest.raises(q.Refused, match="evidence digest mismatch"):
        list(q.feed_events(entry))


def test_default_off_profile_and_source_boundary(tmp_path: Path) -> None:
    root = folder(tmp_path / "profile")
    cfg = {
        "schema": "camp.action.v1",
        "mode": "qualification",
        "root": str(root),
        "restricted": False,
        "revision": HEAD,
        "owner_receipt": "fixture-owner",
        "qualification_receipts": ["fixture-domain", "fixture-assurance"],
        "ci": [],
        "reviewers": [],
        "review_scans": [],
        "receipts": [],
        "feeds": [],
        "executors": [],
        "wake": None,
        "supervisor": None,
    }
    raw = q.canonical(cfg)
    path = write(root / "profile.json", raw)
    assert q.config(path, q.digest(raw)) == cfg
    with pytest.raises(q.Refused, match="pin"):
        q.config(path, "0" * 64)
    raw = q.canonical({**cfg, "mode": "production"})
    write(path, raw)
    with pytest.raises(q.Refused, match="default off"):
        q.config(path, q.digest(raw))
    raw = q.canonical({**cfg, "ci": [{"repo": q.PRIVATE_REPO, "pr": 2349}]})
    write(path, raw)
    with pytest.raises(q.Refused, match="cross-boundary"):
        q.config(path, q.digest(raw))


def test_supervisor_wait_states_and_boundary(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    root = folder(tmp_path / "camp")
    sr = folder(root / "supervisor")
    ops = folder(root / "camp-ops")
    now = datetime(2026, 12, 12, 3, 1, tzinfo=UTC)
    cycle = "2026-12-12T03Z"
    d = folder(ops / cycle)
    state = {"cycle": cycle, "programme_certified": False, "scan_complete": True}
    write(d / "state.json", q.canonical(state))
    marker = "CAMP WHALE | UTC cycle " + cycle
    latest = {
        "cycle": cycle,
        "at": now.isoformat(),
        "programme_certified": False,
        "status": "WAIT_PUBLICATION",
        "marker": marker,
        "publication_body": marker + "\nfixture",
    }
    write(sr / "latest.json", q.canonical(latest))
    entry = {"root": str(root)}
    items = list(q.supervisor_events(entry, False, HEAD, now=now))
    assert len(items) == 1 and items[0].kind == "CAMP_PUBLICATION"
    assert list(q.supervisor_events(entry, True, HEAD, now=now)) == []
    write(d / "state.json", q.canonical({**state, "heartbeat_publisher": {"id": 1}}))
    assert list(q.supervisor_events(entry, False, HEAD, now=now)) == []
    offer = q.canonical(
        {"restricted": True, "rows": [{"body": "private-never-forward"}]}
    )
    write(d / "offer.json", offer)
    write(
        d / "state.json",
        q.canonical(
            {**state, "active_batch": {"file": "offer.json", "sha256": q.digest(offer)}}
        ),
    )
    write(
        sr / "latest.json",
        q.canonical({**latest, "status": "WAIT_SEMANTIC", "restricted": True}),
    )
    assert list(q.supervisor_events(entry, False, HEAD, now=now)) == []
    items = list(q.supervisor_events(entry, True, HEAD, now=now))
    assert (
        len(items) == 1
        and items[0].kind == "CAMP_SEMANTIC"
        and items[0].evidence_sha256 == q.digest(offer)
    )
    assert b"private-never-forward" not in q.canonical(items[0].as_dict())
    write(d / "offer.json", b"altered")
    with pytest.raises(q.Refused, match="digest mismatch"):
        list(q.supervisor_events(entry, True, HEAD, now=now))


def profile(root: Path, **overrides: Any) -> dict[str, Any]:
    return {
        "schema": "camp.action.v1",
        "mode": "qualification",
        "root": str(root),
        "restricted": False,
        "revision": HEAD,
        "owner_receipt": "fixture-owner",
        "qualification_receipts": ["fixture-domain", "fixture-assurance"],
        "ci": [],
        "reviewers": [],
        "review_scans": [],
        "receipts": [],
        "feeds": [],
        "executors": [],
        "wake": None,
        "supervisor": None,
        **overrides,
    }


def executor_entry(e: q.Executor) -> dict[str, Any]:
    return {
        "role": e.role,
        "executable": str(e.executable),
        "sha256": e.sha256,
        "args": list(e.args),
        "custody": str(e.custody),
        "qualification": e.qualification,
        "timeout": e.timeout,
        "receipt_root": str(e.receipt_root),
        "bindings": [[str(p), sha] for p, sha in e.bindings],
    }


def test_real_dispatch_subprocess_to_action_worker(tmp_path: Path) -> None:
    """Use the actual STEWARD transport, CLI receiver, queue and worker."""
    root = folder(tmp_path / "actions")
    jr = journal(tmp_path)
    state = folder(tmp_path / "dispatch")
    st = (jr / "events.sqlite3").stat()
    e = executor(tmp_path)
    wake = {
        "endpoint": "fixture-role-c",
        "role": "role-c",
        "journal": str(jr),
        "journal_device": st.st_dev,
        "journal_inode": st.st_ino,
        "activation_after": 1,
    }
    cfg = profile(root, wake=[wake], executors=[executor_entry(e)])
    raw = q.canonical(cfg)
    path = write(root / "profile.json", raw)
    script = Path(q.__file__).resolve()
    py = Path(sys.executable).resolve()
    args = (
        "-E",
        "-s",
        "-B",
        str(script),
        "--config",
        str(path),
        "--sha256",
        q.digest(raw),
        "wake",
    )
    endpoint = sd.Endpoint(
        "role-c", wake["endpoint"], py, q.digest(py.read_bytes()), args
    )
    old = os.umask(0o077)
    try:
        with sd.source(jr) as events, sd.ledger(state) as db:
            sd.register(db, events, endpoint, after=1)
            assert sd.tick(db, events, endpoint, time.time()) == "DELIVERED"
            assert db.execute("select cursor from routes").fetchone()[0] == 2
    finally:
        os.umask(old)
    queue = q.Queue(root, False)
    assert queue.counts() == {"PENDING": 1}
    # In-process CLI exercises the same exact worker path and durable receipt.
    prefix = ["--config", str(path), "--sha256", q.digest(raw)]
    assert q.main([*prefix, "work", "--role", "role-c"]) == 0
    assert queue.counts() == {"DONE": 1}
    assert q.main([*prefix, "status"]) == 0
    assert q.main([*prefix, "poll"]) == 0
    assert q.main([*prefix, "work", "--role", "role-c"]) == 0


def test_cli_emit_poll_and_independent_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io

    root = folder(tmp_path / "actions")
    fd = folder(tmp_path / "feed")
    er = folder(tmp_path / "evidence")
    e = executor(tmp_path, "role-b", mode="bad")
    entry = {
        "directory": str(fd),
        "evidence_root": str(er),
        "source": "producer",
        "kind": "PRODUCER_COMPLETE",
        "role": "role-b",
        "repo": q.REPO,
    }
    cfg = profile(root, feeds=[entry], executors=[executor_entry(e)])
    raw = q.canonical(cfg)
    path = write(root / "profile.json", raw)
    evidence = b"fixture exact completion evidence"
    ef = write(root / "evidence.bin", evidence)
    item = replace(
        action("PRODUCER_COMPLETE", "producer/terminal-1", "role-b"),
        evidence_sha256=q.digest(evidence),
    )

    class Input:
        buffer = io.BytesIO(q.canonical(item.as_dict()))

    monkeypatch.setattr(q.sys, "stdin", Input())
    prefix = ["--config", str(path), "--sha256", q.digest(raw)]
    assert q.main([*prefix, "emit", "--evidence", str(ef)]) == 0
    assert q.main([*prefix, "poll"]) == 0
    queue = q.Queue(root, False)
    assert queue.counts() == {"PENDING": 1}
    assert q.main([*prefix, "work"]) == 75
    assert queue.counts() == {"UNKNOWN": 1}
    with queue.db() as db:
        attempt = db.execute("select attempt from actions").fetchone()[0]
    receiver = write(root / "receiver.json", b"fixture independent reconciliation")
    rec = {
        "schema": "camp.action.resolution.v1",
        "action_id": item.id,
        "attempt": attempt,
        "outcome": "BLOCKED",
        "owner_receipt": "fixture-owner",
        "independent_receipt": "fixture-assurance",
        "receiver_evidence_sha256": q.digest(receiver.read_bytes()),
    }
    rr = q.canonical(rec)
    rp = write(root / "resolution.json", rr)
    assert (
        q.main(
            [
                *prefix,
                "resolve",
                "--resolution",
                str(rp),
                "--resolution-sha256",
                "0" * 64,
            ]
        )
        == 78
    )
    assert (
        q.main(
            [
                *prefix,
                "resolve",
                "--resolution",
                str(rp),
                "--resolution-sha256",
                q.digest(rr),
                "--evidence",
                str(receiver),
            ]
        )
        == 0
    )
    assert queue.counts() == {"BLOCKED": 1}
    assert "fixture exact completion evidence" not in capsys.readouterr().out


def test_dynamic_exact_review_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packets = folder(tmp_path / "packets")
    round1 = folder(packets / "round1")
    manifest = b"fixture exact manifest"
    m = q.digest(manifest)
    write(round1 / "manifest.tsv", manifest)
    write(
        round1 / "frozen-receipt.json",
        q.canonical({"head": HEAD, "base": BASE, "tree": TREE, "manifest_sha256": m}),
    )
    domain = folder(tmp_path / "domain")
    assurance = folder(tmp_path / "assurance")
    actual = review(tmp_path, "WITHHOLD")
    dest = domain / f"pr2349-{HEAD[:8]}"
    actual.rename(dest)
    response = q.parse((dest / "response.json").read_bytes())
    response["subject_manifest_sha256"] = m
    raw = q.canonical(response)
    write(dest / "response.json", raw)
    t = q.parse((dest / "terminal.json").read_bytes())
    t["manifest_sha256"] = m
    t["response_sha256"] = q.digest(raw)
    write(dest / "terminal.json", q.canonical(t))
    ev = [
        {"type": "thread.started", "thread_id": SESSION},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": raw.decode()},
        },
        {"type": "turn.completed"},
    ]
    write(dest / "events.jsonl", b"\n".join(q.canonical(x) for x in ev))

    def get(path: str) -> dict[str, Any]:
        if "/pulls/" in path:
            return {
                "state": "open",
                "merged": False,
                "head": {"sha": HEAD},
                "base": {"sha": BASE},
            }
        return {"sha": HEAD, "tree": {"sha": TREE}}

    monkeypatch.setattr(q, "gh_get", get)
    entry = {
        "repo": q.REPO,
        "pr": 2349,
        "packet_root": str(packets),
        "domain_root": str(domain),
        "assurance_root": str(assurance),
        "domain_session": SESSION,
        "assurance_session": "01a263c1-7755-7300-a505-ce6abd36bf2e",
    }
    items = list(q.review_events(entry))
    assert len(items) == 1 and items[0].kind == "REVIEW_WITHHOLD"
    cfg = profile(folder(tmp_path / "actions"), review_scans=[entry])
    queue = q.Queue(Path(cfg["root"]), False)
    assert q.poll(queue, cfg)["observed"] == 1
    assert q.current_action(items[0], cfg)
    write(round1 / "manifest.tsv", b"altered")
    result = q.poll(queue, cfg)
    assert (
        result["status"] == "PARTIAL"
        and result["errors"]
        and queue.counts() == {"PENDING": 1}
    )


def test_adoption_exact_landed_blobs_and_disabled_plist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import plistlib

    root = folder(tmp_path / "actions")
    e = executor(tmp_path)
    cfg = profile(root, mode="adopted", executors=[executor_entry(e)])
    raw = q.canonical(cfg)
    path = write(root / "profile.json", raw)
    sha = q.digest(raw)
    subjects = q.source_subjects()
    rec = {
        "schema": "camp.action.adoption.v1",
        "status": "ADOPTED",
        "profile_sha256": sha,
        "release": HEAD,
        "subjects": subjects,
        "owner_receipt": cfg["owner_receipt"],
        "review_receipts": cfg["qualification_receipts"],
        "endpoint_qualifications": {"role-c": e.qualification},
        "exclusive_handover_receipt": "fixture-handover",
    }
    rr = q.canonical(rec)
    rp = write(root / "adoption.json", rr)
    rs = q.digest(rr)
    with pytest.raises(q.Refused, match="cutover receipt required"):
        q.verify_adoption(cfg, sha, None, None)
    with pytest.raises(q.Refused, match="cutover receipt changed"):
        q.verify_adoption(cfg, sha, rp, "0" * 64)
    q.verify_adoption(cfg, sha, rp, rs, verify_live=False)
    base = Path(q.__file__).resolve().parent
    blobs = []
    for name in subjects:
        data = (base / name).read_bytes()
        blob = hashlib.sha1(
            b"blob " + str(len(data)).encode() + b"\0" + data, usedforsecurity=False
        ).hexdigest()
        blobs.append({"path": name, "type": "blob", "sha": blob})

    def get(path: str) -> dict[str, Any]:
        if path.endswith("refs/heads/main") or path.endswith("ref/heads/main"):
            return {"object": {"sha": HEAD}}
        if "/git/commits/" in path:
            return {"sha": HEAD, "tree": {"sha": TREE}}
        if path.endswith(TREE):
            return {
                "truncated": False,
                "tree": [{"path": "scripts", "type": "tree", "sha": BASE}],
            }
        if path.endswith(BASE):
            return {"truncated": False, "tree": blobs}
        raise AssertionError(path)

    monkeypatch.setattr(q, "gh_get", get)
    q.verify_adoption(cfg, sha, rp, rs)
    plist = plistlib.loads(
        q.launch_agent(path, sha, rp, rs, Path(sys.executable), "work", "role-c")
    )
    assert (
        plist["StartInterval"] == 30
        and plist["RunAtLoad"] is False
        and plist["KeepAlive"] is False
    )
    assert plist["ProgramArguments"][-2:] == ["--role", "role-c"]
    blobs[0]["sha"] = "0" * 40
    with pytest.raises(q.Refused, match="deployed bytes"):
        q.verify_adoption(cfg, sha, rp, rs)
    assert q.main(["--config", str(path), "--sha256", sha, "status"]) == 78


def test_ci_detects_job_failure_before_suite_finishes() -> None:
    original = ci_api()

    def active(path: str) -> dict[str, Any]:
        row = original(path)
        if "/actions/runs?" in path:
            row["workflow_runs"][0]["status"] = "in_progress"
            row["workflow_runs"][0]["conclusion"] = None
        return row

    assert q.ci_events(q.REPO, 2349, read_api=active) == q.ci_events(
        q.REPO, 2349, read_api=ci_api()
    )
