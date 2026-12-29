"""#2670: the disposition tool, on synthetic databases and the real recorder source."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import re
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_dispositions as tool
from scripts import steward_persist as persist
from scripts import steward_registry as registry
from scripts import steward_semantic_ingest as ingest

REPO = Path(__file__).resolve().parents[2]
LEDGERS = sorted((REPO / "docs/governance/dispositions").glob("*-*-*"))
LEDGER = REPO / "docs/governance/dispositions/2026-12-23"
TEMPLATE = REPO / "scripts/camp_runtime/templates/camp_history_work.py.txt"
NOW = 1796600000.0
FIRST = persist.TRACKERS[0]


class FakeGitHub(persist.GitHub):
    """One comment per tracker; ``add`` posts another. No network."""

    def __init__(self) -> None:
        self.rows: dict[int, list[persist.Comment]] = {}
        for number, issue in enumerate(persist.TRACKERS, 1):
            self.add(issue, number, f"comment {number}")

    def add(self, issue: int, ident: int, body: str) -> None:
        when = persist.utc(NOW + ident)
        url = f"https://github.com/{persist.REPO}/issues/{issue}#issuecomment-{ident}"
        self.rows.setdefault(issue, []).append(
            persist.Comment(issue, ident, when, when, url, body, "fixture")
        )

    def anchors(self) -> dict[int, persist.Anchor]:
        return {
            issue: persist.Anchor(len(rows), rows[-1].id, rows[-1].updated)
            for issue, rows in self.rows.items()
        }

    def comments(self, issue: int, since: str | None) -> list[persist.Comment]:
        return [c for c in self.rows[issue] if since is None or c.updated >= since]


class Setup:
    def __init__(self, root: Path) -> None:
        self.journal_dir, self.history_dir = root / "journal", root / "history"
        self.backups, search = root / "backups", root / "search"
        for folder in (self.journal_dir, self.history_dir, self.backups, search):
            folder.mkdir(mode=0o700)
        self.journal = self.journal_dir / tool.JOURNAL
        self.history = self.history_dir / "historical-work.sqlite3"
        self.registry = search / "general-registry.sqlite3"
        self.places = tool.Places(self.journal, self.history, self.registry)
        self.api = FakeGitHub()
        source = TEMPLATE.read_text("utf-8")
        for token, value in {
            "ROOT_LITERAL": repr(str(self.history_dir)),
            "JOURNAL_LITERAL": repr(str(self.journal)),
            "MASTER_TRACKER": str(FIRST),
            "RESTRICTED_TRACKER": registry.PRIVATE_TRACKERS[0],
            "PUBLIC_JOURNAL_TRACKERS_LITERAL": repr(tuple(persist.TRACKERS)),
        }.items():
            source = source.replace("@{" + token + "}@", value)
        recorder = self.history_dir / tool.RECORDER
        recorder.write_text(source, "utf-8")
        self.pin = tool.file_sha(recorder)
        schema = source.split('SCHEMA = """', 1)[1].split('"""', 1)[0]
        with sqlite3.connect(self.history) as db:
            db.executescript(schema)
        with persist.connect(self.journal_dir) as db:
            persist.collect(db, self.api, NOW + 100)
        self.journal.chmod(0o600)
        self.history.chmod(0o600)
        persist.semantic_projection(self.journal_dir, self.history, self.registry)()

    def item(
        self, issue: int, ident: int, body: str, state: str = "OPEN"
    ) -> dict[str, Any]:
        ref = {"tracker": str(issue), "id": str(ident), "sha": ingest.digest(body)}
        return {
            **ref,
            "state": f"REVIEWED_{state}",
            "scopes": ["STEWARD"],
            "reason": "The synthetic comment was read and judged.",
            "evidence": [ref],
            "next_action": "Retain it as history.",
            "judged": dt.datetime.now(dt.UTC).isoformat(),
        }

    def ledger(self, *items: dict[str, Any]) -> Path:
        path = self.backups / "ledger.jsonl"
        path.write_text("".join(json.dumps(i) + "\n" for i in items), "utf-8")
        return path

    def apply(self, *items: dict[str, Any], **options: Any) -> dict[str, Any]:
        options = {"pin": self.pin, "say": lambda _: None, **options}
        return tool.apply(
            [self.ledger(*items)],
            self.places,
            self.backups,
            **options,
        )

    def verdicts(self) -> list[tuple[str, str]]:
        with sqlite3.connect(self.history) as db:
            return db.execute(
                "SELECT id,state FROM dispositions ORDER BY id"
            ).fetchall()

    def recorder(self) -> Any:
        return tool.load_recorder(self.history_dir / tool.RECORDER, self.pin)

    def undo(self, receipt: dict[str, Any], **options: Any) -> dict[str, Any]:
        return tool.undo(
            Path(receipt["backup"]),
            self.places,
            self.backups,
            say=lambda _: None,
            **options,
        )

    def config(self, **change: Any) -> Path:
        """A complete STEWARD settings file for these folders."""
        root = self.backups.parent
        for name in ("local", "mount", "mount/external", "watch"):
            (root / name).mkdir(mode=0o700, exist_ok=True)
        python = Path(sys.executable)
        raw = {
            "journal_dir": self.journal_dir,
            "camp_dir": self.history_dir,
            "dispatch_db": root / "dispatch.sqlite3",
            "general_inbox": root / "general.sqlite3",
            "restricted_inbox": root / "restricted.sqlite3",
            "local_backup": root / "local",
            "external_mount": root / "mount",
            "external_backup": root / "mount/external",
            "watchdog_dir": root / "watch",
            "collector_plist": root / "collector.plist",
            "python": python.parent.resolve() / python.name,
            "checkout": root,
            "collector_checkout": root,
            "gh": root / "gh",
            "semantic_history": self.history,
            "semantic_registry": self.registry,
        }
        settings = {
            **{name: str(value) for name, value in raw.items()},
            "volume_uuid": "12345678-1234-1234-1234-123456789ABC",
            "tracker_ids": [11, 12, 13],
            "roles": ["role-a"],
            "monitor_after": 0,
            "collector_sha256": "a" * 64,
            **change,
        }
        path = root / "config.json"
        path.write_text(json.dumps(settings), "utf-8")
        path.chmod(0o600)
        return path

    def indexed(self) -> int:
        with closing(sqlite3.connect(self.registry)) as index:
            count = "SELECT count(*) FROM evidence WHERE disposition IS NOT NULL"
            return int(index.execute(count).fetchone()[0])

    def move(self, position: int, by: int) -> None:
        """Change the stored device (0) or inode (1) of the journal."""
        with sqlite3.connect(self.history) as db:
            where = (tool.CURSOR,)
            raw = db.execute("SELECT value FROM meta WHERE key=?", where).fetchone()[0]
            cursor = json.loads(raw)
            cursor["identity"][position] += by
            db.execute(
                "UPDATE meta SET value=? WHERE key=?", (ingest.encode(cursor), *where)
            )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path.resolve())


def test_records_reads_back_and_repeats_without_change(setup: Setup) -> None:
    item = setup.item(FIRST, 1, "comment 1")
    receipt = setup.apply(item)
    assert receipt["result"] == {"written": 1, "already recorded": 0}
    assert setup.verdicts() == [("1", "REVIEWED_OPEN")]
    assert f"{FIRST}/1" not in receipt["undecided_public"]
    assert len(receipt["undecided_public"]) == len(persist.TRACKERS) - 1
    with sqlite3.connect(Path(receipt["backup"]) / "historical-work.sqlite3") as copy:
        assert copy.execute("SELECT count(*) FROM dispositions").fetchone() == (0,)
    with sqlite3.connect(setup.registry) as index:
        assert index.execute(
            "SELECT count(*) FROM evidence WHERE disposition='REVIEWED_OPEN'"
        ).fetchone() == (1,)
    again = setup.apply(item)
    assert again["result"] == {"written": 0, "already recorded": 1}


def test_undo_after_a_relink_records_nothing(setup: Setup) -> None:
    """The backup then holds the old disk number, which ingest alone refuses."""
    setup.move(0, 3)
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"))
    assert (Path(receipt["backup"]) / "relink-receipt.json").is_file()
    assert setup.verdicts() and setup.indexed() == 1
    setup.api.add(FIRST, 50, "posted after the run")
    with persist.connect(setup.journal_dir) as db:
        persist.collect(db, setup.api, NOW + 200)
    result = setup.undo(receipt)
    assert setup.verdicts() == [] and setup.indexed() == 0
    assert f"{FIRST}/50" in tool.undecided(setup.history)  # replayed from the journal
    with closing(
        sqlite3.connect(Path(result["backup"]) / "historical-work.sqlite3")
    ) as copy:
        assert copy.execute("SELECT count(*) FROM dispositions").fetchone() == (1,)
    with closing(sqlite3.connect(setup.history)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    persist.semantic_projection(setup.journal_dir, setup.history, setup.registry)()


def test_undo_protects_later_verdicts(setup: Setup) -> None:
    second = persist.TRACKERS[1]
    first = setup.apply(setup.item(FIRST, 1, "comment 1"))
    later = setup.apply(setup.item(second, 2, "comment 2"))
    with pytest.raises(tool.Stopped, match="Nothing was changed"):
        setup.undo(first)
    assert len(setup.verdicts()) == 2
    setup.undo(later)
    setup.undo(first)
    assert setup.verdicts() == []


def test_undo_without_a_receipt_needs_an_explicit_choice(setup: Setup) -> None:
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"))
    (Path(receipt["backup"]) / tool.RECEIPT).unlink()
    with pytest.raises(tool.Stopped, match="--discard-later"):
        setup.undo(receipt)
    setup.undo(receipt, discard_later=True)
    assert setup.verdicts() == []


def test_undo_refuses_an_altered_backup(setup: Setup) -> None:
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"))
    with open(Path(receipt["backup"]) / "historical-work.sqlite3", "ab") as copy:
        copy.write(b"x")
    with pytest.raises(tool.Stopped, match="manifest"):
        setup.undo(receipt)
    assert len(setup.verdicts()) == 1


def test_failed_undo_names_the_state_before_it(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"))

    def fail(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(tool, "restore", fail)
    with pytest.raises(tool.Stopped, match="disk full.*before-undo-"):
        setup.undo(receipt)


FAULTY: list[tuple[dict[str, Any], str]] = [
    ({"scopes": ["NO-SUCH-SCOPE"]}, "invalid scope"),
    (
        {"evidence": [{"tracker": str(FIRST), "id": "1", "sha": "0" * 64}]},
        "evidence source version",
    ),
]


def many(setup: Setup, count: int) -> list[dict[str, Any]]:
    for ident in range(1000, 1000 + count):
        setup.api.add(FIRST, ident, f"comment {ident}")
    with persist.connect(setup.journal_dir) as db:
        persist.collect(db, setup.api, NOW + 5000)
    persist.semantic_projection(setup.journal_dir, setup.history, setup.registry)()
    return [
        setup.item(FIRST, ident, f"comment {ident}")
        for ident in range(1000, 1000 + count)
    ]


@pytest.mark.parametrize(("change", "message"), FAULTY)
def test_a_fault_in_a_later_batch_writes_nothing(
    setup: Setup, change: dict[str, Any], message: str
) -> None:
    items = many(setup, tool.BATCH + 1)
    items[-1].update(change)
    with pytest.raises(tool.Stopped, match=message) as caught:
        setup.apply(*items)
    assert "No verdict was written" in str(caught.value)
    assert f"{FIRST}/{items[-1]['id']}" in str(caught.value)
    assert setup.verdicts() == []


def test_an_interrupted_write_names_its_undo(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rehearsal passes; the second real batch then fails, as a full disk would."""
    items = many(setup, tool.BATCH + 1)
    real, calls = setup.recorder(), []

    class Failing:
        connect = staticmethod(real.connect)

        @staticmethod
        def record(db: sqlite3.Connection, batch: list[dict[str, Any]]) -> Any:
            calls.append(len(batch))
            if len(calls) == 4:
                raise sqlite3.OperationalError("disk full")
            return real.record(db, batch)

    monkeypatch.setattr(tool, "load_recorder", lambda *_: Failing)
    with pytest.raises(tool.Stopped, match="disk full.*run undo on") as caught:
        setup.apply(*items)
    assert len(setup.verdicts()) == tool.BATCH
    backup = str(caught.value).rsplit(" ", 1)[1]
    setup.undo({"backup": backup})
    assert setup.verdicts() == []


def test_records_more_than_one_batch(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool, "BATCH", 1)
    second = persist.TRACKERS[1]
    setup.apply(setup.item(FIRST, 1, "comment 1"), setup.item(second, 2, "comment 2"))
    assert len(setup.verdicts()) == 2


def test_collects_new_comments_first(setup: Setup) -> None:
    setup.api.add(FIRST, 50, "posted later")
    item = setup.item(FIRST, 50, "posted later")
    with pytest.raises(tool.Stopped, match="not in the register"):
        setup.apply(item)
    assert setup.verdicts() == []


def test_collection_makes_a_new_comment_recordable(setup: Setup) -> None:
    setup.api.add(FIRST, 50, "posted later")
    receipt = setup.apply(setup.item(FIRST, 50, "posted later"), api=setup.api)
    assert receipt["result"]["written"] == 1


def test_failed_collection_writes_no_verdict(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> dict[int, persist.Anchor]:
        raise persist.PollError("network_or_cli_failure")

    monkeypatch.setattr(setup.api, "anchors", fail)
    with pytest.raises(tool.Stopped, match="collection did not finish"):
        setup.apply(setup.item(FIRST, 1, "comment 1"), api=setup.api)
    assert setup.verdicts() == []


def test_renumbered_disk_is_relinked(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool.steward_volume, "volume_uuid", lambda _: None)
    setup.move(0, 3)
    with pytest.raises(ValueError):
        persist.semantic_projection(setup.journal_dir, setup.history, setup.registry)()
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"), api=setup.api)
    note = json.loads((Path(receipt["backup"]) / "relink-receipt.json").read_text())
    assert note["before"][0] == note["after"][0] + 3
    assert note["before"][1] == note["after"][1]


def test_different_journal_file_is_refused(setup: Setup) -> None:
    setup.move(1, 1)
    with pytest.raises(tool.Stopped, match="different file"):
        setup.apply(setup.item(FIRST, 1, "comment 1"))
    assert setup.verdicts() == []


def test_a_journal_on_another_disk_is_refused(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded permanent disk ID overrides an equal inode and position."""
    disk, other = ("1" * 8 + "-1111-1111-1111-" + n * 12 for n in "12")
    monkeypatch.setattr(tool.steward_volume, "volume_uuid", lambda _: disk)
    with closing(sqlite3.connect(setup.history)) as db, db:
        db.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
            (ingest.VOLUME, other),
        )
    with pytest.raises(tool.Stopped, match="different disk"):
        setup.apply(setup.item(FIRST, 1, "comment 1"))
    assert setup.verdicts() == []


def test_a_register_without_a_disk_id_is_relinked_and_gains_one(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ingest alone refuses a renumbered disk until the permanent ID is recorded."""
    disk = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setattr(tool.steward_volume, "volume_uuid", lambda _: disk)
    where = (ingest.VOLUME,)
    with closing(sqlite3.connect(setup.history)) as db, db:
        db.execute("DELETE FROM meta WHERE key=?", where)
    setup.move(0, 3)
    with pytest.raises(ValueError, match="continuity"):
        persist.semantic_projection(setup.journal_dir, setup.history, setup.registry)()
    setup.apply(setup.item(FIRST, 1, "comment 1"), api=setup.api)
    with closing(sqlite3.connect(setup.history)) as db:
        found = db.execute("SELECT value FROM meta WHERE key=?", where).fetchone()
    assert found == (disk,)


def test_the_settings_file_names_the_search_index(setup: Setup) -> None:
    """An index left at the old place, beside the journal, is not touched."""
    old = setup.journal_dir / setup.registry.name
    old.write_bytes(b"left over")
    places = tool.Places.load(setup.config())
    assert places == setup.places
    setup.apply(setup.item(FIRST, 1, "comment 1"))
    assert setup.indexed() == 1
    assert old.read_bytes() == b"left over"


def test_settings_without_a_search_index_are_refused(setup: Setup) -> None:
    config = setup.config(semantic_history=None, semantic_registry=None)
    with pytest.raises(tool.Stopped, match="name no semantic_history"):
        tool.Places.load(config)


@pytest.mark.parametrize(
    ("history", "registry"),
    [
        ("historical-work.sqlite3", "historical-work.sqlite3"),
        ("historical-work.sqlite3", "HISTORICAL-WORK.sqlite3"),
        ("historical-work.sqlite3", tool.JOURNAL),
        (tool.JOURNAL, "general-registry.sqlite3"),
    ],
)
def test_databases_sharing_a_file_name_are_refused(
    setup: Setup, history: str, registry: str
) -> None:
    """One backup folder holds all three, so equal names would lose a backup."""
    config = setup.config(
        semantic_history=str(setup.history_dir / history),
        semantic_registry=str(setup.registry.with_name(registry)),
    )
    with pytest.raises(tool.Stopped, match="need different file names"):
        tool.Places.load(config)


def test_changed_history_is_refused(setup: Setup) -> None:
    setup.move(0, 3)
    with sqlite3.connect(setup.journal) as db:
        db.execute("UPDATE events SET observed=observed+1")
        db.execute("UPDATE events SET payload=replace(payload,'comment','changed')")
    with pytest.raises(tool.Stopped, match="register's position"):
        setup.apply(setup.item(FIRST, 1, "comment 1"))
    assert setup.verdicts() == []


def test_closed_verdict_needs_its_name_in_replace(setup: Setup) -> None:
    setup.apply(setup.item(FIRST, 1, "comment 1", "HISTORICAL"))
    changed = setup.item(FIRST, 1, "comment 1", "OPEN")
    with pytest.raises(tool.Stopped, match=f"--replace: {FIRST}/1"):
        setup.apply(changed)
    with pytest.raises(tool.Stopped, match="not in the ledger"):
        setup.apply(changed, replace=[f"{FIRST}/999"])
    assert setup.verdicts() == [("1", "REVIEWED_HISTORICAL")]
    setup.apply(changed, replace=[f"{FIRST}/1"])
    assert setup.verdicts() == [("1", "REVIEWED_OPEN")]


@pytest.mark.parametrize("at", ["2026-12-24T00:00:00+00:00", "no time"])
def test_an_old_ledger_does_not_close_a_newer_open_verdict(
    setup: Setup, at: str
) -> None:
    setup.apply(setup.item(FIRST, 1, "comment 1", "OPEN"))
    old = setup.item(FIRST, 1, "comment 1", "HISTORICAL")
    old["judged"] = "2026-12-23T10:40:02Z"
    with closing(sqlite3.connect(setup.history)) as db, db:
        db.execute("UPDATE dispositions SET at=?", (at,))
    with pytest.raises(tool.Stopped, match="newer than the ledger"):
        setup.apply(old)
    assert setup.verdicts() == [("1", "REVIEWED_OPEN")]


def test_an_older_open_verdict_moves_forward(setup: Setup) -> None:
    setup.apply(setup.item(FIRST, 1, "comment 1", "OPEN"))
    setup.apply(setup.item(FIRST, 1, "comment 1", "HISTORICAL"))
    assert setup.verdicts() == [("1", "REVIEWED_HISTORICAL")]


def test_a_briefly_busy_register_is_waited_for(setup: Setup) -> None:
    handle = open(setup.history_dir / tool.LOCK, "a", encoding="utf-8")
    fcntl.flock(handle, fcntl.LOCK_EX)
    release = threading.Timer(0.4, handle.close)
    release.start()
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"))
    release.join()
    assert receipt["result"]["written"] == 1


def test_unpinned_recorder_and_busy_register_are_refused(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool, "LOCK_WAIT", 0.2)
    item = setup.item(FIRST, 1, "comment 1")
    with pytest.raises(tool.Stopped, match="pinned recorder"):
        setup.apply(item, pin=None)
    with open(setup.history_dir / tool.LOCK, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(tool.Stopped, match="another program kept"):
            setup.apply(item)
    assert setup.verdicts() == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"tracker": registry.PRIVATE_TRACKERS[0]}, "public tracker"),
        ({"extra": 1}, "ledger fields"),
        ({"tracker": int(FIRST)}, "all as text"),
        ({"state": "REVIEWED_BOGUS"}, "unknown verdict"),
        ({"reason": "too short"}, "needs a reason"),
        ({"reason": None}, "needs a reason"),
        ({"next_action": "short"}, "needs a next_action"),
        ({"scopes": []}, "list of scopes"),
        ({"scopes": "STEWARD"}, "list of scopes"),
        ({"evidence": []}, "needs evidence"),
        ({"evidence": [{"tracker": str(FIRST), "id": "1"}]}, "needs evidence"),
        (
            {
                "evidence": [
                    {
                        "tracker": registry.PRIVATE_TRACKERS[0],
                        "id": "1",
                        "sha": "0" * 64,
                    }
                ]
            },
            "evidence that is not on a public tracker",
        ),
        ({"state": "REVIEWED_SUPERSEDED"}, "cites no other record"),
        ({"judged": "2026-12-23T10:40:02"}, "UTC offset"),
        ({"judged": None}, "UTC offset"),
        ({"judged": "2099-01-01T00:00:00Z"}, "in the future"),
        (None, "repeats"),
    ],
)
def test_bad_ledgers_are_refused(
    setup: Setup, change: dict[str, Any] | None, message: str
) -> None:
    item = setup.item(FIRST, 1, "comment 1")
    items = [item, item] if change is None else [{**item, **change}]
    with pytest.raises(tool.Stopped, match=message):
        tool.load_ledger([setup.ledger(*items)])


def test_command_line(
    setup: Setup, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(tool.camp_runtime.PREDECESSOR, tool.RECORDER, setup.pin)
    good = str(setup.ledger(setup.item(FIRST, 1, "comment 1")))
    config = ["--config", str(setup.config())]
    places = [*config, "--backup-root", str(setup.backups)]
    assert tool.main(["check", good]) == 0
    assert tool.main(["check", good, *config]) == 0
    assert "rehearsed: {'written': 1" in capsys.readouterr().out
    assert setup.verdicts() == []
    assert tool.main(["apply", good, *places, "--no-collect"]) == 0
    (backup,) = setup.backups.glob("before-dispositions-*")
    assert tool.main(["undo", str(backup), *places]) == 0
    assert setup.verdicts() == []
    Path(good).write_text("not json\n", "utf-8")
    assert tool.main(["check", good]) == 2
    assert "STOPPED" in capsys.readouterr().err


SECRET = registry.PRIVATE_TRACKERS[0]
SECRET_URL = (
    f"https://api.github.com/repos/{registry.repository(SECRET)}/issues/{SECRET}"
)


class FakeRestricted:
    """The restricted tracker on GitHub, one made-up comment at first. No network."""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.counts: list[int] = []  # overrides, one for each count request
        self.set(900, "private words 900")

    def set(self, ident: int, body: str, later: int = 0) -> None:
        self.rows[ident] = {
            "id": ident,
            "issue_url": SECRET_URL,
            "created_at": persist.utc(NOW + ident),
            "updated_at": persist.utc(NOW + ident + later),
            "body": body,
        }

    def request(self, args: list[str]) -> tuple[Any, dict[str, str]]:
        path = args[-1]
        if "/comments?" not in path:
            count = self.counts.pop(0) if self.counts else len(self.rows)
            return {"comments": count}, {}
        size, page = (int(n) for n in re.findall(r"page=(\d+)", path))
        rows = [self.rows[ident] for ident in sorted(self.rows)]
        return rows[size * (page - 1) : size * page], {}


def secret_ledger(setup: Setup, *items: dict[str, Any]) -> Path:
    path = setup.ledger(*items)
    path.chmod(0o600)
    return path


def restricted(setup: Setup) -> dict[str, list[Any]]:
    """Every stored version of each restricted comment: (current, origin)."""
    found: dict[str, list[Any]] = {}
    with closing(sqlite3.connect(setup.history)) as db:
        for ident, current, origin in db.execute(
            "SELECT id,current_version,origin FROM sources WHERE tracker=? "
            "ORDER BY id,rowid",
            (SECRET,),
        ):
            found.setdefault(ident, []).append((current, origin))
    return found


def bring(setup: Setup, api: Any) -> dict[str, Any]:
    return tool.bring_in_restricted(
        setup.places, setup.backups, api, say=lambda _: None
    )


def test_a_restricted_comment_is_read_judged_and_undone(setup: Setup) -> None:
    api = FakeRestricted()
    said: list[str] = []
    first = bring(setup, api)
    assert first["undecided_restricted"] == [f"{SECRET}/900"]
    item = setup.item(int(SECRET), 900, "private words 900")
    api.set(901, "private words 901")
    receipt = tool.apply(
        [secret_ledger(setup, item)],
        setup.places,
        setup.backups,
        api=api,
        pin=setup.pin,
        lane=tool.RESTRICTED,
        say=said.append,
    )
    assert receipt["result"] == {"written": 1, "already recorded": 0}
    assert receipt["undecided_restricted"] == [f"{SECRET}/901"]
    assert "undecided_public" not in receipt
    assert "private words" not in json.dumps(receipt) + " ".join(said)
    with closing(sqlite3.connect(setup.registry)) as index:
        rows = index.execute("SELECT tracker,body FROM evidence").fetchall()
    assert rows and all(t != SECRET and "private" not in body for t, body in rows)
    setup.undo(receipt)
    assert setup.verdicts() == []
    setup.undo(first)
    assert restricted(setup) == {}
    persist.semantic_projection(setup.journal_dir, setup.history, setup.registry)()


def test_edited_and_deleted_restricted_comments(setup: Setup) -> None:
    api = FakeRestricted()
    api.set(901, "private words 901")
    bring(setup, api)
    again = bring(setup, api)["result"][SECRET]
    assert (again["new versions"], again["changed"]) == (0, 0)
    api.set(900, "new private words", later=50)
    del api.rows[901]
    assert bring(setup, api)["result"][SECRET] == {
        "read": 1,
        "new versions": 1,
        "changed": 1,
        "no longer on GitHub": 1,
    }
    origin = "RESTRICTED_READ"
    assert restricted(setup) == {
        "900": [(0, origin), (1, origin)],
        "901": [(0, origin)],
    }


@pytest.mark.parametrize("counts", [[2, 2], [1, 2]])
def test_an_incomplete_restricted_read_stores_nothing(
    setup: Setup, counts: list[int]
) -> None:
    """A lost page would otherwise look like deleted comments."""
    api = FakeRestricted()
    bring(setup, api)
    api.set(901, "private words 901")
    del api.rows[900]
    api.counts = counts
    with pytest.raises(tool.Stopped, match="Nothing was stored") as caught:
        bring(setup, api)
    assert "private" not in str(caught.value)
    assert list(restricted(setup)) == ["900"]


def test_a_long_restricted_tracker_is_read_page_by_page(setup: Setup) -> None:
    api = FakeRestricted()
    for ident in range(1, 201):
        api.set(ident, f"private words {ident}")
    assert bring(setup, api)["result"][SECRET]["read"] == 201


@pytest.mark.parametrize(
    "change",
    [
        {"issue_url": SECRET_URL + "0"},
        {"id": "900"},
        {"body": None},
        {"updated_at": "yesterday"},
        {"updated_at": "2020-01-01T00:00:00Z"},
    ],
)
def test_a_malformed_restricted_comment_is_refused(
    setup: Setup, change: dict[str, Any]
) -> None:
    api = FakeRestricted()
    api.rows[900].update(change)
    with pytest.raises(tool.Stopped, match="was not read") as caught:
        bring(setup, api)
    assert "private words" not in str(caught.value)
    assert restricted(setup) == {}


def test_an_unreachable_restricted_tracker_is_reported(setup: Setup) -> None:
    class Offline:
        def request(self, args: list[str]) -> Any:
            raise persist.PollError("authentication_or_access")

    with pytest.raises(tool.Stopped, match="authentication_or_access"):
        bring(setup, Offline())


def test_a_public_tracker_cannot_be_read_as_restricted(setup: Setup) -> None:
    api = FakeRestricted()
    with pytest.raises(
        tool.steward_restricted.ReadError, match="restricted tracker only"
    ):
        tool.steward_restricted.read(api.request, str(FIRST))
    with pytest.raises(
        tool.steward_restricted.ReadError, match="restricted tracker only"
    ):
        tool.steward_restricted.store(setup.history, str(FIRST), [])


def test_a_restricted_ledger_must_be_private(setup: Setup) -> None:
    item = setup.item(int(SECRET), 900, "private words 900")
    path = secret_ledger(setup, item)
    assert tool.load_ledger([path], tool.RESTRICTED) == [item]
    with pytest.raises(tool.Stopped, match="not on a public tracker"):
        tool.load_ledger([path])
    path.chmod(0o644)
    with pytest.raises(tool.Stopped, match="owner only"):
        tool.load_ledger([path], tool.RESTRICTED)
    path.chmod(0o600)
    (path.parent / ".git").write_text("gitdir: elsewhere\n", "utf-8")
    with pytest.raises(tool.Stopped, match="inside a Git folder"):
        tool.load_ledger([path], tool.RESTRICTED)
    link = setup.history_dir / "ledger.jsonl"
    link.symlink_to(path)
    with pytest.raises(tool.Stopped, match="inside a Git folder"):
        tool.load_ledger([link], tool.RESTRICTED)


def test_the_lanes_do_not_mix(setup: Setup) -> None:
    public = setup.item(FIRST, 1, "comment 1")
    secret = setup.item(int(SECRET), 900, "private words 900")
    with pytest.raises(tool.Stopped, match="not on a restricted tracker"):
        tool.load_ledger([secret_ledger(setup, public)], tool.RESTRICTED)
    secret["evidence"] = public["evidence"]
    with pytest.raises(tool.Stopped, match="evidence that is not on a restricted"):
        tool.load_ledger([secret_ledger(setup, secret)], tool.RESTRICTED)


def test_restricted_command_line(
    setup: Setup, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(tool.camp_runtime.PREDECESSOR, tool.RECORDER, setup.pin)
    monkeypatch.setattr(persist, "GitHub", lambda _: FakeRestricted())
    config = ["--config", str(setup.config())]
    places = [*config, "--backup-root", str(setup.backups)]
    assert tool.main(["read-restricted", *places]) == 0
    item = setup.item(int(SECRET), 900, "private words 900")
    path = str(secret_ledger(setup, item))
    assert tool.main(["check", path, *config]) == 2
    assert tool.main(["check", path, *config, "--lane", "restricted"]) == 0
    assert tool.main(["apply", path, *places, "--lane", "restricted"]) == 0
    assert setup.verdicts() == [("900", "REVIEWED_OPEN")]
    shown = capsys.readouterr()
    assert "private words" not in shown.out + shown.err


def test_verdict_names_match_the_recorder() -> None:
    match = re.search(r"^STATES = \((.*?)\)", TEMPLATE.read_text("utf-8"), re.M | re.S)
    assert match and set(re.findall(r"REVIEWED_\w+", match[1])) == tool.STATES


@pytest.mark.parametrize("folder", LEDGERS, ids=lambda path: path.name)
def test_published_ledger(folder: Path) -> None:
    files = sorted(folder.glob("tracker-*.jsonl"))
    items = tool.load_ledger(files)
    assert files and {f"tracker-{i['tracker']}.jsonl" for i in items} == {
        path.name for path in files
    }


def test_published_ledger_really_keeps_open_what_it_says_is_open() -> None:
    items = tool.load_ledger(sorted(LEDGER.glob("tracker-*.jsonl")))
    opened = {f"{i['tracker']}/{i['id']}": i for i in items if i["state"] == tool.OPEN}
    issues = {
        number
        for item in opened.values()
        for number in re.findall(r"#(\d+)", item["reason"].split(" State on")[0])
    }
    claims = 0
    for item in items:
        if match := re.search(r"What remains sits on (.*?) kept open", item["reason"]):
            claims += 1
            assert set(re.findall(r"#(\d+)", match[1])) <= issues, item["id"]
        if match := re.search(r"is kept open on (\d+/\d+)", item["reason"]):
            claims += 1
            assert match[1] in opened, item["id"]
            cited = {f"{ref['tracker']}/{ref['id']}" for ref in item["evidence"]}
            assert match[1] in cited, item["id"]
        assert "on its own record" not in item["reason"], item["id"]
    assert claims > 100


def test_a_finished_record_points_to_one_that_is_still_open() -> None:
    """Every follow target in 2026-12-25 was open then and stays open or cleanly settled."""
    as_of_second: dict[str, dict[str, Any]] = {}
    for folder in LEDGERS[:2]:
        for item in tool.load_ledger(sorted(folder.glob("tracker-*.jsonl"))):
            as_of_second[f"{item['tracker']}/{item['id']}"] = item
    latest: dict[str, dict[str, Any]] = dict(as_of_second)
    for folder in LEDGERS[2:]:
        for item in tool.load_ledger(sorted(folder.glob("tracker-*.jsonl"))):
            latest[f"{item['tracker']}/{item['id']}"] = item
    settled = {tool.OPEN, "REVIEWED_HISTORICAL", "REVIEWED_SCOPED_RECEIPT"}
    claims = 0
    for item in tool.load_ledger(sorted(LEDGERS[1].glob("tracker-*.jsonl"))):
        cited = {f"{ref['tracker']}/{ref['id']}" for ref in item["evidence"]}
        if item["state"] == tool.OPEN:
            continue
        for named in re.findall(r"[Ff]ollow (\d+/\d+)", item["next_action"]):
            claims += 1
            assert as_of_second[named]["state"] == tool.OPEN, item["id"]
            assert latest[named]["state"] in settled, item["id"]
            assert named in cited, item["id"]
    assert claims > 5


def test_undecided_modules_stay_open_on_their_own_record() -> None:
    items = tool.load_ledger([LEDGER / "tracker-1353.jsonl"])
    (modules,) = [item for item in items if item["id"] == "7678897970"]
    assert modules["state"] == tool.OPEN


def test_lifted_hold_is_not_published_as_standing() -> None:
    items = tool.load_ledger([LEDGER / "tracker-1713.jsonl"])
    (hold,) = [item for item in items if item["id"] == "7209027885"]
    assert hold["state"] == tool.SUPERSEDED
    assert "7572420596" in {ref["id"] for ref in hold["evidence"]}
