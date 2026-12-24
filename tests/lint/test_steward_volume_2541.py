"""#2541: STEWARD accepts a renumbered disk only when its permanent ID still matches."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_persist as persist
from scripts import steward_semantic_ingest as ingest
from scripts import steward_volume as volume
from scripts.steward_recovery import backup, watchdog
from scripts.steward_recovery.config import Config
from tests.lint import test_steward_recovery as recovery_tests
from tests.lint import test_steward_semantic_ingest as ingest_tests
from tests.lint.test_steward_semantic_rollout_2541 import raw_config

DISK = "11111111-2222-4333-8444-555555555555"
OTHER = "99999999-2222-4333-8444-555555555555"
state = recovery_tests.fixture  # the synthetic journal, bridge, checkpoint and config


@pytest.mark.parametrize(
    ("current", "recorded_uuid", "current_uuid", "same"),
    [
        ([1, 7], None, None, True),
        ([1, 7], DISK, DISK, True),
        ([1, 7], DISK, OTHER, False),
        ([1, 7], None, DISK, True),
        ([2, 7], DISK, DISK, True),
        ([2, 7], DISK, OTHER, False),
        ([2, 7], None, DISK, False),
        ([2, 7], DISK, None, False),
        ([1, 8], DISK, DISK, False),
        ([1], DISK, DISK, False),
    ],
)
def test_only_a_proven_renumbering_is_the_same_file(
    current: list[int], recorded_uuid: str | None, current_uuid: str | None, same: bool
) -> None:
    assert volume.same_file([1, 7], current, recorded_uuid, current_uuid) is same


def test_volume_uuid_on_this_machine(tmp_path: Path) -> None:
    found = volume.volume_uuid(tmp_path)
    if sys.platform != "darwin":
        assert found is None
    else:
        assert found is not None and len(found) == 36 and found == found.upper()
        assert volume.volume_uuid(tmp_path / "absent") is None


def renumber(path: Path, position: int = 0) -> None:
    value = json.loads(path.read_bytes())
    value["identity"][position] += 1
    recovery_tests.dump(path, value)


def outcome(cfg: Config) -> dict[str, Any]:
    backup.run(cfg)
    result: dict[str, Any] = json.loads((cfg.local_backup / "status.json").read_bytes())
    return result


@pytest.mark.parametrize(
    ("configured", "found", "position", "error"),
    [
        (DISK, DISK, 0, None),
        (DISK, OTHER, 0, "identity changed"),
        (DISK, None, 0, "volume identity unavailable"),
        (None, DISK, 0, "identity changed"),
        (DISK, DISK, 1, "identity changed"),
    ],
)
def test_backup_after_a_restart(
    state: tuple[Config, Path],
    monkeypatch: pytest.MonkeyPatch,
    configured: str | None,
    found: str | None,
    position: int,
    error: str | None,
) -> None:
    cfg = replace(state[0], journal_volume_uuid=configured)
    bridge = cfg.journal_dir / "epoch-bridge.json"
    renumber(bridge, position)
    before = bridge.read_bytes()
    monkeypatch.setattr(volume, "volume_uuid", lambda _: found)
    monkeypatch.setattr(backup, "check_mount", lambda _: None)
    status = outcome(cfg)
    assert bridge.read_bytes() == before  # never rewritten
    if error:
        assert status["status"] == "FAILED" and error in status["error"]
        assert not list(cfg.local_backup.glob("snapshot-*"))
    else:
        assert status["status"] == "OK"
        saved = cfg.local_backup / status["local"]
        assert backup.verify(saved, cfg.tracker_ids)


@pytest.mark.parametrize("found", [DISK, OTHER])
@pytest.mark.parametrize("renumbered", ["bridge", "checkpoint", "both"])
def test_watchdog_after_a_restart(
    state: tuple[Config, Path],
    monkeypatch: pytest.MonkeyPatch,
    renumbered: str,
    found: str,
) -> None:
    cfg, checkpoint = replace(state[0], journal_volume_uuid=DISK), state[1]
    if renumbered != "checkpoint":
        renumber(cfg.journal_dir / "epoch-bridge.json")
    if renumbered != "bridge":
        renumber(checkpoint)
    monkeypatch.setattr(volume, "volume_uuid", lambda _: found)
    now = watchdog.time.time()
    if found == DISK:
        assert watchdog.snapshot(cfg, now)["collector_fresh"]
    else:
        with pytest.raises(ValueError, match="identity mismatch"):
            watchdog.snapshot(cfg, now)


def test_watchdog_refuses_a_checkpoint_of_another_file(
    state: tuple[Config, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = replace(state[0], journal_volume_uuid=DISK)
    renumber(state[1], 1)
    monkeypatch.setattr(volume, "volume_uuid", lambda _: DISK)
    with pytest.raises(ValueError, match="checkpoint source identity"):
        watchdog.snapshot(cfg, watchdog.time.time())


def cursor(history: Path) -> dict[str, Any]:
    with closing(sqlite3.connect(history)) as db:
        found = db.execute("SELECT value FROM meta WHERE key=?", (ingest.CURSOR,))
        value: dict[str, Any] = json.loads(found.fetchone()[0])
    return value


def shift(history: Path, position: int) -> None:
    value = cursor(history)
    value["identity"][position] += 1
    with closing(sqlite3.connect(history)) as db, db:
        db.execute(
            "UPDATE meta SET value=? WHERE key=?", (ingest.encode(value), ingest.CURSOR)
        )


@pytest.mark.parametrize(
    ("at_first", "later", "position", "accepted"),
    [
        (DISK, DISK, 0, True),
        (DISK, OTHER, 0, False),
        (DISK, None, 0, False),
        (None, DISK, 0, False),
        (DISK, DISK, 1, False),
    ],
)
def test_ingest_after_a_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at_first: str | None,
    later: str | None,
    position: int,
    accepted: bool,
) -> None:
    journal, history = ingest_tests.fixture(tmp_path)
    ingest_tests.emit(journal, 10, 1, "before the restart", 1, "CREATED")
    monkeypatch.setattr(volume, "volume_uuid", lambda _: at_first)
    ingest_tests.project(journal, history)
    shift(history, position)
    stale = cursor(history)
    tip = ingest_tests.emit(journal, 10, 2, "after the restart", 2, "CREATED")
    monkeypatch.setattr(volume, "volume_uuid", lambda _: later)
    if accepted:
        assert ingest_tests.project(journal, history)["through"] == tip
        assert cursor(history)["identity"] == ingest.identity(journal)
    else:
        with pytest.raises(ingest.ProjectionError, match="continuity"):
            ingest_tests.project(journal, history)
        assert cursor(history) == stale


def test_a_renumbered_disk_does_not_excuse_changed_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal, history = ingest_tests.fixture(tmp_path)
    ingest_tests.emit(journal, 10, 1, "original", 1, "CREATED")
    monkeypatch.setattr(volume, "volume_uuid", lambda _: DISK)
    ingest_tests.project(journal, history)
    shift(history, 0)
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("UPDATE events SET payload=replace(payload,'original','altered')")
    with pytest.raises(ingest.ProjectionError, match="continuity"):
        ingest_tests.project(journal, history)


def test_collector_pin_covers_the_volume_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = Path(persist.__file__).parent
    copy = tmp_path / "scripts"
    copy.mkdir()
    for path in scripts.glob("*.py"):
        (copy / path.name).write_bytes(path.read_bytes())
    (tmp_path / "config").mkdir()
    registry = (scripts.parent / "config/trackers.json").read_bytes()
    (tmp_path / "config/trackers.json").write_bytes(registry)
    monkeypatch.setattr(persist, "__file__", str(copy / "steward_persist.py"))
    before = persist.source_digest()
    with open(copy / "steward_volume.py", "a", encoding="utf-8") as handle:
        handle.write("# changed\n")
    assert persist.source_digest() != before


def test_configuration_of_the_journal_volume(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    root.chmod(0o700)
    raw = raw_config(root)
    assert Config.from_dict(raw).journal_volume_uuid is None
    given = Config.from_dict({**raw, "journal_volume_uuid": DISK.lower()})
    assert given.journal_volume_uuid == DISK
    for bad in ("not-a-uuid", 5, ""):
        with pytest.raises(ValueError, match="journal_volume_uuid"):
            Config.from_dict({**raw, "journal_volume_uuid": bad})
