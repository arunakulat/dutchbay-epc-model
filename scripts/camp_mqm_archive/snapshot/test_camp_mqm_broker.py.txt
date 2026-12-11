"""Synthetic broker and post-startup OS confinement tests."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import socket
import subprocess
import sys
from pathlib import Path

import camp_mqm as core
import camp_mqm_broker as broker
import camp_mqm_probe_launcher as launcher
import camp_mqm_sealed_probe as worker
import pytest

SUBJECT = "1" * 64


def packet():
    prompt = "Synthetic review packet; no real project information."
    return {
        "schema": "camp-mqm.broker-request.v1",
        "request_id": "2" * 32,
        "role": "domain",
        "subject": SUBJECT,
        "provider": "openai",
        "model": "gpt-6.2-sol",
        "prompt": prompt,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "classification": "SYNTHETIC_ONLY",
        "expires_at": (
            dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=2)
        ).isoformat(),
    }


def test_broker_request_and_response_never_authorize():
    p = packet()
    r = broker.prepare_request(p, core.digest(p), "domain", SUBJECT)
    assert not r["provider_call_permitted"] and not r["credential_export_permitted"]
    assert "prompt" not in r
    output = "synthetic model output"
    reply = {
        "schema": "camp-mqm.broker-response.v1",
        "request_sha256": r["request_sha256"],
        "request_id": r["request_id"],
        "role": "domain",
        "subject": SUBJECT,
        "output": output,
        "output_sha256": hashlib.sha256(output.encode()).hexdigest(),
    }
    result = broker.collect_response(r, reply)
    assert not result["review_acceptance"] and not result["action_permitted"]
    reply["output"] = "modified"
    with pytest.raises(core.Blocked):
        broker.collect_response(r, reply)


@pytest.mark.parametrize(
    "defect",
    [
        "role",
        "subject",
        "model",
        "provider",
        "url",
        "credential",
        "classification",
        "expired",
        "wrong_prompt_hash",
        "prompt_too_large",
        "wrong_pin",
    ],
)
def test_broker_refuses_adverse(defect):
    p = packet()
    if defect == "role":
        p["role"] = "assurance"
    elif defect == "subject":
        p["subject"] = "3" * 64
    elif defect == "model":
        p["model"] = "arbitrary"
    elif defect == "provider":
        p["provider"] = "arbitrary"
    elif defect == "url":
        p["url"] = "https://example.invalid"
    elif defect == "credential":
        p["token"] = "synthetic"
    elif defect == "classification":
        p["classification"] = "RESTRICTED"
    elif defect == "expired":
        p["expires_at"] = "2020-01-01T00:00:00Z"
    elif defect == "wrong_prompt_hash":
        p["prompt_sha256"] = "0" * 64
    elif defect == "prompt_too_large":
        p["prompt"] = "a" * (broker.MAX_INPUT + 1)
    pin = "0" * 64 if defect == "wrong_pin" else core.digest(p)
    with pytest.raises(core.Blocked):
        broker.prepare_request(p, pin, "domain", SUBJECT)


def test_worker_environment_does_not_copy_parent_secrets(monkeypatch):
    for name in worker.CREDENTIAL_NAMES:
        monkeypatch.setenv(name, "SYNTHETIC-NOT-A-SECRET")
    for role, (account, uid) in launcher.ACCOUNTS.items():
        home = "/private/var/db/dutchbay/camp-mqm/" + account
        _, env, actual_uid = launcher.launch_spec(
            role, Path("/private/var/db/dutchbay/camp-mqm/releases") / SUBJECT, "0" * 64
        )
        assert actual_uid == uid and env == broker.worker_environment(home, account)
        assert not worker.CREDENTIAL_NAMES.intersection(env)
    with pytest.raises(core.Blocked):
        broker.worker_environment("/Users/example", "example")


def snapshot():
    return {
        "repo": core.EPC,
        "pr": 1,
        "head": "a" * 40,
        "base": "b" * 40,
        "review_sha256": "1" * 64,
        "hold_sha256": "2" * 64,
        "ci_sha256": "3" * 64,
        "rules_sha256": "4" * 64,
    }


@pytest.mark.parametrize(
    "field",
    ["head", "base", "review_sha256", "hold_sha256", "ci_sha256", "rules_sha256"],
)
def test_remote_drift_is_refused(field):
    a = snapshot()
    b = dict(a)
    b[field] = "f" * len(a[field])
    r = broker.landing_contract(a, b)
    assert r["status"] == "STALE_PREFLIGHT" and r["changed_fields"] == [field]
    assert not r["automatic_landing_permitted"]


def test_same_head_cannot_prove_live_veto_atomicity():
    a = snapshot()
    r = broker.landing_contract(a, dict(a))
    assert (
        r["status"] == "EXACT_PREFLIGHT_ONLY" and not r["automatic_landing_permitted"]
    )
    # A mutable HOLD can change without changing either Git object.
    later = {**a, "hold_sha256": "e" * 64}
    assert later["head"] == a["head"] and later["base"] == a["base"]
    assert broker.landing_contract(a, later)["status"] == "STALE_PREFLIGHT"


def test_read_profile_rejects_noncanonical_path():
    with pytest.raises(ValueError):
        worker.read_profile(Path("relative"))
    with pytest.raises(ValueError):
        worker.read_profile(Path("/private/../secret"))
    with pytest.raises(ValueError):
        worker.read_profile(Path("/private/packet\nsecret"))


@pytest.mark.skipif(sys.platform != "darwin", reason="actual macOS kernel confinement")
def test_live_read_boundary_after_python_startup(tmp_path):
    root = tmp_path.resolve()
    allowed = root / "packet"
    private = root / "private"
    target = root / "write"
    raw = json.dumps(
        {
            "schema": "camp-mqm.offline-probe.v1",
            "role": "domain",
            "challenge": "2" * 64,
            "subject": SUBJECT,
        }
    ).encode()
    allowed.write_bytes(raw)
    private.write_bytes(b"synthetic forbidden")
    code = """import os,sys,hashlib,json,socket
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import camp_mqm_sealed_probe as w
w.enter_read_boundary(Path(sys.argv[2]))
with open(sys.argv[2],"rb") as f:raw=f.read()
r=w.probe(raw,sys.argv[6],600,600,[])
def denied(op):
 try:op()
 except OSError as e:return e.errno in (1,13)
 return False
def private():
 with open(sys.argv[3],"rb") as f:f.read()
def write():
 fd=os.open(sys.argv[4],os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
def connect():
 with socket.socket() as s:s.settimeout(1);s.connect(("127.0.0.1",int(sys.argv[5])))
print(json.dumps({"packet":r["packet_sha256"],"read_denied":denied(private),"write_denied":denied(write),"network_denied":denied(connect),"credential_names":sorted(w.CREDENTIAL_NAMES.intersection(os.environ))}))
"""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "HOME": str(root),
            "TMPDIR": str(root),
        }
        pin = hashlib.sha256(raw).hexdigest()
        p = subprocess.run(
            [
                "/usr/bin/python3",
                "-I",
                "-S",
                "-B",
                "-c",
                code,
                str(Path(worker.__file__).resolve().parent),
                str(allowed),
                str(private),
                str(target),
                str(listener.getsockname()[1]),
                pin,
            ],
            env=env,
            capture_output=True,
            timeout=15,
            check=False,
        )
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    assert json.loads(p.stdout) == {
        "packet": pin,
        "read_denied": True,
        "write_denied": True,
        "network_denied": True,
        "credential_names": [],
    }
    assert not target.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="actual macOS CLT runtime")
def test_canonical_runtime_does_not_inject_sdk_environment(tmp_path):
    args, env, _ = launcher.launch_spec("domain", tmp_path, "1" * 64)
    p = subprocess.run(
        args[:4]
        + [
            "-c",
            "import json,os,sys;print(json.dumps({'env':sorted(os.environ),'runtime':sys.executable}))",
        ],
        env=env,
        cwd="/",
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    observed = json.loads(p.stdout)
    assert set(observed["env"]) <= worker.WORKER_ENV
    assert observed["runtime"] == launcher.SYSTEM_PYTHON
    assert not worker.CREDENTIAL_NAMES.intersection(observed["env"])
