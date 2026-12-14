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


def trusted_python(directory: Path) -> Path:
    """Create an owner-only 0o700 launcher so hosted CI's 0o775 toolcache Python satisfies Endpoint.verify()."""
    import shlex

    launcher = directory.resolve() / "trusted-python"
    launcher.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    launcher.chmod(0o700)
    return launcher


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
if mode=='stop-hang':
 p=pathlib.Path(sys.argv[2])/'started.pid';p.write_text(str(os.getpid()));p.chmod(0o600);time.sleep(30)
if mode=='bad':print('{}');sys.exit(0)
assert 'GH_TOKEN' not in os.environ
identity=dict(action_id=x['action_id'],attempt=x['attempt'],evidence_sha256=x['action']['evidence_sha256'],status='DONE')
base=pathlib.Path(sys.argv[2]);attempt=x['attempt']
source=b'fixture actual terminal source receipt'
def write(name,data):
 p=base/name;p.write_bytes(data);p.chmod(0o600)
evidence=dict(schema='camp.action.receiver-evidence.v1',**identity,receipt_ref='fixture-reconciled',source_receipt_sha256=hashlib.sha256(source).hexdigest())
eraw=json.dumps(evidence,sort_keys=True,separators=(',',':')).encode()
result=dict(schema='camp.action.result.v2',**identity,receiver_evidence_sha256=hashlib.sha256(eraw).hexdigest(),receipt_ref='fixture-reconciled')
raw=json.dumps(result,sort_keys=True,separators=(',',':')).encode()
if mode!='missing-result':
 write(attempt+'.json',raw)
if mode!='missing-evidence':
 write(attempt+'.evidence.json',eraw)
if mode!='missing-source':
 write(attempt+'.source-receipt.bin',source if mode!='changed-source' else b'changed')
print(json.dumps({'protocol':1,'action_id':x['action_id'],'attempt':x['attempt'],'evidence_sha256':x['action']['evidence_sha256'],'status':'DONE','result_sha256':hashlib.sha256(raw).hexdigest()}))
""")
    script.chmod(0o600)
    py = trusted_python(root)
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


def resolution_fixture(
    tmp_path: Path, e: q.Executor, item: q.Action, attempt: str, status: str
) -> dict[str, Any]:
    identity = dict(
        action_id=item.id,
        attempt=attempt,
        evidence_sha256=item.evidence_sha256,
        status=status,
    )
    source = b"fixture independently observed terminal outcome"
    evidence = q.canonical(
        dict(
            schema="camp.action.receiver-evidence.v1",
            **identity,
            receipt_ref="fixture-observation",
            source_receipt_sha256=q.digest(source),
        )
    )
    result = q.canonical(
        dict(
            schema="camp.action.result.v2",
            **identity,
            receipt_ref="fixture-observation",
            receiver_evidence_sha256=q.digest(evidence),
        )
    )
    write(e.receipt_root / (attempt + ".json"), result)
    write(e.receipt_root / (attempt + ".evidence.json"), evidence)
    write(e.receipt_root / (attempt + ".source-receipt.bin"), source)
    reg: dict[str, Any] = dict(
        action_id=item.id,
        attempt=attempt,
        outcome=status,
        receiver_root=str(e.receipt_root),
    )
    bound = {
        **identity,
        "result_sha256": q.digest(result),
        "receiver_evidence_sha256": q.digest(evidence),
        "source_receipt_sha256": q.digest(source),
    }
    for role in ("owner", "assurance"):
        raw = q.canonical(
            dict(
                schema="camp.action.resolution-authority.v1",
                role=role,
                decision="AUTHORIZE_TERMINAL_RECONCILIATION",
                authority_ref="fixture-" + role,
                **bound,
            )
        )
        path = write(tmp_path / (attempt + "-" + role + ".json"), raw)
        reg[role] = {"path": str(path), "sha256": q.digest(raw)}
    return reg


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
    assert q.work_once(queue, ea, lambda _: True) == "WAITING_DEPENDENCY"
    queue.enqueue(before)
    assert q.work_once(queue, executor(tmp_path, "role-b"), lambda _: True) == "DONE"
    assert q.work_once(queue, ea, lambda _: True) == "DONE"


@pytest.mark.parametrize(
    "mode",
    [
        "bad",
        "hang",
        "missing-result",
        "missing-evidence",
        "missing-source",
        "changed-source",
    ],
)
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
    with pytest.raises(q.Refused, match="bound receiver"):
        queue.resolve_unknown(item.id, row[0], "DONE", "7" * 64)
    proof = resolution_fixture(tmp_path, e, item, row[0], "DONE")
    queue.resolve_unknown(item.id, row[0], "DONE", proof, executor=e)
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
    with pytest.raises(q.Refused, match="cannot be replayed"):
        queue.resolve_unknown(item.id, claimed[1], "PENDING", "2" * 64)
    e = executor(tmp_path, mode="bad")
    proof = resolution_fixture(tmp_path, e, item, claimed[1], "BLOCKED")
    queue.resolve_unknown(item.id, claimed[1], "BLOCKED", proof, executor=e)
    assert queue.counts() == {"BLOCKED": 1}


def test_stale_and_transient_source_failure(queue: q.Queue, tmp_path: Path) -> None:
    item = action()
    queue.enqueue(item)
    e = executor(tmp_path)

    def fail(_: q.Action) -> bool:
        raise OSError("fixture")

    assert q.work_once(queue, e, fail) == "DEFERRED"
    assert queue.counts() == {"PENDING": 1}
    assert q.work_once(queue, e, lambda _: False) == "IDLE"
    with queue.db() as db, queue.transaction(db):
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
    script = trusted_python(state)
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
            "activation_after": 1,
        },
        "revision": HEAD,
    }
    assert q.current_action(item, cfg)
    assert q.current_action(item, {**cfg, "revision": BASE})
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
                "event": "pull_request",
                "pull_requests": [
                    {"number": 2349, "head": {"sha": HEAD}, "base": {"sha": BASE}}
                ],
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
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": raw.decode()},
        },
        {"type": "turn.completed"},
    ]
    stream = b"\n".join(q.canonical(x) for x in events)
    write(root / "events.jsonl", stream)
    terminal = q.parse((root / "terminal.json").read_bytes())
    terminal["events_sha256"] = q.digest(stream)
    write(root / "terminal.json", q.canonical(terminal))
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
        "schema": "camp.action.v2",
        "mode": "qualification",
        "root": str(root),
        "restricted": False,
        "checkpoint": None,
        "outcome_authorities": {},
        "revision": HEAD,
        "owner_receipt": "fixture-owner",
        "qualification_receipts": ["fixture-domain", "fixture-assurance"],
        "ci": [],
        "reviewers": [],
        "review_scans": [],
        "receipts": [],
        "feeds": [],
        "executors": [],
        "resolutions": [],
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
        "schema": "camp.action.v2",
        "mode": "qualification",
        "root": str(root),
        "restricted": False,
        "checkpoint": None,
        "outcome_authorities": {},
        "revision": HEAD,
        "owner_receipt": "fixture-owner",
        "qualification_receipts": ["fixture-domain", "fixture-assurance"],
        "ci": [],
        "reviewers": [],
        "review_scans": [],
        "receipts": [],
        "feeds": [],
        "executors": [],
        "resolutions": [],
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
    script = tmp_path / "fixture-receiver.py"
    script.write_text("""import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from scripts import camp_action_queue as q
req=json.load(sys.stdin)
queue=q.Queue(Path(sys.argv[2]),False)
print(json.dumps(queue.wake(req,endpoint=sys.argv[3],role='role-c',journal=Path(sys.argv[4]),revision=sys.argv[5],activation_after=1)))
""")
    script.chmod(0o600)
    py = trusted_python(state)
    args = (
        "-E",
        "-s",
        "-B",
        str(script),
        str(Path(q.__file__).resolve().parents[1]),
        str(root),
        wake["endpoint"],
        str(jr),
        HEAD,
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
    assert q.main([*prefix, "work", "--role", "role-c"]) == 78
    assert queue.counts() == {"PENDING": 1}
    assert q.work_once(queue, e, lambda item: q.current_action(item, cfg)) == "DONE"
    assert queue.counts() == {"DONE": 1}
    assert q.main([*prefix, "status"]) == 78
    assert q.main([*prefix, "poll"]) == 0
    assert q.main([*prefix, "work", "--role", "role-c"]) == 78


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
    assert q.main([*prefix, "emit", "--evidence", str(ef)]) == 78
    q.publish_feed(entry, item, ef.read_bytes())
    assert q.main([*prefix, "poll"]) == 0
    assert not (root / "actions.sqlite3").exists()
    assert not (root.parent / ("." + root.name + ".action-checkpoint")).exists()
    queue = q.Queue(root, False)
    queue.enqueue(item)
    assert queue.counts() == {"PENDING": 1}
    assert q.main([*prefix, "work"]) == 78
    assert q.work_once(queue, e, lambda item: q.current_action(item, cfg)) == "UNKNOWN"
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
        == 78
    )
    proof = resolution_fixture(tmp_path, e, item, attempt, "BLOCKED")
    queue.resolve_unknown(item.id, attempt, "BLOCKED", proof, executor=e)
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
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": raw.decode()},
        },
        {"type": "turn.completed"},
    ]
    stream = b"\n".join(q.canonical(x) for x in ev)
    write(dest / "events.jsonl", stream)
    t["events_sha256"] = q.digest(stream)
    write(dest / "terminal.json", q.canonical(t))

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
    anchor = folder(tmp_path / "independent-anchor")
    st = anchor.stat()
    _, registered = outcome_authority_fixture(tmp_path)
    cfg = profile(
        root,
        mode="adopted",
        outcome_authorities={"role-c": registered},
        executors=[executor_entry(e)],
        checkpoint={
            "root": str(anchor),
            "device": st.st_dev,
            "inode": st.st_ino,
            "epoch": "a" * 32,
            "custody_receipt": "fixture-independent-custody",
        },
    )
    malformed = {**cfg, "executors": [{**executor_entry(e), "sha256": "0" * 64}]}
    with pytest.raises(ValueError, match="digest mismatch"):
        q.validate_profile(malformed)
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
    body = q.adoption_authority_body(cfg, sha, rec)
    rec["owner_authorization"] = {
        "comment_id": 123,
        "body_sha256": q.digest(body.encode()),
    }
    owner = {
        "id": 123,
        "author_association": "OWNER",
        "user": {"id": 160489},
        "issue_url": f"https://api.github.com/repos/{q.REPO}/issues/2343",
        "body": body,
    }
    monkeypatch.setattr(q, "gh_get", lambda path: owner)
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
        if path.endswith("/issues/comments/123"):
            return owner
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


def test_dependency_identity_is_order_independent(queue: q.Queue) -> None:
    p = action("PRODUCER_COMPLETE", "producer/first", "role-b")
    q2 = action("PRODUCER_COMPLETE", "producer/second", "role-b")
    release = action("DEPENDENCY_RELEASE", "release/x", "role-a", (p.id, q2.id))
    reverse = replace(release, dependencies=(q2.id, p.id))
    assert queue.enqueue(release) == queue.enqueue(reverse)
    assert queue.counts() == {"PENDING": 1}


@pytest.mark.parametrize("corruption", ["edge", "bare-done"])
def test_corrupt_prerequisite_refused(queue: q.Queue, corruption: str) -> None:
    p = action("PRODUCER_COMPLETE", "producer/first", "role-b")
    release = action("DEPENDENCY_RELEASE", "release/x", "role-a", (p.id,))
    queue.enqueue(p)
    queue.enqueue(release)
    with queue.db() as db:
        if corruption == "edge":
            db.execute("DELETE FROM dependencies WHERE action_id=?", (release.id,))
        else:
            db.execute("UPDATE actions SET status='DONE' WHERE id=?", (p.id,))
        with pytest.raises(
            q.Refused, match="dependency edges|terminal attempt|checkpoint mismatch"
        ):
            queue.claim(db, "role-a")


def test_stale_dependency_is_visible(queue: q.Queue, tmp_path: Path) -> None:
    p = action("PRODUCER_COMPLETE", "producer/first", "role-b")
    release = action("DEPENDENCY_RELEASE", "release/x", "role-a", (p.id,))
    queue.enqueue(p)
    queue.enqueue(release)
    assert q.work_once(queue, executor(tmp_path, "role-b"), lambda _: False) == "STALE"
    assert (
        q.work_once(queue, executor(tmp_path, "role-a"), lambda _: True)
        == "DEPENDENCY_BLOCKED"
    )
    assert queue.counts() == {"BLOCKED": 1, "STALE": 1}


def test_unrelated_ci_run_cannot_retire_pr_failure() -> None:
    source = ci_api()

    def read(path: str) -> dict[str, Any]:
        response = source(path)
        if "/actions/runs?" in path:
            original = response["workflow_runs"][0]
            response["workflow_runs"].append(
                {
                    **original,
                    "id": 12,
                    "event": "push",
                    "pull_requests": [],
                    "conclusion": "success",
                }
            )
            response["total_count"] = 2
        return response

    assert q.ci_events(q.REPO, 2349, read_api=read) == q.ci_events(
        q.REPO, 2349, read_api=ci_api()
    )


def test_event_stream_digest_is_mandatory(tmp_path: Path) -> None:
    root = review(tmp_path, "WITHHOLD")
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
    assert q.reviewer_event(root, **args) is not None
    stream = (root / "events.jsonl").read_bytes()
    write(
        root / "events.jsonl",
        stream.replace(b'"item.completed"', b'"item.completed" ', 1),
    )
    with pytest.raises(q.Refused, match="terminal"):
        q.reviewer_event(root, **args)
    write(root / "events.jsonl", stream)
    t = q.parse((root / "terminal.json").read_bytes())
    t.pop("events_sha256")
    write(root / "terminal.json", q.canonical(t))
    with pytest.raises(q.Refused, match="terminal"):
        q.reviewer_event(root, **args)


def test_stop_during_revalidation_never_spawns(
    queue: q.Queue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = action()
    queue.enqueue(item)
    e = executor(tmp_path)

    def spawn(*a: Any, **kw: Any) -> Any:
        pytest.fail("recipient spawned after STOP")

    monkeypatch.setattr(q.subprocess, "Popen", spawn)
    monkeypatch.setattr(q, "STOP", True)
    with pytest.raises(q.NotStarted):
        q.run_executor(e, item, "a" * 32)
    monkeypatch.setattr(q, "STOP", False)

    def stop(_: q.Action) -> bool:
        monkeypatch.setattr(q, "STOP", True)
        return True

    assert q.work_once(queue, e, stop) == "DEFERRED"
    assert queue.counts() == {"PENDING": 1}


def test_external_checkpoint_refuses_stale_sqlite_backup(
    queue: q.Queue, tmp_path: Path
) -> None:
    item = action()
    queue.enqueue(item)
    old = tmp_path / "old.sqlite3"
    with queue.db() as db, sqlite3.connect(old) as dest:
        db.backup(dest)
    assert q.work_once(queue, executor(tmp_path), lambda _: True) == "DONE"
    old.chmod(0o600)
    os.replace(old, queue.root / "actions.sqlite3")
    with pytest.raises(q.Refused, match="checkpoint mismatch"):
        with queue.db() as db:
            queue.claim(db, "role-c")


def test_checkpoint_ahead_after_commit_failure_blocks_reopen(
    queue: q.Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = action()
    queue.enqueue(item)
    original = queue.append_checkpoint

    def interrupted(db: sqlite3.Connection, prior: dict[str, Any] | None) -> None:
        original(db, prior)
        raise OSError("fixture commit lost after external checkpoint")

    monkeypatch.setattr(queue, "append_checkpoint", interrupted)
    with queue.db() as db, pytest.raises(OSError):
        queue.claim(db, "role-c")
    with pytest.raises(q.Refused, match="checkpoint mismatch"):
        queue.counts()


def test_missing_anchor_refuses_existing_queue(queue: q.Queue) -> None:
    queue.enqueue(action())
    queue.journal_path.rename(queue.anchor / "retained.jsonl")
    with pytest.raises(q.Refused, match="pair incomplete"):
        queue.counts()


def test_mismatched_resolution_authority_refuses(
    queue: q.Queue, tmp_path: Path
) -> None:
    item = action()
    queue.enqueue(item)
    e = executor(tmp_path, mode="bad")
    assert q.work_once(queue, e, lambda _: True) == "UNKNOWN"
    with queue.db() as db:
        attempt = db.execute("SELECT attempt FROM actions").fetchone()[0]
    proof = resolution_fixture(tmp_path, e, item, attempt, "DONE")
    path = Path(proof["assurance"]["path"])
    raw = q.parse(path.read_bytes())
    raw["attempt"] = "a" * 32
    changed = q.canonical(raw)
    write(path, changed)
    proof["assurance"]["sha256"] = q.digest(changed)
    with pytest.raises(q.Refused, match="authority bytes"):
        queue.resolve_unknown(item.id, attempt, "DONE", proof, executor=e)
    assert queue.counts() == {"UNKNOWN": 1}


def test_receiver_source_loss_prevents_dependent_claim(
    queue: q.Queue, tmp_path: Path
) -> None:
    first = action("PRODUCER_COMPLETE", "producer/first", "role-b")
    second = action("DEPENDENCY_RELEASE", "release/a", "role-a", (first.id,))
    queue.enqueue(first)
    queue.enqueue(second)
    e = executor(tmp_path, "role-b")
    assert q.work_once(queue, e, lambda _: True) == "DONE"
    with queue.db() as db:
        attempt = db.execute(
            "SELECT attempt FROM actions WHERE id=?", (first.id,)
        ).fetchone()[0]
    (e.receipt_root / (attempt + ".source-receipt.bin")).unlink()
    with pytest.raises((q.Refused, OSError)):
        q.work_once(queue, executor(tmp_path, "role-a"), lambda _: True)
    assert queue.counts() == {"DONE": 1, "PENDING": 1}


def test_replacement_lineage_and_visible_missing_dependency(
    queue: q.Queue, tmp_path: Path
) -> None:
    first = action("PRODUCER_COMPLETE", "producer/old", "role-b")
    gate = action("DEPENDENCY_RELEASE", "gate/stable", "role-a", (first.id,))
    queue.enqueue(gate)
    report = queue.status_report()
    assert report["unresolved"][0]["dependencies"] == [
        {"id": first.id, "status": "MISSING"}
    ]
    queue.enqueue(first)
    assert q.work_once(queue, executor(tmp_path, "role-b"), lambda _: False) == "STALE"
    ea = executor(tmp_path, "role-a")
    assert q.work_once(queue, ea, lambda _: True) == "DEPENDENCY_BLOCKED"
    second = action("PRODUCER_COMPLETE", "producer/new", "role-b")
    queue.enqueue(second)
    replacement = replace(gate, dependencies=(second.id,), evidence_sha256="a" * 64)
    with pytest.raises(q.Refused, match="replacement lineage"):
        queue.enqueue(replacement)
    replacement = replace(replacement, replaces=gate.id)
    queue.enqueue(replacement)
    assert (
        q.work_once(
            queue, executor(tmp_path, "role-b", "missing-source"), lambda _: True
        )
        == "UNKNOWN"
    )
    # No dependency release from an unresolved replacement prerequisite.
    assert q.work_once(queue, ea, lambda _: True) == "WAITING_DEPENDENCY"
    with queue.db() as db:
        assert (
            db.execute(
                "SELECT replacement FROM replacements WHERE prior=?", (gate.id,)
            ).fetchone()[0]
            == replacement.id
        )
    assert any(
        x["id"] == gate.id and x["replacement"] == replacement.id
        for x in queue.status_report()["unresolved"]
    )


def test_accepted_wake_changed_payload_is_unknown_barrier(
    queue: q.Queue, tmp_path: Path
) -> None:
    jr = journal(tmp_path)
    st = (jr / "events.sqlite3").stat()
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
    queue.wake(
        req,
        endpoint="fixture",
        role="role-c",
        journal=jr,
        revision=HEAD,
        activation_after=1,
    )
    with sqlite3.connect(jr / "events.sqlite3") as db:
        db.execute("UPDATE events SET payload='changed' WHERE seq=2")
    cfg = profile(
        queue.root,
        wake=[
            {
                "role": "role-c",
                "endpoint": "fixture",
                "journal": str(jr),
                "journal_device": st.st_dev,
                "journal_inode": st.st_ino,
                "activation_after": 1,
            }
        ],
    )
    e = executor(tmp_path)
    assert q.work_once(queue, e, lambda item: q.current_action(item, cfg)) == "UNKNOWN"
    queue.enqueue(action())
    with pytest.raises(q.Refused, match="overtaking"):
        q.work_once(queue, e, lambda _: True)
    assert queue.counts() == {"PENDING": 1, "UNKNOWN": 1}


def test_provisioned_queue_cannot_reinitialize_after_both_files_lost(
    queue: q.Queue,
) -> None:
    queue.enqueue(action())
    (queue.root / "actions.sqlite3").unlink()
    queue.journal_path.unlink()
    with pytest.raises(q.Refused, match="pair incomplete"):
        queue.counts()


def test_live_child_stop_reaps_process_group(
    queue: q.Queue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    queue.enqueue(action())
    e = executor(tmp_path, mode="stop-hang")
    marker = e.receipt_root / "started.pid"
    monkeypatch.setattr(q, "STOP", False)
    observed = []

    def stop_child():
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if marker.exists():
                text = marker.read_text()
                if text.isdigit():
                    observed.append(int(text))
                    q.STOP = True
                    return
            time.sleep(0.01)

    watcher = threading.Thread(target=stop_child)
    watcher.start()
    try:
        assert q.work_once(queue, e, lambda _: True) == "UNKNOWN"
    finally:
        watcher.join(timeout=4)
        q.STOP = False
    assert len(observed) == 1
    with pytest.raises(ProcessLookupError):
        os.kill(observed[0], 0)
    assert queue.counts() == {"UNKNOWN": 1}


def test_changed_same_wake_range_cannot_be_redelivered(
    queue: q.Queue, tmp_path: Path
) -> None:
    jr = journal(tmp_path)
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
    queue.wake(
        req,
        endpoint="fixture",
        role="role-c",
        journal=jr,
        revision=HEAD,
        activation_after=1,
    )
    with sqlite3.connect(jr / "events.sqlite3") as db:
        db.execute("UPDATE events SET payload='different body' WHERE seq=2")
    with pytest.raises(q.Refused, match="conflicting source evidence"):
        queue.wake(
            {**req, "attempt": "9" * 64},
            endpoint="fixture",
            role="role-c",
            journal=jr,
            revision=BASE,
            activation_after=1,
        )
    assert queue.counts() == {"PENDING": 1}


def test_historical_pr_base_cannot_mask_current_failure() -> None:
    source = ci_api()

    def read(path: str) -> dict[str, Any]:
        response = source(path)
        if "/actions/runs?" in path:
            original = response["workflow_runs"][0]
            response["workflow_runs"].append(
                {
                    **original,
                    "id": 99,
                    "conclusion": "success",
                    "pull_requests": [
                        {"number": 2349, "head": {"sha": HEAD}, "base": {"sha": TREE}}
                    ],
                }
            )
            response["total_count"] = 2
        return response

    assert q.ci_events(q.REPO, 2349, read_api=read) == q.ci_events(
        q.REPO, 2349, read_api=ci_api()
    )


def test_no_alternate_release_before_predecessor_blocks(queue: q.Queue) -> None:
    first = action("PRODUCER_COMPLETE", "producer/missing", "role-b")
    gate = action("DEPENDENCY_RELEASE", "gate/one", "role-a", (first.id,))
    queue.enqueue(gate)
    alternate = replace(gate, evidence_sha256="1" * 64)
    with pytest.raises(q.Refused, match="replacement lineage"):
        queue.enqueue(alternate)


def test_deferred_wake_prevents_overtaking(queue: q.Queue, tmp_path: Path) -> None:
    wake = action("STEWARD_WAKE", "steward-dispatch")
    queue.enqueue(wake)
    queue.enqueue(action())
    e = executor(tmp_path)

    def stale(_: q.Action) -> bool:
        raise q.Refused("source stale")

    assert q.work_once(queue, e, stale) == "DEFERRED"
    assert q.work_once(queue, e, lambda _: True) == "WAITING_ACCEPTED_WAKE"


def test_extensionless_and_relative_program_pins(tmp_path: Path) -> None:
    e = executor(tmp_path)
    original = e.bindings[0][0]
    program = write(original.with_name("extensionless"), original.read_bytes())
    candidate = replace(e, args=(str(program), *e.args[1:]))
    with pytest.raises(q.Refused, match="bound absolute program"):
        candidate.verify()
    pinned = replace(candidate, bindings=((program, q.digest(program.read_bytes())),))
    pinned.verify()
    with pytest.raises(q.Refused, match="bound absolute program"):
        replace(pinned, args=("extensionless", *e.args[1:])).verify()
    with pytest.raises(q.Refused, match="bound absolute program"):
        replace(pinned, args=("-c", "print(1)")).verify()
    write(program, b"changed")
    with pytest.raises(q.Refused, match="dependency changed"):
        pinned.verify()


def test_unstarted_missing_dependency_can_be_explicitly_replaced(
    queue: q.Queue, tmp_path: Path
) -> None:
    old = action("PRODUCER_COMPLETE", "producer/never", "role-b")
    new = action("PRODUCER_COMPLETE", "producer/replacement", "role-b")
    gate = action("DEPENDENCY_RELEASE", "gate/missing", "role-a", (old.id,))
    queue.enqueue(gate)
    alternate = replace(gate, dependencies=(new.id,), replaces=gate.id)
    queue.enqueue(alternate)
    queue.enqueue(old)
    queue.enqueue(new)
    e = executor(tmp_path, "role-b")
    assert q.work_once(queue, e, lambda _: True) == "DONE"
    assert q.work_once(queue, e, lambda _: True) == "DONE"
    ea = executor(tmp_path, "role-a")
    assert q.work_once(queue, ea, lambda _: True) == "DONE"
    assert q.work_once(queue, ea, lambda _: True) == "IDLE"
    assert queue.counts() == {"BLOCKED": 1, "DONE": 3}
    with pytest.raises(q.Refused, match="replacement lineage"):
        queue.enqueue(replace(gate, evidence_sha256="a" * 64))


def outcome_authority_fixture(tmp_path: Path) -> tuple[Any, dict[str, Any]]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    root = folder(tmp_path / "outcome-attestations")
    key = Ed25519PrivateKey.generate()
    st = root.stat()
    return key, dict(
        root=str(root),
        device=st.st_dev,
        inode=st.st_ino,
        identity="isolated-fixture-authority",
        public_key=key.public_key().public_bytes_raw().hex(),
    )


def test_adopted_credit_requires_independent_signature(tmp_path: Path) -> None:
    key, authority = outcome_authority_fixture(tmp_path)
    root = folder(tmp_path / "adopted-queue")
    anchor = folder(tmp_path / "adopted-checkpoint")
    st = anchor.stat()
    queue = q.Queue(
        root,
        False,
        mode="adopted",
        checkpoint={
            "root": str(anchor),
            "device": st.st_dev,
            "inode": st.st_ino,
            "epoch": "b" * 32,
            "custody_receipt": "fixture-independent-custody",
        },
        outcome_authorities={"role-c": authority},
    )
    with queue.db(provision=True):
        pass
    item = action()
    queue.enqueue(item)
    executor_ = executor(tmp_path)
    assert q.work_once(queue, executor_, lambda _: True) == "UNKNOWN"
    assert queue.counts() == {"UNKNOWN": 1}
    with queue.db() as db:
        attempt = db.execute("select attempt from actions").fetchone()[0]
    # Reconcile in separate fixture directory; preserve original receiver bytes.
    recovery = replace(executor_, receipt_root=folder(tmp_path / "recovery"))
    reg = resolution_fixture(tmp_path, recovery, item, attempt, "DONE")
    receipt = q.receiver_result(recovery.receipt_root, item, attempt, "DONE")
    expected = q.outcome_payload(item, attempt, receipt, authority["identity"])
    attestation = Path(authority["root"]) / (
        attempt + "." + receipt["result_sha256"] + ".outcome.json"
    )
    write(attestation, q.canonical({"payload": expected, "signature": "0" * 128}))
    with pytest.raises(q.Refused, match="signature invalid"):
        queue.resolve_unknown(item.id, attempt, "DONE", reg, executor=executor_)
    assert queue.counts() == {"UNKNOWN": 1}
    write(
        attestation,
        q.canonical(
            {"payload": expected, "signature": key.sign(q.canonical(expected)).hex()}
        ),
    )
    assert queue.authoritative_outcome(item, attempt, receipt) == q.digest(
        attestation.read_bytes()
    )
    with pytest.raises(q.Refused, match="subject mismatch"):
        queue.authoritative_outcome(
            replace(item, evidence_sha256="a" * 64), attempt, receipt
        )
    genuine = attestation.read_bytes()
    altered = q.parse(genuine)
    altered["payload"]["action"]["restricted"] = 0
    write(attestation, q.canonical(altered))
    with pytest.raises(q.Refused, match="subject mismatch"):
        queue.authoritative_outcome(item, attempt, receipt)
    write(attestation, genuine)
    queue.resolve_unknown(item.id, attempt, "DONE", reg, executor=executor_)
    assert queue.counts() == {"DONE": 1}
    with queue.db() as db:
        saved = q.parse(db.execute("select receipt from actions").fetchone()[0])
        queue.verify_done(item, attempt, saved, reconciled=True)
    attestation.unlink()
    with pytest.raises((q.Refused, OSError)):
        queue.verify_done(item, attempt, saved, reconciled=True)


def test_outcome_registration_rejects_invalid_public_points(tmp_path: Path) -> None:
    _, registration = outcome_authority_fixture(tmp_path)
    queue_root = folder(tmp_path / "queue")
    q.validate_outcome_authorities({"role-c": registration}, queue_root)
    for invalid in (
        (1).to_bytes(32, "little").hex(),
        "00" * 32,
        (2**255 - 19).to_bytes(32, "little").hex(),
    ):
        with pytest.raises(q.Refused, match="invalid independent outcome"):
            q.validate_outcome_authorities(
                {"role-c": {**registration, "public_key": invalid}}, queue_root
            )


def test_executor_program_pin_does_not_depend_on_basename(tmp_path: Path) -> None:
    e = executor(tmp_path)
    alias = write(tmp_path / "renamed-recipient", b"synthetic executable fixture")
    alias.chmod(0o700)
    candidate = replace(e, executable=alias, sha256=q.digest(alias.read_bytes()))
    candidate.verify()
    for args in (("-c", "literal"), ("extensionless",)):
        with pytest.raises(q.Refused, match="bound absolute program"):
            replace(candidate, args=args).verify()


def test_completed_wake_cannot_replay_after_endpoint_change(
    queue: q.Queue, tmp_path: Path
) -> None:
    jr = journal(tmp_path)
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
    queue.wake(req, endpoint="fixture", role="role-c", journal=jr, revision=HEAD)
    assert q.work_once(queue, executor(tmp_path), lambda _: True) == "DONE"
    with pytest.raises(q.Refused, match="overlap"):
        queue.wake(
            {**req, "endpoint": "replacement", "attempt": "9" * 64},
            endpoint="replacement",
            role="role-c",
            journal=jr,
            revision=BASE,
        )
    assert queue.counts() == {"DONE": 1}


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o400])
def test_unsafe_custody_refused_at_profile_and_worker(
    tmp_path: Path, queue: q.Queue, mode: int
) -> None:
    e = executor(tmp_path)
    e.custody.chmod(mode)
    queue.enqueue(action())
    with pytest.raises(q.Refused, match="custody lock"):
        e.verify()
    with pytest.raises(q.Refused, match="custody lock"):
        with q.lock(e.custody, create=False):
            pytest.fail("unsafe custody acquired")
    with pytest.raises(q.Refused, match="custody lock"):
        q.work_once(queue, e, lambda _: True)
    assert queue.counts() == {"PENDING": 1}


def test_custody_validation_never_creates_missing_registered_lock(
    tmp_path: Path,
) -> None:
    e = executor(tmp_path)
    e.custody.unlink()
    with pytest.raises(q.Refused, match="custody lock"):
        e.verify()
    with pytest.raises(q.Refused, match="custody lock"):
        with q.lock(e.custody, create=False):
            pytest.fail("missing custody acquired")
    assert not e.custody.exists()
    target = write(e.custody.with_name("target"), b"")
    e.custody.symlink_to(target)
    with pytest.raises(q.Refused, match="custody lock"):
        e.verify()


def test_adopted_wake_rejects_unsafe_custody_before_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e = executor(tmp_path)
    root = folder(tmp_path / "actions")
    anchor = folder(tmp_path / "anchor")
    st = anchor.stat()
    _, authority = outcome_authority_fixture(tmp_path)
    jr = journal(tmp_path)
    jst = (jr / "events.sqlite3").stat()
    cfg = profile(
        root,
        mode="adopted",
        outcome_authorities={"role-c": authority},
        executors=[executor_entry(e)],
        checkpoint={
            "root": str(anchor),
            "device": st.st_dev,
            "inode": st.st_ino,
            "epoch": "a" * 32,
            "custody_receipt": "fixture-independent-custody",
        },
        wake=[
            {
                "endpoint": "fixture",
                "role": "role-c",
                "journal": str(jr),
                "journal_device": jst.st_dev,
                "journal_inode": jst.st_ino,
                "activation_after": 1,
            }
        ],
    )
    raw = q.canonical(cfg)
    path = write(root / "profile.json", raw)
    q.validate_profile(cfg)
    # Busy is distinct from invalid: qualification does not claim the lock.
    with q.lock(e.custody, create=False):
        e.verify()
        q.validate_profile(cfg)
    e.custody.chmod(0o620)
    with pytest.raises(q.Refused, match="custody lock"):
        q.validate_profile(cfg)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("unsafe route reached queue construction")

    monkeypatch.setattr(q, "Queue", forbidden)
    assert q.main(["--config", str(path), "--sha256", q.digest(raw), "wake"]) == 78
    assert not (root / "actions.sqlite3").exists()


@pytest.mark.parametrize("alias", ["same_path", "hardlink"])
def test_worker_custody_rejects_alias_without_claim(
    queue: q.Queue, tmp_path: Path, alias: str
) -> None:
    e = executor(tmp_path)
    internal = write(queue.root / "role-c.worker.lock", b"")
    if alias == "same_path":
        e = replace(e, custody=internal)
    else:
        e.custody.unlink()
        os.link(internal, e.custody)
    queue.enqueue(action())
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        q.verify_worker_custody(queue.root, e.role, e.custody)
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        q.work_once(queue, e, lambda _: True)
    assert queue.counts() == {"PENDING": 1}


@pytest.mark.parametrize("alias", ["same_path", "hardlink"])
def test_adopted_profile_rejects_internal_custody_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias: str
) -> None:
    e = executor(tmp_path)
    root = folder(tmp_path / "actions")
    anchor = folder(tmp_path / "anchor")
    st = anchor.stat()
    _, authority = outcome_authority_fixture(tmp_path)
    jr = journal(tmp_path)
    jst = (jr / "events.sqlite3").stat()
    internal = write(root / "role-c.worker.lock", b"")
    if alias == "same_path":
        e = replace(e, custody=internal)
    else:
        e.custody.unlink()
        os.link(internal, e.custody)
    checkpoint = {
        "root": str(anchor),
        "device": st.st_dev,
        "inode": st.st_ino,
        "epoch": "a" * 32,
        "custody_receipt": "fixture-independent-custody",
    }
    cfg = profile(
        root,
        mode="adopted",
        outcome_authorities={"role-c": authority},
        executors=[executor_entry(e)],
        checkpoint=checkpoint,
        wake=[
            {
                "endpoint": "fixture",
                "role": "role-c",
                "journal": str(jr),
                "journal_device": jst.st_dev,
                "journal_inode": jst.st_ino,
                "activation_after": 1,
            }
        ],
    )
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        q.validate_profile(cfg)
    queue = q.Queue(
        root,
        False,
        mode="adopted",
        checkpoint=checkpoint,
        outcome_authorities={"role-c": authority},
    )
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
    with pytest.raises(q.Refused, match="verified executor custody"):
        queue.wake(req, endpoint="fixture", role="role-c", journal=jr, revision=HEAD)
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        queue.wake(
            req,
            endpoint="fixture",
            role="role-c",
            journal=jr,
            revision=HEAD,
            executor=e,
        )
    raw = q.canonical(cfg)
    path = write(root / "profile.json", raw)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("invalid lock pair reached queue construction")

    monkeypatch.setattr(q, "Queue", forbidden)
    assert q.main(["--config", str(path), "--sha256", q.digest(raw), "wake"]) == 78
    assert not (root / "actions.sqlite3").exists()


@pytest.mark.parametrize("target_kind", ["checkpoint", "poll", "other_worker"])
@pytest.mark.parametrize("alias", ["same_path", "hardlink"])
def test_checkpoint_and_internal_lock_custody_aliases_refused(
    tmp_path: Path, target_kind: str, alias: str
) -> None:
    """External custody aliasing checkpoint.lock, poll.lock, or any worker lock fails closed."""
    e = executor(tmp_path)
    root = folder(tmp_path / "actions")
    anchor = folder(tmp_path / "anchor")
    st = anchor.stat()
    key, authority = outcome_authority_fixture(tmp_path)
    jr = journal(tmp_path)
    jst = (jr / "events.sqlite3").stat()
    checkpoint = {
        "root": str(anchor),
        "device": st.st_dev,
        "inode": st.st_ino,
        "epoch": "c" * 32,
        "custody_receipt": "fixture-independent-custody",
    }
    queue = q.Queue(
        root,
        False,
        mode="adopted",
        checkpoint=checkpoint,
        outcome_authorities={"role-c": authority},
    )
    with queue.db(provision=True):
        pass
    if target_kind == "checkpoint":
        internal = anchor / "checkpoint.lock"
        assert internal.exists()
    elif target_kind == "poll":
        internal = write(root / "poll.lock", b"")
    else:
        internal = write(root / "role-a.worker.lock", b"")

    bad_exec = e
    if alias == "same_path":
        bad_exec = replace(e, custody=internal)
    else:
        hard = folder(tmp_path / f"ext-{target_kind}-{alias}") / "custody"
        os.link(internal, hard)
        bad_exec = replace(e, custody=hard)

    cfg = profile(
        root,
        mode="adopted",
        outcome_authorities={"role-c": authority},
        executors=[executor_entry(bad_exec)],
        checkpoint=checkpoint,
        wake=[
            {
                "endpoint": "fixture",
                "role": "role-c",
                "journal": str(jr),
                "journal_device": jst.st_dev,
                "journal_inode": jst.st_ino,
                "activation_after": 1,
            }
        ],
    )
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        q.validate_profile(cfg)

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
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        queue.wake(
            req,
            endpoint="fixture",
            role="role-c",
            journal=jr,
            revision=HEAD,
            executor=bad_exec,
        )
    assert queue.counts() == {}

    item = action()
    queue.enqueue(item)
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        q.work_once(queue, bad_exec, lambda _: True)
    assert queue.counts() == {"PENDING": 1}

    # Quarantined UNKNOWN resolution also rejects aliased custody before nested db lock.
    failing = executor(tmp_path, mode="bad")
    assert q.work_once(queue, failing, lambda _: True) == "UNKNOWN"
    with queue.db() as db:
        attempt = db.execute(
            "select attempt from actions where id=?", (item.id,)
        ).fetchone()[0]
    recovery = replace(failing, receipt_root=folder(tmp_path / "recovery"))
    reg = resolution_fixture(tmp_path, recovery, item, attempt, "DONE")
    rec_receipt = q.receiver_result(recovery.receipt_root, item, attempt, "DONE")
    payload = q.outcome_payload(item, attempt, rec_receipt, authority["identity"])
    att = (
        Path(authority["root"])
        / f"{attempt}.{rec_receipt['result_sha256']}.outcome.json"
    )
    write(
        att,
        q.canonical(
            {"payload": payload, "signature": key.sign(q.canonical(payload)).hex()}
        ),
    )
    with pytest.raises(q.Refused, match="aliases internal worker lock"):
        queue.resolve_unknown(item.id, attempt, "DONE", reg, executor=bad_exec)
    assert queue.counts() == {"UNKNOWN": 1}


def test_steward_dispatch_strict_json_rejects_float_overflow() -> None:
    with pytest.raises(ValueError, match="nonfinite JSON"):
        sd.strict_json(b'{"x": 1e999}')


def test_group_writable_executable_rejected_like_hosted_toolcache(
    tmp_path: Path,
) -> None:
    e = executor(tmp_path)
    group_writable = folder(tmp_path / "toolcache") / "python3.12"
    group_writable.write_bytes(e.executable.read_bytes())
    group_writable.chmod(0o775)
    assert group_writable.stat().st_mode & 0o020 == 0o020
    bad = replace(
        e,
        executable=group_writable,
        sha256=q.digest(group_writable.read_bytes()),
    )
    with pytest.raises(ValueError, match="trusted non-writable executable required"):
        bad.verify()


def test_batch100_queue_uses_exact_offer_identity_and_lane(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    root = folder(tmp_path / "camp")
    sr = folder(root / "supervisor")
    ops = folder(root / "camp-ops")
    now = datetime(2026, 12, 12, 3, 1, tzinfo=UTC)
    cycle = "2026-12-12T03Z"
    d = folder(ops / cycle)
    latest = {
        "cycle": cycle,
        "at": now.isoformat(),
        "programme_certified": False,
        "status": "WAIT_SEMANTIC",
        "throughput_profile": "batch100",
        "transaction_limit": 100,
        "offered": 100,
        "restricted": True,
    }
    write(sr / "latest.json", q.canonical(latest))

    def set_offer(count: int) -> bytes:
        raw = q.canonical(
            {
                "restricted": True,
                "rows": [{"body": f"private-{i}"} for i in range(count)],
            }
        )
        write(d / "offer.json", raw)
        write(
            d / "state.json",
            q.canonical(
                {
                    "cycle": cycle,
                    "programme_certified": False,
                    "active_batch": {"file": "offer.json", "sha256": q.digest(raw)},
                }
            ),
        )
        return raw

    raw = set_offer(100)
    entry = {"root": str(root)}
    assert list(q.supervisor_events(entry, False, HEAD, now=now)) == []
    items = list(q.supervisor_events(entry, True, HEAD, now=now))
    assert len(items) == 1 and items[0].evidence_sha256 == q.digest(raw)
    assert b"private-" not in q.canonical(items[0].as_dict())
    set_offer(101)
    with pytest.raises(q.Refused, match="packet"):
        list(q.supervisor_events(entry, True, HEAD, now=now))
    set_offer(99)
    with pytest.raises(q.Refused, match="count drift"):
        list(q.supervisor_events(entry, True, HEAD, now=now))
