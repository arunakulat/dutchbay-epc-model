"""Offline baseline, exact reconstruction and suffix evidence qualification."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_reconstruction as r
from scripts import steward_ops_connect as native
from scripts.steward_persist import SCHEMA

PUBLIC = ["11", "12", "13"]
RESTRICTED = "14"
STAMP = "2026-01-01T00:00:00Z"


def put(p: Path, x: Any) -> None:
    r.write(p, r.encode(x))


def row(i: int, body: str = "synthetic") -> dict[str, Any]:
    return {
        "id": i,
        "body": body,
        "sha256": r.digest(body.encode()),
        "created": STAMP,
        "updated": STAMP,
        "url": "fixture",
        "author": "fixture",
    }


def export(trackers: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    return {
        "schema": 1,
        "created": STAMP,
        "trackers": {
            k: {
                "comments": v,
                "count": len(v),
                "end_count": len(v),
                "unique": len(v),
                "stable": True,
                "duplicate_count": 0,
                "concurrent_changes": 0,
            }
            for k, v in trackers.items()
        },
    }


@pytest.fixture
def baseline(tmp_path: Path) -> tuple[Path, Path]:
    p = tmp_path.resolve()
    p.chmod(0o700)
    a = p / "public.json"
    b = p / "restricted.json"
    put(a, export({"11": [row(1, "HOLD #1234")], "12": [], "13": []}))
    put(b, export({"14": [row(2, "private synthetic")]}))
    dest = p / "baseline"
    result = r.build_baseline(
        a, r.digest(r.read(a)), b, r.digest(r.read(b)), PUBLIC, RESTRICTED, dest
    )
    assert result["records"] == 2 and result["semantic_credit"] == 0
    return dest / "history-baseline.json", dest / "history-index.json"


def test_baseline_exact_index_and_hints(baseline: tuple[Path, Path]) -> None:
    p, i = baseline
    idx = r.obj(r.read(i))
    r.verify_index(r.read(p), idx, PUBLIC, RESTRICTED)
    assert idx["records"]["1"]["refs"] == [1234]
    assert idx["records"]["1"]["flags"] == ["hold"]
    idx["records"]["1"]["sha256"] = "a" * 64
    with pytest.raises(ValueError, match="version mismatch"):
        r.verify_index(r.read(p), idx, PUBLIC, RESTRICTED)


@pytest.mark.parametrize("fault", ["count", "edit", "duplicate", "lane", "hash"])
def test_baseline_refuses_invalid_export(tmp_path: Path, fault: str) -> None:
    p = tmp_path.resolve()
    p.chmod(0o700)
    a = export({"11": [row(1)], "12": [], "13": []})
    b = export({"14": [row(2)]})
    t = a["trackers"]["11"]
    if fault == "count":
        t["end_count"] = 2
    elif fault == "edit":
        t["concurrent_changes"] = 1
    elif fault == "duplicate":
        b["trackers"]["14"]["comments"] = [row(1)]
    elif fault == "lane":
        b["trackers"] = {"11": b["trackers"]["14"]}
    else:
        t["comments"][0]["sha256"] = "0" * 64
    pa = p / "a.json"
    pb = p / "b.json"
    put(pa, a)
    put(pb, b)
    with pytest.raises(ValueError):
        r.build_baseline(
            pa,
            r.digest(r.read(pa)),
            pb,
            r.digest(r.read(pb)),
            PUBLIC,
            RESTRICTED,
            p / "out",
        )
    assert not (p / "out").exists()


def test_two_pass_capture_refuses_same_count_edit(tmp_path: Path) -> None:
    p = tmp_path.resolve()
    p.chmod(0o700)
    calls = 0

    def api(path: str) -> Any:
        nonlocal calls
        if "?" not in path:
            return {"comments": 1}
        calls += 1
        return [
            {
                "id": 1,
                "body": "before" if calls == 1 else "after",
                "created_at": STAMP,
                "updated_at": STAMP,
                "issue_url": "https://api.github.com/repos/fixture/repo/issues/14",
                "html_url": "fixture",
                "user": None,
            }
        ]

    with pytest.raises(ValueError, match="changed between"):
        r.capture_export("fixture/repo", ["14"], api, p / "drift")
    assert not (p / "drift").exists()

    def stable(path: str) -> Any:
        return (
            {"comments": 1}
            if "?" not in path
            else [
                {
                    "id": 1,
                    "body": "same",
                    "created_at": STAMP,
                    "updated_at": STAMP,
                    "issue_url": "https://api.github.com/repos/fixture/repo/issues/14",
                    "html_url": "fixture",
                    "user": None,
                }
            ]
        )

    assert (
        r.capture_export("fixture/repo", ["14"], stable, p / "stable")["records"] == 1
    )


@pytest.fixture
def copies(
    tmp_path: Path, baseline: tuple[Path, Path]
) -> tuple[Path, Path, str, Path, Path]:
    p = tmp_path.resolve()
    a = p / "local"
    a.mkdir(mode=0o700)
    b = p / "external"
    journal = a / "events.sqlite3"
    source = row(1, "HOLD #1234")
    payload = {k: source[k] for k in ("id", "body", "created", "updated")}
    with closing(sqlite3.connect(journal)) as db:
        db.executescript(SCHEMA)
        db.execute("pragma user_version=1")
        db.execute("insert into events(kind,observed,payload) values('STARTED',0,'{}')")
        db.execute(
            "insert into events(kind,issue,observed,payload) values('CREATED',11,1,?)",
            (json.dumps(payload),),
        )
        db.execute("insert into comments values(11,1,?)", (json.dumps(payload),))
        db.execute("insert into acknowledgements values('role-a',2,2)")
        db.commit()
        anchor = r.anchor(db, 2)
    ident = [journal.stat().st_dev, journal.stat().st_ino]
    cp = {
        "identity": ident,
        "through": 2,
        "anchor_hash": anchor,
        "acks": [["role-a", 2, 2]],
        "versions": [
            {
                "seq": 2,
                "issue": 11,
                "kind": "CREATED",
                "comment_id": 1,
                "updated": STAMP,
                "body_sha256": source["sha256"],
            }
        ],
    }
    put(a / "steward-delta.json", cp)
    put(a / "epoch-bridge.json", {"identity": ident, "epoch": 2, "prior_gap": [3, 9]})
    put(a / "ledger.json", {"trackers": {k: {} for k in [*PUBLIC, RESTRICTED]}})
    put(a / "matrix.json", {})
    put(a / "acceptance.json", {})
    with closing(sqlite3.connect(a / "historical-work.sqlite3")) as db:
        db.executescript(
            "pragma user_version=1; create table sources(tracker,id,sha,body,current_version); create table dispositions(tracker,id,sha,evidence);"
        )
        db.execute(
            "insert into sources values(?,?,?,?,1)",
            ("11", "1", source["sha256"], source["body"]),
        )
        db.execute(
            "insert into dispositions values(?,?,?,?)",
            (
                "11",
                "1",
                source["sha256"],
                json.dumps([{"tracker": "11", "id": "1", "sha": source["sha256"]}]),
            ),
        )
        db.commit()
    with closing(sqlite3.connect(a / "dispatch.sqlite3")) as db:
        db.executescript(
            "pragma user_version=1; create table routes(x); create table attempts(x);"
        )
    for lane in ("general", "restricted"):
        native.initialize_inbox(a / f"{lane}-inbox.sqlite3", lane)
    manifest = {
        "schema": "dutchbay.steward.backup.v1",
        "journal_identity": ident,
        "files": {},
    }
    for f in a.iterdir():
        f.chmod(0o600)
        raw = r.read(f)
        entry = {"sha256": r.digest(raw), "bytes": len(raw)}
        if f.name in r.DB_KINDS:
            entry["kind"] = r.DB_KINDS[f.name]
        if f.name == "events.sqlite3":
            entry["verified"] = {"tip": 2}
        manifest["files"][f.name] = entry
    put(a / "manifest.json", manifest)
    shutil.copytree(a, b)
    return a, b, r.digest(r.read(a / "manifest.json")), *baseline


def stage(copies: tuple[Path, Path, str, Path, Path], dest: Path) -> dict[str, Any]:
    a, b, m, p, i = copies
    return r.stage(
        a,
        b,
        m,
        p,
        r.digest(r.read(p)),
        i,
        r.digest(r.read(i)),
        PUBLIC,
        RESTRICTED,
        dest,
    )


def test_reconstruct_preserves_all_bytes_and_ack(
    copies: tuple[Path, Path, str, Path, Path], tmp_path: Path
) -> None:
    a, b, m, _, _ = copies
    d = tmp_path.resolve() / "staged"
    receipt = stage(copies, d)
    assert (
        receipt["journal"]["ack_count"] == 1 and receipt["history"]["dispositions"] == 1
    )
    assert receipt["identity_rebound"] is False and receipt["ack_replay"] is False
    assert receipt["programme_certified"] is False
    assert len(receipt["files"]) == 13
    for name in r.FILES:
        assert r.read(d / name) == r.read(a / name) == r.read(b / name)
    assert r.read(d / "snapshot-manifest.json") == r.read(a / "manifest.json")
    assert (
        r.verify_stage(d, r.digest(r.read(d / "reconstruction-receipt.json")))
        == receipt
    )
    with pytest.raises(FileExistsError):
        stage(copies, d)
    (d / "ledger.json").write_text("{}")
    with pytest.raises(ValueError, match="pin mismatch"):
        r.verify_stage(d, r.digest(r.read(d / "reconstruction-receipt.json")))


@pytest.mark.parametrize(
    "fault",
    [
        "copy_drift",
        "manifest_drift",
        "sidecar",
        "ack",
        "checkpoint",
        "lane",
        "interrupt",
    ],
)
def test_reconstruction_faults(
    copies: tuple[Path, Path, str, Path, Path],
    tmp_path: Path,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, m, p, i = copies
    d = tmp_path.resolve() / "bad"
    if fault == "copy_drift":
        (b / "ledger.json").write_text("{}")
    elif fault == "manifest_drift":
        m = "0" * 64
    elif fault == "sidecar":
        (a / "events.sqlite3-wal").touch()
    elif fault in ("ack", "checkpoint", "lane"):
        if fault == "lane":
            path = a / "restricted-inbox.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                db.execute("update inbox_meta set lane='general'")
                db.commit()
        else:
            path = a / "steward-delta.json"
            x = r.obj(r.read(path))
            if fault == "ack":
                x["acks"] = [["role-a", 2, 3]]
            else:
                x["through"] = 999
            path.write_bytes(r.encode(x))
        shutil.copyfile(path, b / path.name)
        manifest = r.obj(r.read(a / "manifest.json"))
        manifest["files"][path.name].update(
            sha256=r.digest(r.read(path)), bytes=path.stat().st_size
        )
        for folder in (a, b):
            (folder / "manifest.json").write_bytes(r.encode(manifest))
        m = r.digest(r.read(a / "manifest.json"))
    else:
        original = r.write

        def interrupt(path: Path, raw: bytes) -> None:
            if path.name == "reconstruction-receipt.json":
                raise OSError("interrupted")
            original(path, raw)

        monkeypatch.setattr(r, "write", interrupt)
    with pytest.raises((OSError, ValueError, sqlite3.Error)):
        stage((a, b, m, p, i), d)
    assert not (d / "reconstruction-receipt.json").exists()


def test_suffix_exact_source_only() -> None:
    x = row(1)
    y = row(2)
    cp = {
        "through": 12,
        "versions": [
            {
                "seq": 10,
                "issue": 11,
                "comment_id": 1,
                "updated": STAMP,
                "body_sha256": x["sha256"],
            },
            {
                "seq": 11,
                "issue": 11,
                "comment_id": 2,
                "updated": STAMP,
                "body_sha256": "a" * 64,
            },
        ],
    }
    result = r.suffix(cp, 9, export({"11": [x, y], "12": [], "13": []}), PUBLIC)
    assert len(result["recovered"]) == len(result["unverified"]) == 1
    assert result["journal_rows_created"] == result["acks_created"] == 0
    assert result["unknown_intervening_revisions_possible"]
    with pytest.raises(ValueError):
        r.suffix(cp, 9, export({"14": [x]}), PUBLIC)


def test_runtime_hydration_exact_bytes_and_no_adoption(
    copies: tuple[Path, Path, str, Path, Path], tmp_path: Path
) -> None:
    p = tmp_path.resolve()
    d = p / "reconstructed"
    stage(copies, d)
    runtime = p / "runtime"
    runtime.mkdir(mode=0o700)
    files = {}
    for name in r.RUNTIME_FILES:
        raw = ("synthetic source " + name).encode()
        r.write(runtime / name, raw)
        files[name] = r.digest(raw)
    put(
        runtime / "candidate-manifest.json",
        {
            "schema": "camp.runtime.candidate.v1",
            "status": "CANDIDATE_NOT_ADOPTED",
            "files": files,
        },
    )
    sha = r.digest(r.read(runtime / "candidate-manifest.json"))
    receipt = r.hydrate(
        d, r.digest(r.read(d / "reconstruction-receipt.json")), runtime, sha
    )
    assert receipt["status"] == "HYDRATED_NOT_ADOPTED"
    assert not (runtime / "camp-ops-active-release.json").exists()
    assert (
        r.verify_hydrated(runtime, r.digest(r.read(runtime / "hydration-receipt.json")))
        == receipt
    )
    with pytest.raises(ValueError, match="pristine"):
        r.hydrate(d, r.digest(r.read(d / "reconstruction-receipt.json")), runtime, sha)
    (runtime / "camp_scan.py").write_text("tampered")
    with pytest.raises(ValueError, match="pin mismatch"):
        r.verify_hydrated(runtime, r.digest(r.read(runtime / "hydration-receipt.json")))


def test_measured_reconstruction_cli(
    copies: tuple[Path, Path, str, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os
    import runpy
    import subprocess
    import sys

    root = tmp_path.resolve()
    serial = 0

    def invoke(
        command: str, cfg: dict[str, Any], expected: str, *, bad_pin: bool = False
    ) -> None:
        nonlocal serial
        serial += 1
        path = root / f"cli-{serial}.json"
        put(path, cfg)
        pin = "0" * 64 if bad_pin else r.digest(r.read(path))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "camp_reconstruction",
                command,
                "--config",
                str(path),
                "--config-sha256",
                pin,
            ],
        )
        old = os.umask(0o077)
        try:
            runpy.run_module(
                "scripts.camp_reconstruction.__main__", run_name="__main__"
            )
        finally:
            os.umask(old)
        assert json.loads(capsys.readouterr().out) == {"status": expected}

    a, b, m, p, i = copies

    def pin(path: Path) -> str:
        return r.digest(r.read(path))

    stage_cfg = {
        "local": str(a),
        "external": str(b),
        "manifest_sha": m,
        "baseline": str(p),
        "baseline_sha": pin(p),
        "index": str(i),
        "index_sha": pin(i),
        "public": PUBLIC,
        "restricted": RESTRICTED,
        "destination": str(root / "cli-stage"),
    }
    with pytest.raises(ValueError, match="pin mismatch"):
        invoke("stage", stage_cfg, "", bad_pin=True)
    invoke("stage", stage_cfg, "DETACHED_RECONSTRUCTION_NOT_ADOPTED")
    detached = root / "cli-stage"
    receipt = pin(detached / "reconstruction-receipt.json")
    invoke(
        "verify",
        {"destination": str(detached), "receipt_sha": receipt},
        "DETACHED_RECONSTRUCTION_NOT_ADOPTED",
    )
    runtime = root / "cli-runtime"
    runtime.mkdir(mode=0o700)
    files = {}
    for name in r.RUNTIME_FILES:
        raw = ("synthetic " + name).encode()
        r.write(runtime / name, raw)
        files[name] = r.digest(raw)
    put(
        runtime / "candidate-manifest.json",
        {
            "schema": "camp.runtime.candidate.v1",
            "status": "CANDIDATE_NOT_ADOPTED",
            "files": files,
        },
    )
    invoke(
        "hydrate",
        {
            "reconstruction": str(detached),
            "reconstruction_sha": receipt,
            "runtime": str(runtime),
            "runtime_sha": pin(runtime / "candidate-manifest.json"),
        },
        "HYDRATED_NOT_ADOPTED",
    )
    invoke(
        "verify-hydrated",
        {
            "runtime": str(runtime),
            "receipt_sha": pin(runtime / "hydration-receipt.json"),
        },
        "HYDRATED_NOT_ADOPTED",
    )
    assert not (runtime / "camp-ops-active-release.json").exists()
    pa, pb = root / "public.json", root / "restricted.json"
    invoke(
        "baseline",
        {
            "public_export": str(pa),
            "public_sha": pin(pa),
            "restricted_export": str(pb),
            "restricted_sha": pin(pb),
            "public": PUBLIC,
            "restricted": RESTRICTED,
            "destination": str(root / "cli-baseline"),
        },
        "BASELINE_CANDIDATE_NOT_ADOPTED",
    )
    prior = a / "steward-delta.json"
    invoke(
        "suffix",
        {
            "prior": str(prior),
            "prior_sha": pin(prior),
            "observed": str(pa),
            "observed_sha": pin(pa),
            "verified_tip": 1,
            "public": PUBLIC,
            "destination": str(root / "cli-suffix"),
        },
        "SUFFIX_EVIDENCE_ONLY",
    )
    evidence = r.obj(r.read(root / "cli-suffix/suffix-evidence.json"))
    assert evidence["journal_rows_created"] == evidence["acks_created"] == 0
    assert len(evidence["recovered"]) == 1
    gh = root / "fixture-gh"
    r.write(gh, b"synthetic never executed")
    calls = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        calls.append(args)
        assert args[:4] == [str(gh), "api", "--method", "GET"]
        value = {"comments": 0}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(value).encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    capture_cfg = {
        "gh": str(gh),
        "repo": "fixture/repo",
        "trackers": ["14"],
        "destination": str(root / "cli-capture"),
    }
    invoke("capture", capture_cfg, "DETACHED_EXPORT_NOT_ADOPTED")
    assert len(calls) == 4
    with pytest.raises(ValueError, match="explicit GitHub"):
        invoke("capture", capture_cfg | {"gh": "relative"}, "")
