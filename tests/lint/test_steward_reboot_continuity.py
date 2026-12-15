"""Read-only identity evidence using actual isolated SQLite files."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_reboot_continuity as s

A = "12345678-1234-1234-1234-123456789ABC"
B = "22345678-1234-1234-1234-123456789ABC"


@pytest.fixture
def case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], dict[str, Any]]:
    root = tmp_path.resolve()
    root.chmod(0o700)
    live = root / "live"
    live.mkdir()
    lm = root / "local"
    em = root / "external"
    local = lm / "snapshot-fixture"
    external = em / "snapshot-fixture"
    local.mkdir(parents=True)
    external.mkdir(parents=True)
    journal = live / "events.sqlite3"
    with sqlite3.connect(journal) as db:
        db.executescript(
            "pragma user_version=1; create table events(seq integer primary key autoincrement,kind text,issue integer,observed real,payload text);"
            "create table acknowledgements(consumer text,seq integer,acknowledged real);"
        )
        payload = json.dumps({"id": 1, "updated": "t", "body": "fixture"})
        db.execute("insert into events values(1,'CREATED',11,1,?)", (payload,))
        db.execute("insert into events values(4,'STARTED',11,2,'{}')")
        db.execute("insert into acknowledgements values('role-a',1,1)")
        db.commit()
        anchor = s.anchor(db.execute(s.EVENTS + " where seq=1").fetchone())
    state: dict[str, Any] = {"device": 10, "inode": 77, "boot": 100, "uuid": A}

    def ident(path: Path) -> list[int]:
        return (
            [20, 88]
            if path == em or em in path.parents
            else [state["device"], state["inode"]]
        )

    monkeypatch.setattr(s, "identity", ident)
    monkeypatch.setattr(s, "boot_token", lambda: state["boot"])
    monkeypatch.setattr(
        s, "volume", lambda mount, path: B if mount == em else state["uuid"]
    )
    bridge = {"identity": [10, 77], "epoch": 2, "tip": 1, "anchor_hash": anchor}
    cp = {
        "schema": 1,
        "identity": [10, 77],
        "through": 1,
        "anchor_hash": anchor,
        "acks": [["role-a", 1, 1.0]],
        "versions": [
            {
                "seq": 1,
                "kind": "CREATED",
                "issue": 11,
                "comment_id": 1,
                "updated": "t",
                "body_sha256": s.digest(b"fixture"),
            }
        ],
    }
    bp, dp = live / "epoch-bridge.json", live / "steward-delta.json"
    bp.write_bytes(s.encode(bridge))
    dp.write_bytes(s.encode(cp))
    for name in s.FILES:
        dest = local / name
        if name == "events.sqlite3":
            shutil.copyfile(journal, dest)
        elif name.endswith(".sqlite3"):
            with sqlite3.connect(dest) as db:
                db.executescript("pragma user_version=1; create table fixture(x);")
        elif name == bp.name:
            dest.write_bytes(bp.read_bytes())
        elif name == dp.name:
            dest.write_bytes(dp.read_bytes())
        else:
            dest.write_bytes(b"{}")
    manifest = {
        "schema": "dutchbay.steward.backup.v1",
        "name": local.name,
        "journal_identity": [10, 77],
        "epoch": 2,
        "files": {
            name: {
                "sha256": s.digest((local / name).read_bytes()),
                "bytes": (local / name).stat().st_size,
            }
            for name in s.FILES
        },
    }
    manifest["files"]["events.sqlite3"]["verified"] = {"tip": 4}
    (local / "manifest.json").write_bytes(s.encode(manifest))
    for f in local.iterdir():
        shutil.copyfile(f, external / f.name)
    cfg = {
        "journal": str(journal),
        "bridge": str(bp),
        "checkpoint": str(dp),
        "local": str(local),
        "external": str(external),
        "mount": str(root),
        "external_mount": str(em),
        "volume_uuid": A,
        "external_uuid": B,
        "bridge_sha256": s.digest(bp.read_bytes()),
        "checkpoint_sha256": s.digest(dp.read_bytes()),
        "manifest_sha256": s.digest((local / "manifest.json").read_bytes()),
        "reserved_intervals": [[2, 3]],
    }
    return cfg, state


def test_baseline_and_device_only_transition(
    case: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    cfg, state = case
    before = {k: Path(cfg[k]).read_bytes() for k in ("journal", "bridge", "checkpoint")}
    baseline = s.verify(cfg)
    assert baseline["status"] == "PRE_REBOOT_BASELINE" and baseline["rows"] == 2
    state.update(device=11, boot=200)
    proof = s.verify(cfg, baseline)
    assert proof["status"] == "DEVICE_RENUMBER_EVIDENCE_ONLY"
    assert not proof["identity_rebind_authorized"] and not proof["journal_mutated"]
    assert all(Path(cfg[k]).read_bytes() == raw for k, raw in before.items())


@pytest.mark.parametrize(
    "fault",
    [
        "inode",
        "boot",
        "volume",
        "prefix",
        "ack",
        "reservation",
        "payload",
        "bridge",
        "missing_baseline",
        "old_pin",
    ],
)
def test_refusals(case: tuple[dict[str, Any], dict[str, Any]], fault: str) -> None:
    cfg, state = case
    baseline = s.verify(cfg)
    state.update(device=11, boot=200)
    if fault == "inode":
        state["inode"] = 78
    elif fault == "boot":
        state["boot"] = 100
    elif fault == "volume":
        state["uuid"] = B
    elif fault in ("prefix", "ack", "reservation"):
        with sqlite3.connect(cfg["journal"]) as db:
            if fault == "prefix":
                db.execute("update events set observed=99 where seq=4")
            elif fault == "ack":
                db.execute("delete from acknowledgements")
            else:
                db.execute("insert into events values(2,'STARTED',11,2,'{}')")
    elif fault == "payload":
        (Path(cfg["external"]) / "matrix.json").write_bytes(b"changed")
    elif fault == "bridge":
        Path(cfg["bridge"]).write_bytes(b"{}")
    elif fault == "missing_baseline":
        baseline = None
    else:
        baseline["checkpoint_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        s.verify(cfg, baseline)


def test_baseline_covers_unbacked_prefix(
    case: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    cfg, state = case
    with sqlite3.connect(cfg["journal"]) as db:
        db.execute("insert into events values(5,'STARTED',11,3,'{}')")
    baseline = s.verify(cfg)
    assert baseline["backup_tip"] == 4 and baseline["tip"] == 5
    state.update(device=11, boot=200)
    with sqlite3.connect(cfg["journal"]) as db:
        db.execute("insert into events values(6,'STARTED',11,4,'{}')")
    assert s.verify(cfg, baseline)["tip"] == 6
    with sqlite3.connect(cfg["journal"]) as db:
        db.execute("update events set observed=99 where seq=5")
    with pytest.raises(ValueError, match="pre-reboot journal"):
        s.verify(cfg, baseline)


def test_native_cli_baseline_and_pinned_proof(
    case: tuple[dict[str, Any], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sys

    cfg, state = case
    root = Path(cfg["mount"])
    config = root / "config.json"
    output = root / "baseline.json"
    cfg["destination"] = str(output)

    def run(command: str) -> None:
        raw = s.encode(cfg)
        config.write_bytes(raw)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "continuity",
                command,
                "--config",
                str(config),
                "--config-sha256",
                s.digest(raw),
            ],
        )
        old = os.umask(0o077)
        try:
            s.main()
        finally:
            os.umask(old)

    run("baseline")
    cfg.update(
        baseline=str(output),
        baseline_sha256=s.digest(output.read_bytes()),
        destination=str(root / "proof.json"),
    )
    state.update(device=11, boot=200)
    run("prove")
    assert (
        s.obj((root / "proof.json").read_bytes())["status"]
        == "DEVICE_RENUMBER_EVIDENCE_ONLY"
    )
    cfg["baseline_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="pin mismatch"):
        run("prove")


def test_mount_and_boot_identity_native_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import plistlib

    root = tmp_path.resolve()
    path = root / "fixture"
    path.touch()
    monkeypatch.setattr(
        s.subprocess,
        "check_output",
        lambda *args, **kwargs: plistlib.dumps(
            {"VolumeUUID": A.lower(), "MountPoint": str(root)}
        ),
    )
    assert s.volume(root, path) == A
    monkeypatch.setattr(
        s.subprocess,
        "check_output",
        lambda *args, **kwargs: plistlib.dumps(
            {"VolumeUUID": "bad", "MountPoint": str(root)}
        ),
    )
    with pytest.raises(ValueError, match="stable mounted"):
        s.volume(root, path)
    monkeypatch.setattr(
        s.subprocess,
        "check_output",
        lambda *args, **kwargs: b"{ sec = 1234, usec = 0 }",
    )
    assert s.boot_token() == 1234
    monkeypatch.setattr(
        s.subprocess, "check_output", lambda *args, **kwargs: b"invalid"
    )
    with pytest.raises(ValueError, match="boot identity"):
        s.boot_token()


def test_detached_sidecar_and_schema_refusal(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    path = root / "fixture.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("pragma user_version=1")
    sidecar = root / "fixture.sqlite3-wal"
    sidecar.touch()
    with pytest.raises(ValueError, match="sidecars"):
        s.connect(path, detached=True)
    sidecar.unlink()
    with sqlite3.connect(path) as db:
        db.execute("pragma user_version=0")
    with pytest.raises(ValueError, match="integrity/schema"):
        s.connect(path, detached=True)


def test_duplicate_json_and_pin_refusal(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    path = root / "fixture.json"
    path.write_bytes(b'{"x":1,"x":2}')
    with pytest.raises(ValueError, match="duplicate"):
        s.obj(path.read_bytes())
    with pytest.raises(ValueError, match="pin mismatch"):
        s.read(path, "0" * 64)


def test_input_boundaries(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    with pytest.raises(ValueError, match="canonical"):
        s.canonical(Path("relative"))
    with pytest.raises(ValueError, match="JSON object"):
        s.obj(b"[]")
    with pytest.raises(ValueError, match="bounded regular"):
        s.read(root)
    root.chmod(0o755)
    with pytest.raises(ValueError, match="owner-private"):
        s.private_dir(root)
    with pytest.raises(ValueError, match="missing database"):
        s.connect(root / "absent.sqlite3")
    with pytest.raises(ValueError, match="missing journal anchor"):
        s.anchor(None)


def test_checkpoint_adverse_versions(
    case: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    cfg, _ = case
    cp = s.obj(Path(cfg["checkpoint"]).read_bytes())
    bridge = s.obj(Path(cfg["bridge"]).read_bytes())
    with sqlite3.connect(cfg["journal"]) as db:
        for changed, match in (
            (cp | {"identity": [0, 0]}, "identity mismatch"),
            (cp | {"anchor_hash": "0" * 64}, "anchor mismatch"),
            (cp | {"versions": [cp["versions"][0] | {"seq": 99}]}, "version missing"),
            (
                cp | {"versions": [cp["versions"][0] | {"body_sha256": "0" * 64}]},
                "source version changed",
            ),
        ):
            with pytest.raises(ValueError, match=match):
                s.check_checkpoint(db, changed, bridge)


def test_snapshot_census_and_payload_size(
    case: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    cfg, _ = case
    local, external = Path(cfg["local"]), Path(cfg["external"])
    with pytest.raises(ValueError, match="distinct backup"):
        s.verify_snapshot(local, local, cfg["manifest_sha256"])
    extra = external / "extra"
    extra.touch()
    with pytest.raises(ValueError, match="unexpected backup"):
        s.verify_snapshot(local, external, cfg["manifest_sha256"])
    extra.unlink()
    m = s.obj((local / "manifest.json").read_bytes())
    m["files"]["matrix.json"]["bytes"] += 1
    for folder in (local, external):
        (folder / "manifest.json").write_bytes(s.encode(m))
    with pytest.raises(ValueError, match="payload size"):
        s.verify_snapshot(local, external, s.digest(s.encode(m)))


def test_allocator_and_reservation_refusal(
    case: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    cfg, _ = case
    with sqlite3.connect(cfg["journal"]) as db:
        db.execute("update sqlite_sequence set seq=99 where name='events'")
    with pytest.raises(ValueError, match="allocator"):
        s.verify(cfg)
    with sqlite3.connect(cfg["journal"]) as db:
        db.execute("update sqlite_sequence set seq=4 where name='events'")
    with pytest.raises(ValueError, match="invalid reserved"):
        s.verify(cfg | {"reserved_intervals": [["2", 3]]})
    with pytest.raises(ValueError, match="reserved interval changed"):
        s.verify(cfg | {"reserved_intervals": [[1, 1]]})
