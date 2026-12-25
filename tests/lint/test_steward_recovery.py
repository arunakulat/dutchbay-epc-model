"""Source-only STEWARD maintenance qualification with synthetic private state."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from scripts.steward_persist import SCHEMA
from scripts.steward_recovery import backup, launch, recovery, watchdog
from scripts.steward_recovery.config import Config


def dump(p: Path, data: Any) -> None:
    p.write_text(json.dumps(data))
    p.chmod(0o600)


@pytest.fixture
def fixture(tmp_path: Path) -> tuple[Config, Path]:
    p = tmp_path.resolve()
    p.chmod(0o700)
    for name in (
        "journal",
        "camp",
        "local",
        "mount",
        "mount/external",
        "watch",
        "agents",
        "inputs",
    ):
        (p / name).mkdir(mode=0o700)
    cfg = Config.from_dict(
        {
            "journal_dir": str(p / "journal"),
            "camp_dir": str(p / "camp"),
            "dispatch_db": str(p / "inputs/dispatch.sqlite3"),
            "general_inbox": str(p / "inputs/general.sqlite3"),
            "restricted_inbox": str(p / "inputs/restricted.sqlite3"),
            "local_backup": str(p / "local"),
            "external_mount": str(p / "mount"),
            "external_backup": str(p / "mount/external"),
            "watchdog_dir": str(p / "watch"),
            "volume_uuid": "12345678-1234-1234-1234-123456789abc",
            "tracker_ids": [11, 12, 13],
            "roles": ["role-a", "role-b"],
            "monitor_after": 0,
            "collector_plist": str(p / "agents/org.dutchbay.steward-persist.plist"),
            "python": str(
                Path(sys.executable).parent.resolve() / Path(sys.executable).name
            ),
            "checkout": str(p),
            "collector_checkout": str(p),
            "collector_sha256": "a" * 64,
            "gh": str(p / "fake-gh"),
        }
    )
    j = cfg.journal_dir / "events.sqlite3"
    ts = time.time()
    body = {"id": 101, "body": "synthetic source", "updated": "fixture-time"}
    with closing(sqlite3.connect(j)) as db:
        db.executescript(SCHEMA)
        db.execute("pragma user_version=1")
        db.execute(
            "insert into events(kind,observed,payload) values('STARTED',?,'{}')",
            (ts - 700,),
        )
        db.execute(
            "insert into events(kind,issue,observed,payload) values('CREATED',?,?,?)",
            (11, ts - 650, json.dumps(body)),
        )
        db.execute("insert into comments values(?,?,?)", (11, 101, json.dumps(body)))
        db.executemany(
            "insert into anchors values(?,?,?,?)",
            [(11, 1, 101, body["updated"]), (12, 0, None, None), (13, 0, None, None)],
        )
        db.execute("insert into acknowledgements values('role-a',2,?)", (ts - 640,))
        db.execute("update health set stopped=0,last_success=?", (ts,))
        db.commit()
        h = recovery.anchor(db, 2)
    ident = backup.identity(j)
    dump(
        cfg.journal_dir / "epoch-bridge.json",
        {
            "identity": ident,
            "epoch": 2,
            "first_new_seq": 1,
            "tip": 2,
            "anchor_hash": h,
            "prior_gap": [3, 5],
        },
    )
    cp = {
        "identity": ident,
        "through": 2,
        "anchor_hash": h,
        "acks": [["role-a", 2, ts - 640]],
        "versions": [
            {
                "seq": 2,
                "kind": "CREATED",
                "issue": 11,
                "comment_id": 101,
                "updated": body["updated"],
                "body_sha256": hashlib.sha256(body["body"].encode()).hexdigest(),
            }
        ],
    }
    checkpoint = cfg.camp_dir / "steward-delta.json"
    dump(checkpoint, cp)
    for name in ("ledger.json", "acceptance.json", "matrix.json"):
        dump(cfg.camp_dir / name, {})
    with closing(sqlite3.connect(cfg.camp_dir / "historical-work.sqlite3")) as db:
        db.executescript(
            "pragma user_version=1; create table sources(x); create table dispositions(x); insert into sources values(1);"
        )
    with closing(sqlite3.connect(cfg.dispatch_db)) as db:
        db.executescript(
            "pragma user_version=1; create table routes(x); create table attempts(x);"
        )
    for lane, dbpath in (
        ("general", cfg.general_inbox),
        ("restricted", cfg.restricted_inbox),
    ):
        with closing(sqlite3.connect(dbpath)) as db:
            db.executescript(
                "pragma user_version=1; create table inbox_meta(lane); create table inbox(id,recipient,subject,payload,created); create table receipts(message_id,recipient);"
            )
            db.execute("insert into inbox_meta values(?)", (lane,))
            db.commit()
    return cfg, checkpoint


@pytest.fixture
def dual(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> tuple[Config, Path, Path, str]:
    cfg, cp = fixture
    # Only mount identity is simulated. Actual files and SQLite operations run.
    monkeypatch.setattr(backup, "check_mount", lambda cfg: None)
    p = backup.make(cfg)
    e = backup.copy_to_external(p, cfg)
    assert backup.verify(p, cfg.tracker_ids) == backup.verify(e, cfg.tracker_ids)
    return cfg, cp, p, backup.digest(p / "manifest.json")


def stage(
    dual: tuple[Config, Path, Path, str], destination: Path, reserve: int | None = None
) -> dict:
    cfg, cp, p, sha = dual
    return recovery.stage(cfg, p.name, sha, cp, backup.digest(cp), destination, reserve)


def test_online_wal_snapshot(fixture: tuple[Config, Path]) -> None:
    cfg, _ = fixture
    src = cfg.camp_dir / "historical-work.sqlite3"
    dst = cfg.local_backup / "copy.sqlite3"
    with closing(sqlite3.connect(src)) as db:
        db.execute("pragma journal_mode=WAL")
        db.execute("insert into sources values(2)")
        db.commit()
        assert src.with_name(src.name + "-wal").stat().st_size > 0
        assert (
            backup.snapshot(src, dst, "history", cfg.tracker_ids)["source_versions"]
            == 2
        )
        db.execute("insert into sources values(3)")
        db.commit()
        assert backup.inspect(dst, "history", cfg.tracker_ids)["source_versions"] == 2
    with pytest.raises(ValueError):
        backup.snapshot(src, dst, "history", cfg.tracker_ids)
    with pytest.raises((ValueError, OSError)):
        backup.snapshot(
            src.with_name("absent"), dst.with_name("new"), "history", cfg.tracker_ids
        )


def test_dual_backup_and_restore(dual: tuple[Config, Path, Path, str]) -> None:
    cfg, cp, p, _ = dual
    before = backup.digest(cfg.journal_dir / "events.sqlite3")
    assert len(backup.verify(p, cfg.tracker_ids)["files"]) == 10
    d = cfg.local_backup.parent / "staged"
    result = stage(dual, d, 10)
    assert result["status"] == "STAGED_NOT_ACTIVATED"
    assert result["ack_count"] == 1 and result["ack_replay"] is False
    assert (
        result["reserved_interval"] == [3, 10]
        and result["reservation_is_not_loss_count"]
    )
    assert backup.digest(cfg.journal_dir / "events.sqlite3") == before
    assert (d / "prior-checkpoint.json").read_bytes() == cp.read_bytes()
    bridge = json.loads((d / "journal/epoch-bridge.json").read_bytes())
    assert bridge["prior_gap"] == [3, 5]
    j = d / "journal/events.sqlite3"
    with closing(sqlite3.connect(j)) as db:
        assert db.execute("select count(*) from events").fetchone()[0] == 2
        assert db.execute("select count(*) from acknowledgements").fetchone()[0] == 1
        db.execute("insert into events(kind,observed,payload) values('STARTED',0,'{}')")
        assert db.execute("select max(seq) from events").fetchone()[0] == 11
    with pytest.raises(FileExistsError):
        stage(dual, d)


@pytest.mark.parametrize(
    "fault",
    [
        "manifest",
        "external",
        "checkpoint",
        "anchor",
        "ack",
        "version",
        "beyond",
        "identity",
    ],
)
def test_refuse_fault_before_staging(
    dual: tuple[Config, Path, Path, str], fault: str
) -> None:
    cfg, cp, p, sha = dual
    expected_cp = backup.digest(cp)
    if fault == "manifest":
        sha = "0" * 64
    elif fault == "external":
        (cfg.external_backup / p.name / "ledger.json").write_text("{}changed")
    else:
        v = json.loads(cp.read_bytes())
        if fault == "checkpoint":
            v["through"] = 1
        elif fault == "anchor":
            v["anchor_hash"] = "0" * 64
        elif fault == "ack":
            v["acks"][0][2] = 0
        elif fault == "version":
            v["versions"][0]["body_sha256"] = "0" * 64
        elif fault == "beyond":
            v["through"] = 999
        elif fault == "identity":
            v["identity"] = [0, 0]
        dump(cp, v)
        if fault != "checkpoint":
            expected_cp = backup.digest(cp)
    d = cfg.local_backup.parent / "bad"
    with pytest.raises((ValueError, OSError)):
        recovery.stage(cfg, p.name, sha, cp, expected_cp, d)
    assert not d.exists()


def test_mount_failure_preserves_local(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture

    def absent(cfg: Config) -> None:
        raise ValueError("missing external volume")

    monkeypatch.setattr(backup, "check_mount", absent)
    assert backup.run(cfg) == 1
    s = json.loads((cfg.local_backup / "status.json").read_bytes())
    assert s["status"] == "DEGRADED" and s["external"] is None
    assert backup.verify(cfg.local_backup / s["local"], cfg.tracker_ids)
    assert not list(cfg.external_backup.iterdir())


def test_wrong_kind_extra_file_and_symlink(
    dual: tuple[Config, Path, Path, str],
) -> None:
    cfg, _, p, _ = dual
    m = json.loads((p / "manifest.json").read_bytes())
    original = (p / "manifest.json").read_bytes()
    m["files"]["events.sqlite3"]["kind"] = "history"
    dump(p / "manifest.json", m)
    with pytest.raises(ValueError, match="kind mismatch"):
        backup.verify(p, cfg.tracker_ids)
    (p / "manifest.json").write_bytes(original)
    (p / "unexpected").touch()
    with pytest.raises(ValueError, match="census"):
        backup.verify(p, cfg.tracker_ids)
    (p / "unexpected").unlink()
    f = p / "ledger.json"
    f.unlink()
    f.symlink_to(cfg.camp_dir / "ledger.json")
    with pytest.raises(ValueError):
        backup.verify(p, cfg.tracker_ids)


def test_watchdog_roles_retry_and_alerts(fixture: tuple[Config, Path]) -> None:
    cfg, _ = fixture
    t = time.time()
    r = watchdog.snapshot(cfg, t)
    assert r["collector_fresh"] and r["roles"]["role-a"]["unread"] == 0
    assert r["roles"]["role-b"]["status"] == "OVERDUE"
    r.update(
        guards={"journal": False},
        collector_loaded=True,
        backup_status="FAILED",
    )
    old, messages = watchdog.alert_decisions(r, {}, t)
    assert set(messages) == {
        "role-b: OVERDUE",
        "deletion_guard: MISSING",
        "backup: FAILED",
    }
    assert watchdog.alert_decisions(r, {"alerts": old}, t + 1)[1] == []
    # The dispatcher was retired (never deployed): no probe, no alert.
    assert "dispatcher_loaded" not in r and "dispatcher" not in old
    assert not hasattr(watchdog, "LABEL")
    with closing(sqlite3.connect(cfg.journal_dir / "events.sqlite3")) as db:
        db.execute(
            "update health set gap='anchor_changed_during_scan',retry_not_before=?,last_success=?,heartbeat=?",
            (t + 60, t - 120, t),
        )
        db.commit()
    assert watchdog.snapshot(cfg, t)["collector_state"] == "BOUNDED_RETRY"
    assert watchdog.snapshot(cfg, t + 61)["collector_state"] == "UNHEALTHY"


def test_watchdog_counts_every_configured_tracker(
    fixture: tuple[Config, Path],
) -> None:
    from dataclasses import asdict

    cfg, _ = fixture
    t = time.time()
    with closing(sqlite3.connect(cfg.journal_dir / "events.sqlite3")) as db:
        db.execute("insert into anchors values(14,1,102,'fixture-time')")
        db.execute(
            "insert into events(kind,issue,observed,payload) values('CREATED',14,?,'{}')",
            (t - 5,),
        )
        db.commit()
    assert watchdog.snapshot(cfg, t)["roles"]["role-a"]["unread"] == 0
    raw = json.loads(json.dumps(asdict(cfg), default=str))
    raw["tracker_ids"] = [11, 12, 13, 14]
    four = Config.from_dict(raw)
    assert watchdog.snapshot(four, t)["roles"]["role-a"]["unread"] == 1


def test_launch_templates_and_no_overwrite(fixture: tuple[Config, Path]) -> None:
    cfg, cp = fixture
    dest = cfg.local_backup.parent / "launch"
    launch.generate(cfg, cp, dest)
    assert len(list(dest.glob("*.plist"))) == 3
    d = plistlib.loads((dest / "org.dutchbay.steward-persist.plist").read_bytes())
    assert d["KeepAlive"] and d["RunAtLoad"]
    assert d["ProgramArguments"][-1] == cfg.collector_sha256
    for name, n in (("backup", 900), ("watchdog", 180)):
        d = plistlib.loads((dest / f"org.dutchbay.steward-{name}.plist").read_bytes())
        assert d["StartInterval"] == n and d["ProgramArguments"][-1] == name
    with pytest.raises(FileExistsError):
        launch.generate(cfg, cp, dest)


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS ACL qualification")
def test_native_acl_and_wal(dual: tuple[Config, Path, Path, str]) -> None:
    import pwd

    cfg, cp, _, _ = dual
    d = cfg.local_backup.parent / "guarded"
    stage(dual, d)
    launch.generate(cfg, cp, d / "launch")
    paths = [
        d / "journal",
        d / "journal/events.sqlite3",
        d / "journal/epoch-bridge.json",
        d / "launch/org.dutchbay.steward-persist.plist",
    ]
    user = pwd.getpwuid(os.getuid()).pw_name
    try:
        assert all(launch.guard_candidate(cfg, d, d / "launch").values())
        for p in paths:
            with pytest.raises(PermissionError):
                p.rename(p.with_name(p.name + ".moved"))
        with closing(sqlite3.connect(paths[1])) as db:
            assert db.execute("pragma journal_mode=WAL").fetchone()[0] == "wal"
            db.execute(
                "insert into events(kind,observed,payload) values('STARTED',0,'{}')"
            )
            db.commit()
            assert db.execute("pragma wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    finally:
        # Only disposable synthetic objects, never operational paths.
        for p in reversed(paths):
            if launch.guard_present(p, user):
                subprocess.run(
                    ["/bin/chmod", "-a", f"{user} deny delete", str(p)], check=True
                )


def test_verify_stage_drift_and_interruption(
    dual: tuple[Config, Path, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _, _, _ = dual
    d = cfg.local_backup.parent / "candidate"
    result = stage(dual, d, 9)
    assert recovery.verify_stage(d) == result
    (d / "steward-delta.json").write_text("{}")
    with pytest.raises(ValueError, match="drift"):
        recovery.verify_stage(d)
    original = backup.atomic_json

    def crash(p: Path, value: Any) -> None:
        if p.name == "recovery-candidate.json":
            raise OSError("synthetic interrupted final receipt")
        original(p, value)

    monkeypatch.setattr(backup, "atomic_json", crash)
    failed = d.with_name("interrupted")
    with pytest.raises(OSError):
        stage(dual, failed)
    assert not (failed / "recovery-candidate.json").exists()
    with pytest.raises(ValueError):
        recovery.verify_stage(failed)


def test_watchdog_checkpoint_drift(fixture: tuple[Config, Path]) -> None:
    cfg, cp = fixture
    record = json.loads(cp.read_bytes())
    record["anchor_hash"] = "0" * 64
    dump(cp, record)
    with pytest.raises(ValueError, match="anchor"):
        watchdog.snapshot(cfg, time.time())


def test_backup_success_and_retention(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    monkeypatch.setattr(backup, "check_mount", lambda cfg: None)
    assert backup.run(cfg) == 0
    status = json.loads((cfg.local_backup / "status.json").read_bytes())
    assert status["status"] == "OK" and status["local"] == status["external"]
    assert (
        backup.restore_test(cfg.local_backup / status["local"], cfg)["database_count"]
        == 5
    )
    names = [
        f"snapshot-20260101T00{i // 60:02d}{i % 60:02d}Z-12345678" for i in range(40)
    ]
    assert len(backup.retention(names)) == 16


def test_prune_verifies_snapshots_against_their_recorded_scope(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import asdict

    cfg, _ = fixture
    monkeypatch.setattr(backup, "check_mount", lambda cfg: None)
    assert backup.run(cfg) == 0
    old = json.loads((cfg.local_backup / "status.json").read_bytes())["local"]
    raw = json.loads(json.dumps(asdict(cfg), default=str))
    raw["tracker_ids"] = [11, 12, 13, 14]
    four = Config.from_dict(raw)
    # A current four-tracker verify still refuses the three-tracker snapshot ...
    with pytest.raises(ValueError, match="tracker scope mismatch"):
        backup.verify(cfg.local_backup / old, four.tracker_ids)
    # ... but retention cleanup verifies it in full against the scope it recorded.
    assert backup.recorded_scope(cfg.local_backup / old, four.tracker_ids) == (
        11,
        12,
        13,
    )
    monkeypatch.setattr(backup, "retention", lambda names: set(names))
    assert backup.prune(cfg.local_backup, four.tracker_ids) == 1
    assert not (cfg.local_backup / old).exists()


def test_prune_refuses_recorded_scope_outside_configuration(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    monkeypatch.setattr(backup, "check_mount", lambda cfg: None)
    assert backup.run(cfg) == 0
    old = json.loads((cfg.local_backup / "status.json").read_bytes())["local"]
    monkeypatch.setattr(backup, "retention", lambda names: set(names))
    with pytest.raises(ValueError, match="outside configuration"):
        backup.prune(cfg.local_backup, (11, 12, 14))
    assert (cfg.local_backup / old).exists()


def watchdog_controls_fixture(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate platform calls; retain actual SQLite, filesystem and status logic."""
    monkeypatch.setattr(watchdog.sys, "platform", "darwin")
    monkeypatch.setattr(launch, "guard_present", lambda *_: True)

    def loaded(label: str) -> bool:
        # The retired dispatcher must never be probed.
        assert label != "org.dutchbay.steward-dispatch"
        return True

    monkeypatch.setattr(watchdog, "service_loaded", loaded)
    monkeypatch.setattr(backup, "check_mount", lambda _: None)
    name = "snapshot-20260101T000000Z-12345678"
    for folder in (cfg.local_backup, cfg.external_backup):
        (folder / name).mkdir(mode=0o700)
        dump(folder / name / "manifest.json", {"synthetic": True})
    dump(
        cfg.local_backup / "status.json",
        {
            "status": "OK",
            "finished": watchdog.dt.datetime.now(watchdog.dt.UTC).isoformat(),
            "local": name,
            "external": name,
        },
    )


def test_watchdog_actual_ticks_and_notification_cooldown(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    watchdog_controls_fixture(cfg, monkeypatch)
    seen = []
    monkeypatch.setattr(
        watchdog, "_osascript", lambda script, timeout: seen.append(script)
    )
    assert watchdog.run(cfg, False) == 0
    p = cfg.watchdog_dir / "status.json"
    first = json.loads(p.read_bytes())
    assert first["tick_count"] == 1
    assert first["notification"] == "status_only"
    assert first["roles"]["role-b"]["status"] == "OVERDUE"
    assert first["backup_status"] == "OK"
    assert first["mode"] == "read_only_observer"
    assert not seen
    assert watchdog.run(cfg, False) == 0
    second = json.loads(p.read_bytes())
    assert second["tick_count"] == 2 and second["notification"] == "not_needed"
    assert not seen
    assert watchdog.run(cfg, True) == 0
    assert json.loads(p.read_bytes())["notification"] == "suppressed"


@pytest.mark.parametrize(
    "fault",
    [
        "guard",
        "collector",
        "backup",
        "manifest",
        "mount",
        "stale",
        "identity",
        "missing",
    ],
)
def test_watchdog_actual_fault_tick(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    cfg, _ = fixture
    watchdog_controls_fixture(cfg, monkeypatch)
    if fault == "guard":
        monkeypatch.setattr(launch, "guard_present", lambda *_: False)
    elif fault == "collector":
        monkeypatch.setattr(watchdog, "service_loaded", lambda _: False)
    elif fault == "backup":
        dump(
            cfg.local_backup / "status.json",
            {
                "status": "FAILED",
                "finished": watchdog.dt.datetime.now(watchdog.dt.UTC).isoformat(),
            },
        )
    elif fault == "manifest":
        name = json.loads((cfg.local_backup / "status.json").read_bytes())["local"]
        dump(cfg.external_backup / name / "manifest.json", {"drift": True})
    elif fault == "mount":

        def unavailable(_: Config) -> None:
            raise OSError("synthetic mount failure")

        monkeypatch.setattr(backup, "check_mount", unavailable)
    elif fault == "stale":
        with closing(sqlite3.connect(cfg.journal_dir / "events.sqlite3")) as db:
            db.execute("update health set last_success=?", (time.time() - 100,))
            db.commit()
    elif fault == "identity":
        dump(cfg.journal_dir / "epoch-bridge.json", {"identity": [0, 0]})
    else:
        (cfg.journal_dir / "events.sqlite3").unlink()
    assert watchdog.run(cfg, True) == 1
    state = json.loads((cfg.watchdog_dir / "status.json").read_bytes())
    assert state["notification"] == "suppressed"
    assert state["tick_count"] == 1
    if fault in ("identity", "missing"):
        assert state["error_type"] == "ValueError"
        assert not state["collector_fresh"]
    elif fault in ("backup", "manifest", "mount"):
        assert state["backup_status"] == "FAILED"
    elif fault == "guard":
        assert not all(state["guards"].values())
    elif fault == "collector":
        assert not state["collector_loaded"]
    else:
        assert state["collector_state"] == "UNHEALTHY"


def test_watchdog_busy_lock_and_symlink(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture

    def busy(*_: Any) -> None:
        raise BlockingIOError("synthetic competing lock")

    monkeypatch.setattr(watchdog.fcntl, "flock", busy)
    assert watchdog.run(cfg, True) == 0
    assert not (cfg.watchdog_dir / "status.json").exists()
    link = cfg.watchdog_dir / "watchdog.log.1"
    link.symlink_to(cfg.watchdog_dir / "watchdog.log")
    with pytest.raises(ValueError, match="symlink"):
        watchdog.run(cfg, True)


def test_watchdog_notification_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="Dismiss|false\n")

    monkeypatch.setattr(watchdog.subprocess, "run", run)
    assert watchdog.notify([]) == "not_needed"
    assert watchdog.notify(["role-a: ACK_DELAY", "role-b: OVERDUE"]) == "status_only"
    assert watchdog.notify(["private fixture contents"]) == "status_only"
    assert not calls
    assert (
        watchdog.notify(
            [
                "collector: UNHEALTHY",
                "backup: FAILED",
                "role-c: OVERDUE",
                "private fixture contents",
            ]
        )
        == "dismissed"
    )
    assert len(calls) == 1 and calls[0][0] == "/usr/bin/osascript"
    script = calls[0][2]
    assert "SQLite collector is unhealthy" in script
    assert "backup verification failed" in script
    assert "private fixture contents" not in script
    assert "role-c" not in script
    assert "Bring ChatGPT forward" not in script
    assert "display dialog" in script and "display notification" not in script
    assert 'buttons {"Dismiss"}' in script
    assert 'default button "Dismiss"' in script and "giving up after 60" in script
    assert watchdog.service_loaded("fixture")

    def timeout(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired("synthetic", 1)

    monkeypatch.setattr(watchdog.subprocess, "run", timeout)
    assert watchdog.notify(["backup: FAILED"]) == "failed"


@pytest.mark.parametrize(
    ("answer", "code", "outcome"),
    [
        ("Dismiss|true", 0, "expired"),
        ("Dismiss|false", 0, "dismissed"),
        ("", 1, "failed"),
        ("Bring ChatGPT forward|false", 0, "failed"),
        ("Something else|false", 0, "failed"),
    ],
)
def test_watchdog_notification_outcomes_without_opening(
    monkeypatch: pytest.MonkeyPatch, answer: str, code: int, outcome: str
) -> None:
    calls = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        calls.append(args)
        return subprocess.CompletedProcess(args, code, stdout=answer)

    monkeypatch.setattr(watchdog.subprocess, "run", run)
    assert watchdog.notify(["collector_service: NOT_LOADED"]) == outcome
    assert [c[0] for c in calls] == ["/usr/bin/osascript"]
    assert "collector LaunchAgent is not loaded" in calls[0][2]


def test_maintenance_cli_real_private_paths(
    dual: tuple[Config, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dataclasses import asdict

    from scripts.steward_recovery import __main__ as cli

    cfg, cp, snap, sha = dual
    raw = asdict(cfg)
    config = cfg.local_backup.parent / "config.json"
    dump(config, json.loads(json.dumps(raw, default=str)))

    # JSON serializes tuple fields to lists; Config.load validates the real file.
    def invoke(*args: str) -> int:
        monkeypatch.setattr(
            sys, "argv", ["steward_recovery", "--config", str(config), *args]
        )
        previous_umask = os.umask(0o077)
        try:
            return cli.main()
        finally:
            os.umask(previous_umask)

    candidate = cfg.local_backup.parent / "cli-stage"
    plists = cfg.local_backup.parent / "cli-plists"
    assert (
        invoke(
            "stage",
            "--snapshot",
            snap.name,
            "--manifest-sha256",
            sha,
            "--checkpoint",
            str(cp),
            "--checkpoint-sha256",
            backup.digest(cp),
            "--destination",
            str(candidate),
            "--reserve-through",
            "10",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "STAGED_NOT_ACTIVATED"
    assert invoke("verify-stage", "--destination", str(candidate)) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "STAGED_NOT_ACTIVATED"
    assert invoke("launch-templates", "--destination", str(plists)) == 0
    assert len(list(plists.glob("*.plist"))) == 3
    # Existing native ACL test independently exercises guard_candidate.
    # Here the CLI dispatch is isolated at the native ACL boundary.
    monkeypatch.setattr(launch, "guard_candidate", lambda *args: {"fixture": True})
    assert (
        invoke(
            "guard-candidate",
            "--destination",
            str(candidate),
            "--plist-dir",
            str(plists),
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"fixture": True}
    watchdog_controls_fixture(cfg, monkeypatch)
    assert invoke("watchdog", "--no-notify") == 0
    monkeypatch.setattr(backup, "run", lambda _: 1)
    assert invoke("backup") == 1


def test_watchdog_missing_continuity_and_regressed_watermark(
    fixture: tuple[Config, Path],
) -> None:
    from dataclasses import replace

    cfg, cp = fixture
    with pytest.raises(ValueError, match="watermark regressed"):
        watchdog.snapshot(replace(cfg, monitor_after=99), time.time())
    cp.unlink()
    with pytest.raises(ValueError, match="continuity inputs"):
        watchdog.snapshot(cfg, time.time())


def test_watchdog_unavailable_controls_and_invalid_snapshot(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    watchdog_controls_fixture(cfg, monkeypatch)
    status = cfg.local_backup / "status.json"
    data = json.loads(status.read_bytes())
    data["external"] = "snapshot-20260101T000000Z-87654321"
    dump(status, data)
    assert watchdog.controls(cfg, time.time())["backup_status"] == "FAILED"
    monkeypatch.setattr(watchdog.sys, "platform", "linux")
    with pytest.raises(ValueError, match="macOS"):
        watchdog.controls(cfg, time.time())
    assert watchdog.run(cfg, True) == 1
    report = json.loads((cfg.watchdog_dir / "status.json").read_bytes())
    assert report["control_check"] == "UNAVAILABLE"
    assert report["error_type"] == "ValueError"


def test_watchdog_state_symlink_and_atomic_failure(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    path = cfg.watchdog_dir / "status.json"
    path.symlink_to(cfg.camp_dir / "ledger.json")
    with pytest.raises(ValueError, match="state symlink"):
        watchdog.read_state(path)
    path.unlink()

    def fail(*_: Any) -> None:
        raise OSError("synthetic interrupted rename")

    monkeypatch.setattr(watchdog.os, "replace", fail)
    with pytest.raises(OSError, match="interrupted"):
        watchdog.write_state(path, {"fixture": True})
    assert list(cfg.watchdog_dir.iterdir()) == []


@pytest.mark.parametrize("change", ["device", "inode", "bridge_missing"])
def test_backup_refuses_identity_drift_without_rebinding(
    fixture: tuple[Config, Path], change: str
) -> None:
    cfg, cp = fixture
    j = cfg.journal_dir / "events.sqlite3"
    bridge = cfg.journal_dir / "epoch-bridge.json"
    original = backup.digest(j)
    checkpoint = cp.read_bytes()
    if change == "bridge_missing":
        bridge.unlink()
    else:
        value = json.loads(bridge.read_bytes())
        value["identity"][0 if change == "device" else 1] += 1
        dump(bridge, value)
    before = bridge.read_bytes() if bridge.exists() else None
    assert backup.run(cfg) == 1
    status = json.loads((cfg.local_backup / "status.json").read_bytes())
    assert status["status"] == "FAILED"
    assert status["local"] is None and status["external"] is None
    assert (
        "identity changed" in status["error"]
        if change != "bridge_missing"
        else "epoch bridge" in status["error"]
    )
    assert backup.digest(j) == original and cp.read_bytes() == checkpoint
    assert (bridge.read_bytes() if bridge.exists() else None) == before
    assert not list(cfg.local_backup.glob("snapshot-*"))


@pytest.mark.parametrize(
    "fault",
    [
        "fields",
        "path",
        "relative",
        "python",
        "trackers",
        "trackers_short",
        "trackers_type",
        "roles",
        "watermark",
        "uuid",
        "mount",
        "roots",
        "dbs",
    ],
)
def test_config_refuses_bad_custody(fixture: tuple[Config, Path], fault: str) -> None:
    from dataclasses import asdict

    cfg, _ = fixture
    raw = json.loads(json.dumps(asdict(cfg), default=str))
    if fault == "fields":
        raw["extra"] = True
    elif fault == "path":
        raw["journal_dir"] = None
    elif fault == "relative":
        raw["journal_dir"] = "."
    elif fault == "python":
        raw["python"] = "/nonexistent/fixture-python"
    elif fault == "trackers":
        raw["tracker_ids"] = [11, 11, 12]
    elif fault == "trackers_short":
        raw["tracker_ids"] = [11, 12]
    elif fault == "trackers_type":
        raw["tracker_ids"] = [11, 12, "13"]
    elif fault == "roles":
        raw["roles"] = ["invalid role"]
    elif fault == "watermark":
        raw["monitor_after"] = -1
    elif fault == "uuid":
        raw["volume_uuid"] = "invalid"
    elif fault == "mount":
        raw["external_backup"] = str(cfg.external_mount / "sub" / "backup")
    elif fault == "roots":
        raw["camp_dir"] = str(cfg.journal_dir)
    else:
        raw["dispatch_db"] = str(cfg.general_inbox)
    with pytest.raises(ValueError):
        Config.from_dict(raw)


def test_the_github_tool_may_be_named_by_its_lasting_link(
    fixture: tuple[Config, Path], tmp_path: Path
) -> None:
    """An upgrade removes the tool's versioned folder and moves the link."""
    from dataclasses import asdict

    cfg, cp = fixture
    root = tmp_path.resolve() / "brew"
    (root / "bin").mkdir(parents=True)
    link = root / "bin/gh"
    raw = json.loads(json.dumps(asdict(cfg), default=str)) | {"gh": str(link)}
    for version in ("1.0", "2.0"):
        tool = root / version / "gh"
        tool.parent.mkdir()
        tool.write_text(f"#!/bin/sh\necho {version}\n")
        tool.chmod(0o700)
        link.unlink(missing_ok=True)
        link.symlink_to(tool)
        named = Config.from_dict(raw)
        dest = cfg.local_backup.parent / f"launch-{version}"
        launch.generate(named, cp, dest)
        agent = plistlib.loads(
            (dest / "org.dutchbay.steward-persist.plist").read_bytes()
        )
        args = agent["ProgramArguments"]
        command = args[args.index("--gh") + 1]
        assert command == str(link)
        assert subprocess.check_output([command], text=True).strip() == version


@pytest.mark.parametrize(
    "fault", ["none", "empty", "nul", "relative", "dots", "folder"]
)
def test_the_github_tool_path_is_still_checked(
    fixture: tuple[Config, Path], tmp_path: Path, fault: str
) -> None:
    from dataclasses import asdict

    cfg, _ = fixture
    root = tmp_path.resolve()
    (root / "real").mkdir()
    (root / "linked").symlink_to(root / "real")
    wrong = {
        "none": None,
        "empty": "",
        "nul": f"{root}/g\x00h",
        "relative": "gh",
        "dots": f"{root}/real/..",
        "folder": f"{root}/linked/gh",
    }
    raw = json.loads(json.dumps(asdict(cfg), default=str)) | {"gh": wrong[fault]}
    with pytest.raises(ValueError, match="explicit absolute|program folder"):
        Config.from_dict(raw)


@pytest.mark.parametrize("name", ["collector_plist", "checkout", "journal_dir"])
def test_no_other_path_may_be_a_link(
    fixture: tuple[Config, Path], tmp_path: Path, name: str
) -> None:
    from dataclasses import asdict

    cfg, _ = fixture
    raw = json.loads(json.dumps(asdict(cfg), default=str))
    link = tmp_path.resolve() / "link"
    link.symlink_to(raw[name])
    with pytest.raises(ValueError, match="non-symlink"):
        Config.from_dict(raw | {name: str(link)})


def test_four_tracker_journal_needs_matching_scope(
    fixture: tuple[Config, Path], tmp_path: Path
) -> None:
    from dataclasses import asdict

    cfg, _ = fixture
    j = cfg.journal_dir / "events.sqlite3"
    with closing(sqlite3.connect(j)) as db:
        db.execute("insert into anchors values(14,0,NULL,NULL)")
        db.commit()
    dst = tmp_path / "four.sqlite3"
    with pytest.raises(ValueError, match="tracker scope mismatch"):
        backup.snapshot(j, dst, "journal", cfg.tracker_ids)
    raw = json.loads(json.dumps(asdict(cfg), default=str))
    raw["tracker_ids"] = [11, 12, 13, 14]
    four = Config.from_dict(raw)
    assert four.tracker_ids == (11, 12, 13, 14)
    assert backup.snapshot(j, tmp_path / "ok.sqlite3", "journal", four.tracker_ids)


def test_config_private_and_outside_git(fixture: tuple[Config, Path]) -> None:
    from scripts.steward_recovery.config import outside_git, private_dir

    cfg, _ = fixture
    p = cfg.local_backup.parent
    file = p / "bad-config.json"
    dump(file, {})
    file.chmod(0o644)
    with pytest.raises(ValueError, match="private config"):
        Config.load(file)
    with pytest.raises(ValueError, match="existing canonical"):
        private_dir(p / "missing")
    folder = p / "public"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)  # Explicit mode: independent of the caller umask.
    with pytest.raises(ValueError, match="owner-only"):
        private_dir(folder)
    (folder / ".git").mkdir()
    with pytest.raises(ValueError, match="outside Git"):
        outside_git(folder / "candidate")


@pytest.mark.parametrize(
    "fault",
    ["status", "identity", "tip", "ack_count", "reservation", "checkpoint", "bridge"],
)
def test_stage_receipt_refuses_logical_drift(
    dual: tuple[Config, Path, Path, str], fault: str
) -> None:
    cfg, _, _, _ = dual
    dest = cfg.local_backup.parent / "stage-drift"
    stage(dual, dest, 10)
    recpath = dest / "recovery-candidate.json"
    record = json.loads(recpath.read_bytes())
    if fault == "status":
        record["status"] = "ACTIVE"
    elif fault == "identity":
        record["new_identity"] = [0, 0]
    elif fault == "tip":
        record["verified_prefix_tip"] += 1
    elif fault == "ack_count":
        record["ack_count"] += 1
    elif fault == "reservation":
        record["reserved_interval"][1] += 1
    else:
        p = dest / (
            "steward-delta.json"
            if fault == "checkpoint"
            else "journal/epoch-bridge.json"
        )
        value = json.loads(p.read_bytes())
        value["identity"] = [0, 0]
        dump(p, value)
        record["checkpoint_sha256" if fault == "checkpoint" else "bridge_sha256"] = (
            backup.digest(p)
        )
    dump(recpath, record)
    with pytest.raises(ValueError):
        recovery.verify_stage(dest)


@pytest.mark.parametrize(
    "fault",
    ["manifest_symlink", "schema", "unexpected", "logical", "boundary", "anchor"],
)
def test_backup_manifest_logical_refusals(
    dual: tuple[Config, Path, Path, str], fault: str
) -> None:
    cfg, _, folder, _ = dual
    path = folder / "manifest.json"
    record = json.loads(path.read_bytes())
    if fault == "manifest_symlink":
        target = cfg.local_backup.parent / "manifest-copy.json"
        dump(target, record)
        path.unlink()
        path.symlink_to(target)
    else:
        if fault == "schema":
            record["schema"] = "invalid"
        elif fault == "unexpected":
            record["files"]["other.json"] = {}
        elif fault == "logical":
            record["files"]["events.sqlite3"]["verified"]["tip"] += 1
        elif fault == "boundary":
            record["epoch"] += 1
        else:
            bridge = folder / "epoch-bridge.json"
            value = json.loads(bridge.read_bytes())
            value["anchor_hash"] = "0" * 64
            dump(bridge, value)
            record["files"]["epoch-bridge.json"].update(
                sha256=backup.digest(bridge), bytes=bridge.stat().st_size
            )
        dump(path, record)
    with pytest.raises(ValueError):
        backup.verify(folder, cfg.tracker_ids)


def test_backup_lock_and_insufficient_space(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    cfg, _ = fixture

    def busy(*args: Any) -> None:
        raise BlockingIOError()

    with monkeypatch.context() as m:
        m.setattr(backup.fcntl, "flock", busy)
        assert backup.run(cfg) == 75
        assert not (cfg.local_backup / "status.json").exists()
    monkeypatch.setattr(
        backup.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(100, 99, 1)
    )
    with pytest.raises(ValueError, match="insufficient backup space"):
        backup.make(cfg)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "schema",
        "foreign",
        "empty",
        "scope",
        "count",
        "lane",
        "receipt",
        "payload",
        "kind",
    ],
)
def test_backup_inspection_refuses_invalid_database(
    fixture: tuple[Config, Path], fault: str
) -> None:
    cfg, _ = fixture
    j = cfg.journal_dir / "events.sqlite3"
    kind = "journal"
    if fault == "missing":
        j = j.with_name("absent")
    elif fault == "kind":
        kind = "unknown"
    elif fault in ("lane", "receipt", "payload"):
        j = cfg.general_inbox
        kind = "inbox-general"
        with closing(sqlite3.connect(j)) as db:
            if fault == "lane":
                db.execute("update inbox_meta set lane='restricted'")
            else:
                db.execute(
                    "insert into inbox values('fixture','role-a','subject','{}',0)"
                )
                if fault == "receipt":
                    db.execute("insert into receipts values('fixture','role-b')")
            db.commit()
    else:
        with closing(sqlite3.connect(j)) as db:
            if fault == "schema":
                db.execute("pragma user_version=0")
            elif fault == "foreign":
                db.executescript(
                    "create table parent(id primary key);create table child(id references parent(id));insert into child values(1);"
                )
            elif fault == "empty":
                db.execute("delete from events")
            elif fault == "scope":
                db.execute("delete from anchors where issue=13")
            else:
                db.execute("update anchors set count=99 where issue=11")
            db.commit()
    with pytest.raises(ValueError):
        backup.inspect(j, kind, cfg.tracker_ids)


@pytest.mark.parametrize(
    "fault",
    ["name", "overlap", "permissions", "reserve", "missing_anchor", "missing_version"],
)
def test_stage_additional_refusals(
    dual: tuple[Config, Path, Path, str], fault: str
) -> None:
    cfg, cp, p, sha = dual
    dest = cfg.local_backup.parent / "refused"
    name = p.name
    reserve = None
    if fault == "name":
        name = "invalid"
    elif fault == "overlap":
        dest = cfg.journal_dir / "staging"
    elif fault == "permissions":
        cp.chmod(0o644)
    elif fault == "reserve":
        reserve = 1
    else:
        value = json.loads(cp.read_bytes())
        if fault == "missing_anchor":
            value["through"] = 0
        else:
            value["versions"][0]["seq"] = 999
        dump(cp, value)
    with pytest.raises(ValueError):
        recovery.stage(cfg, name, sha, cp, backup.digest(cp), dest, reserve)
    assert not dest.exists()


def test_external_collision(dual: tuple[Config, Path, Path, str]) -> None:
    cfg, _, p, _ = dual
    with pytest.raises(ValueError, match="collision"):
        backup.copy_to_external(p, cfg)


def test_launch_guard_early_refusals(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    root = cfg.local_backup.parent
    assert not launch.guard_present(root / "missing", "fixture")
    with monkeypatch.context() as m:
        m.setattr(launch.sys, "platform", "linux")
        with pytest.raises(ValueError, match="macOS ACL"):
            launch.guard_candidate(cfg, root / "candidate", root / "launch")
    monkeypatch.setattr(launch.sys, "platform", "darwin")
    with pytest.raises(ValueError, match="overlaps"):
        launch.guard_candidate(cfg, cfg.journal_dir, cfg.journal_dir / "launch")
    d = root / "candidate"
    plist_dir = root / "launch"
    d.mkdir(mode=0o700)
    plist_dir.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="within recovery"):
        launch.guard_candidate(cfg, d, plist_dir)


def test_mount_identity_refused(
    fixture: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = fixture
    monkeypatch.setattr(
        backup.subprocess,
        "check_output",
        lambda *a, **k: plistlib.dumps(
            {"VolumeUUID": "wrong", "MountPoint": str(cfg.external_mount)}
        ),
    )
    with pytest.raises(ValueError, match="expected external volume"):
        backup.check_mount(cfg)
