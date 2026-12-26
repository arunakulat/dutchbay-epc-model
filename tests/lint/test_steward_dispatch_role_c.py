"""Adversarial tests for the private synthetic Role C qualification transport."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from unittest import mock

import pytest

from scripts.steward_dispatch_role_c import (
    Recipient,
    handle_wake,
    main,
    run_worker_loop,
)

# The recipient looks for its session among all processes of the machine. Each test worker
# imports this file once, so one worker's fake CLI never looks like the recipient of another.
SESSION = str(uuid.uuid4())
MODEL = "gemini-4-neon-medium"
IDENTITY = "role-c-synthetic"
FAKE = r"""
import sys,json,pathlib,time
root=pathlib.Path(__file__).parent
mode=(root/'mode.txt').read_text()
if sys.argv[1:3]==['conversations','list']:
    if mode!='missing':
        print(SESSION+'  12.0 KB  2026-12-10 07:20  '+('running' if mode=='busy' else 'idle')+'  synthetic')
        if mode=='duplicate-list':print(SESSION+'  12.0 KB  2026-12-10 07:20  idle  synthetic')
    sys.exit(0)
assert '--sandbox' in sys.argv and '--mode' in sys.argv and sys.argv[sys.argv.index('--mode')+1]=='plan'
assert '--settings' in sys.argv and sys.argv[sys.argv.index('--effort')+1]=='medium' and '--disable-slash-commands' in sys.argv
with (root/'launches.txt').open('a') as f:f.write('launch\n')
if mode=='crash':
    (root/'started.txt').write_text('started')
    time.sleep(60)
if mode=='nonzero':sys.exit(9)
text=sys.argv[sys.argv.index('-p')+1]
challenge,events=text.split('Challenge: ',1)[1].split(' Requested events: ',1)
c=json.loads(challenge);events=json.loads(events)
f=pathlib.Path.cwd()/'events.json';rows={e['seq']:e for e in json.loads(f.read_text())['events']}
ack={**c,'status':'acknowledged','events':[{'seq':e['seq'],'token':rows[e['seq']]['token']} for e in events]}
if mode=='wrong-token':ack['events'][0]['token']='0'*16
if mode=='wrong-range':ack['through']+=1
sid='00000000-0000-0000-0000-000000000000' if mode=='wrong-session' else SESSION
init={'event':'init','conversation_id':sid,'init':{'model':'wrong' if mode=='wrong-model' else MODEL,'permission_mode':'always-proceed' if mode=='wrong-permission' else 'request-review','cwd':str(pathlib.Path.cwd())}}
print(json.dumps(init),flush=True)
if mode=='missing-terminal':sys.exit(0)
for state in ('ACTIVE','DONE'):
    if mode!='no-read':print(json.dumps({'event':'step_update','step_update':{'conversation_id':SESSION,'step_type':'tool','step_index':2,'state':state,'tool_name':'read_file','tool_info':{'parameters':{'Path':str(f)}}}}),flush=True)
if mode=='extra-tool':print(json.dumps({'event':'step_update','step_update':{'step_type':'tool','state':'DONE','tool_name':'run_command'}}),flush=True)
r={'conversation_id':SESSION,'status':'ERROR' if mode=='error-status' else 'SUCCESS','response':json.dumps(ack)}
if mode=='denied':r['denied_actions']=[{'action':'read_file'}]
print(json.dumps({'event':'result','result':r}),flush=True)
"""


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _private_text(p: Path, text: str) -> Path:
    p.write_text(text)
    p.chmod(0o600)
    return p


@pytest.fixture
def setup(tmp_path):
    root = tmp_path.resolve()
    root.chmod(0o700)
    workspace = root / "workspace"
    workspace.mkdir(mode=0o700)
    fake = root / "agy"
    fake.write_text(
        f"#!/usr/bin/env python3\nSESSION={SESSION!r}\nMODEL={MODEL!r}\n" + FAKE
    )
    fake.chmod(0o700)
    _private_text(root / "mode.txt", "ok")
    fixture = _private_text(
        workspace / "events.json",
        json.dumps(
            {
                "scope": "synthetic-only",
                "events": [
                    {
                        "seq": 101,
                        "kind": "CREATED",
                        "issue": 1714,
                        "token": "1111111111111111",
                    },
                    {
                        "seq": 102,
                        "kind": "EDITED",
                        "issue": 1353,
                        "token": "2222222222222222",
                    },
                    {
                        "seq": 103,
                        "kind": "MONITORING_GAP",
                        "issue": None,
                        "token": "3333333333333333",
                    },
                ],
            }
        ),
    )
    settings = _private_text(
        root / "settings.json",
        json.dumps(
            {
                "toolPermission": "request-review",
                "agentMode": "plan",
                "enableTerminalSandbox": True,
                "allowNonWorkspaceAccess": False,
                "trustedWorkspaces": [str(workspace)],
                "permissions": {
                    "allow": ["read_file(" + str(workspace) + ")"],
                    "ask": [],
                    "deny": [
                        "write_file(*)",
                        "command(*)",
                        "unsandboxed(*)",
                        "read_url(*)",
                        "execute_url(*)",
                        "download_url(*)",
                        "mcp(*)",
                    ],
                },
            }
        ),
    )
    lock = _private_text(root / "recipient.lock", "")
    profile = _private_text(
        root / "profile.json",
        json.dumps(
            {
                "scope": "synthetic-only",
                "root": str(root),
                "identity": IDENTITY,
                "session": SESSION,
                "model": MODEL,
                "effort": "medium",
                "executable": str(fake),
                "executable_sha256": _sha(fake),
                "workspace": str(workspace),
                "settings": str(settings),
                "settings_sha256": _sha(settings),
                "fixture": str(fixture),
                "fixture_sha256": _sha(fixture),
                "custody_lock": str(lock),
            }
        ),
    )
    return Recipient.load(profile, _sha(profile)), root / "q", root


def req(attempt="a", seq=101, after=None, through=None, **overrides):
    kinds = {
        101: ("CREATED", 1714),
        102: ("EDITED", 1353),
        103: ("MONITORING_GAP", None),
    }
    kind, issue = kinds[seq]
    return json.dumps(
        {
            "protocol": 1,
            "role": "role-c",
            "endpoint": IDENTITY,
            "attempt": attempt,
            "after": seq - 1 if after is None else after,
            "through": seq if through is None else through,
            "events": [{"seq": seq, "kind": kind, "issue": issue}],
            "action": "reconcile_read_only",
            **overrides,
        }
    )


def enqueue(r, q, raw):
    with mock.patch("scripts.steward_dispatch_role_c.subprocess.Popen"):
        return handle_wake(raw, recipient=r, queue_dir=q)


def rows(q, sql):
    with sqlite3.connect(q / "role_c_queue.sqlite3") as db:
        return db.execute(sql).fetchall()


def test_actual_delivery_ack_and_distinct_attempt_range_dedup(setup):
    r, q, root = setup
    assert enqueue(r, q, req()) == {
        "protocol": 1,
        "role": "role-c",
        "endpoint": IDENTITY,
        "attempt": "a",
        "status": "accepted",
    }
    assert enqueue(r, q, req("b"))["attempt"] == "b"
    enqueue(r, q, req("a"))
    assert rows(q, "SELECT status FROM wake_queue") == [("ENQUEUED",)]
    assert rows(q, "SELECT attempt FROM wake_attempts ORDER BY attempt") == [
        ("a",),
        ("b",),
    ]
    assert rows(q, "SELECT seq FROM synthetic_acks") == []
    assert run_worker_loop(recipient=r, queue_dir=q) == 0
    assert rows(q, "SELECT status FROM wake_queue") == [("DONE",)]
    assert rows(q, "SELECT seq FROM synthetic_acks") == [(101,)]
    receipt = json.loads(rows(q, "SELECT receipt_json FROM wake_queue")[0][0])
    assert receipt["stream_sha256"] == _sha(q / "stream-1.jsonl")
    assert receipt["acknowledgement"]["events"] == [
        {"seq": 101, "token": "1111111111111111"}
    ]
    enqueue(r, q, req("c"))
    assert run_worker_loop(recipient=r, queue_dir=q) == 0
    assert (root / "launches.txt").read_text().splitlines() == ["launch"]


def test_range_conflict_and_overlap(setup):
    r, q, root = setup
    enqueue(r, q, req("a", 101, after=100, through=102))
    with pytest.raises(ValueError, match="range metadata conflict"):
        enqueue(r, q, req("b", 102, after=100, through=102))
    with pytest.raises(ValueError, match="attempt identity conflict"):
        enqueue(r, q, req("a", 103))
    with pytest.raises(ValueError, match="overlapping"):
        enqueue(r, q, req("b", 102))
    assert rows(q, "SELECT COUNT(*) FROM wake_queue") == [(1,)]


@pytest.mark.parametrize(
    "overrides",
    [
        {"role": "role-a"},
        {"endpoint": "other"},
        {"protocol": True},
        {"after": -1},
        {"through": 100},
        {"events": []},
        {"events": [{"seq": 100, "kind": "CREATED", "issue": 1714}]},
        {"events": [{"seq": 101, "kind": "shell", "issue": 1714}]},
        {"events": [{"seq": 101, "kind": "CREATED", "issue": True}]},
        {"events": [{"seq": 101, "kind": "CREATED", "issue": 1353}]},
        {
            "events": [
                {"seq": 101, "kind": "CREATED", "issue": 1714},
                {"seq": 101, "kind": "CREATED", "issue": 1714},
            ]
        },
    ],
)
def test_invalid_metadata(setup, overrides):
    r, q, _ = setup
    with pytest.raises(ValueError):
        enqueue(r, q, req(**overrides))
    assert not q.exists()


@pytest.mark.parametrize("mode", ["busy", "missing", "duplicate-list"])
def test_native_external_busy_or_unknown(setup, mode):
    r, q, root = setup
    enqueue(r, q, req())
    (root / "mode.txt").write_text(mode)
    assert run_worker_loop(recipient=r, queue_dir=q) == 75
    assert (
        rows(q, "SELECT status FROM wake_queue") == [("ENQUEUED",)]
        and not (root / "launches.txt").exists()
    )


def test_external_custody_lock(setup):
    r, q, root = setup
    enqueue(r, q, req())
    with r.custody_lock.open("r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run_worker_loop(recipient=r, queue_dir=q) == 75
    assert (
        rows(q, "SELECT status FROM wake_queue") == [("ENQUEUED",)]
        and not (root / "launches.txt").exists()
    )


@pytest.mark.parametrize(
    "mode",
    [
        "nonzero",
        "missing-terminal",
        "error-status",
        "wrong-session",
        "wrong-model",
        "wrong-permission",
        "wrong-token",
        "wrong-range",
        "no-read",
        "extra-tool",
        "denied",
    ],
)
def test_terminal_uncertainty_quarantines_and_blocks_overtaking(setup, mode):
    r, q, root = setup
    enqueue(r, q, req())
    enqueue(r, q, req("b", 102))
    (root / "mode.txt").write_text(mode)
    assert run_worker_loop(recipient=r, queue_dir=q) == 75
    assert rows(q, "SELECT status FROM wake_queue ORDER BY id") == [
        ("AMBIGUOUS",),
        ("ENQUEUED",),
    ]
    assert rows(q, "SELECT seq FROM synthetic_acks") == []
    (root / "mode.txt").write_text("ok")
    enqueue(r, q, req("alias"))
    assert run_worker_loop(recipient=r, queue_dir=q) == 75
    assert (root / "launches.txt").read_text().splitlines() == ["launch"]


def test_real_worker_crash_recovery_no_replay(setup):
    r, q, root = setup
    enqueue(r, q, req())
    enqueue(r, q, req("b", 102))
    (root / "mode.txt").write_text("crash")
    script = Path(__file__).resolve().parents[2] / "scripts/steward_dispatch_role_c.py"
    cmd = [
        sys.executable,
        str(script),
        "--qualification-only",
        "--worker-loop",
        "--queue-dir",
        str(q),
        "--profile",
        str(r.profile),
        "--profile-sha256",
        r.profile_sha256,
    ]
    proc = subprocess.Popen(
        cmd,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 12
        while not (root / "started.txt").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (root / "started.txt").exists() and rows(
            q, "SELECT status FROM wake_queue ORDER BY id"
        ) == [("RUNNING",), ("ENQUEUED",)]
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    (root / "mode.txt").write_text("ok")
    assert run_worker_loop(recipient=r, queue_dir=q) == 75
    assert rows(q, "SELECT status FROM wake_queue ORDER BY id") == [
        ("AMBIGUOUS",),
        ("ENQUEUED",),
    ]
    assert rows(q, "SELECT seq FROM synthetic_acks") == [] and (
        root / "launches.txt"
    ).read_text().splitlines() == ["launch"]


@pytest.mark.parametrize("field", ["settings", "fixture", "executable"])
def test_bound_bytes_drift(setup, field):
    r, q, _ = setup
    p = getattr(r, field)
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError, match="drift"):
        enqueue(r, q, req())


def test_symlink_and_production_refused(setup):
    r, q, root = setup
    link = root / "symlink"
    link.symlink_to(r.executable)
    d = json.loads(r.profile.read_text())
    d["executable"] = str(link)
    _private_text(r.profile, json.dumps(d))
    with pytest.raises(ValueError, match="non-symlink"):
        Recipient.load(r.profile, _sha(r.profile))
    assert (
        main(
            [
                "--queue-dir",
                str(q),
                "--profile",
                str(r.profile),
                "--profile-sha256",
                _sha(r.profile),
            ]
        )
        == 1
    )
    assert not q.exists()


def test_legacy_queue_refused(setup):
    r, q, root = setup
    q.mkdir(mode=0o700)
    p = q / "role_c_queue.sqlite3"
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE wake_queue(status TEXT)")
        db.execute("INSERT INTO wake_queue VALUES('RUNNING')")
    p.chmod(0o600)
    old = _sha(p)
    with pytest.raises(ValueError, match="legacy queue"):
        enqueue(r, q, req())
    assert _sha(p) == old and rows(q, "SELECT status FROM wake_queue") == [("RUNNING",)]


def test_actual_external_cli_process_overrides_stale_idle(setup):
    r, q, root = setup
    enqueue(r, q, req())
    # Real external process, intentionally outside the worker lock. A benign
    # synthetic child with the exact native invocation flags simulates the
    # observed provider inventory false-idle defect.
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            "--conversation",
            r.session,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        while r.cli_process_idle() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not r.cli_process_idle()
        assert run_worker_loop(recipient=r, queue_dir=q) == 75
        assert rows(q, "SELECT status FROM wake_queue") == [("ENQUEUED",)]
        assert not (root / "launches.txt").exists()
    finally:
        proc.terminate()
        proc.wait(timeout=5)
