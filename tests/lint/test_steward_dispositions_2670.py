"""#2670: the disposition tool, on synthetic databases and the real recorder source."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_dispositions as tool
from scripts import steward_persist as persist
from scripts import steward_registry as registry
from scripts import steward_semantic_ingest as ingest

REPO = Path(__file__).resolve().parents[2]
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
        self.backups = root / "backups"
        for folder in (self.journal_dir, self.history_dir, self.backups):
            folder.mkdir(mode=0o700)
        self.journal = self.journal_dir / tool.JOURNAL
        self.history = self.history_dir / tool.HISTORY
        self.registry = self.journal_dir / tool.REGISTRY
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
        }

    def ledger(self, *items: dict[str, Any]) -> Path:
        path = self.backups / "ledger.jsonl"
        path.write_text("".join(json.dumps(i) + "\n" for i in items), "utf-8")
        return path

    def apply(self, *items: dict[str, Any], **options: Any) -> dict[str, Any]:
        options = {"pin": self.pin, "say": lambda _: None, **options}
        return tool.apply(
            [self.ledger(*items)],
            self.journal_dir,
            self.history_dir,
            self.backups,
            **options,
        )

    def verdicts(self) -> list[tuple[str, str]]:
        with sqlite3.connect(self.history) as db:
            return db.execute(
                "SELECT id,state FROM dispositions ORDER BY id"
            ).fetchall()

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
    with sqlite3.connect(Path(receipt["backup"]) / tool.HISTORY) as copy:
        assert copy.execute("SELECT count(*) FROM dispositions").fetchone() == (0,)
    with sqlite3.connect(setup.registry) as index:
        assert index.execute(
            "SELECT count(*) FROM evidence WHERE disposition='REVIEWED_OPEN'"
        ).fetchone() == (1,)
    again = tool.record(
        tool.load_recorder(setup.history_dir / tool.RECORDER, setup.pin),
        setup.history,
        [item],
        False,
    )
    assert again == {"written": 0, "already recorded": 1}


def test_restoring_the_register_undoes_a_run(setup: Setup) -> None:
    receipt = setup.apply(setup.item(FIRST, 1, "comment 1"))
    setup.history.write_bytes((Path(receipt["backup"]) / tool.HISTORY).read_bytes())
    assert setup.verdicts() == []
    persist.semantic_projection(setup.journal_dir, setup.history, setup.registry)()
    with sqlite3.connect(setup.registry) as index:
        count = "SELECT count(*) FROM evidence WHERE disposition IS NOT NULL"
        assert index.execute(count).fetchone() == (0,)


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


def test_renumbered_disk_is_relinked(setup: Setup) -> None:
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


def test_changed_history_is_refused(setup: Setup) -> None:
    setup.move(0, 3)
    with sqlite3.connect(setup.journal) as db:
        db.execute("UPDATE events SET observed=observed+1")
        db.execute("UPDATE events SET payload=replace(payload,'comment','changed')")
    with pytest.raises(tool.Stopped, match="register's position"):
        setup.apply(setup.item(FIRST, 1, "comment 1"))
    assert setup.verdicts() == []


def test_closed_verdict_needs_replace(setup: Setup) -> None:
    setup.apply(setup.item(FIRST, 1, "comment 1", "HISTORICAL"))
    changed = setup.item(FIRST, 1, "comment 1", "OPEN")
    recorder = tool.load_recorder(setup.history_dir / tool.RECORDER, setup.pin)
    with pytest.raises(tool.Stopped, match="--replace"):
        tool.record(recorder, setup.history, [changed], False)
    assert setup.verdicts() == [("1", "REVIEWED_HISTORICAL")]
    tool.record(recorder, setup.history, [changed], True)
    assert setup.verdicts() == [("1", "REVIEWED_OPEN")]


def test_unpinned_recorder_and_busy_register_are_refused(setup: Setup) -> None:
    item = setup.item(FIRST, 1, "comment 1")
    with pytest.raises(tool.Stopped, match="pinned recorder"):
        setup.apply(item, pin=None)
    with open(setup.history_dir / tool.LOCK, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(tool.Stopped, match="another program"):
            setup.apply(item)
    assert setup.verdicts() == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"tracker": registry.PRIVATE_TRACKERS[0]}, "public tracker"),
        ({"extra": 1}, "ledger fields"),
        ({"reason": "too short"}, "needs a scope"),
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


def test_command_line(setup: Setup, capsys: pytest.CaptureFixture[str]) -> None:
    good = setup.ledger(setup.item(FIRST, 1, "comment 1"))
    assert tool.main(["check", str(good)]) == 0
    good.write_text("not json\n", "utf-8")
    assert tool.main(["check", str(good)]) == 2
    assert "STOPPED" in capsys.readouterr().err


def test_published_ledger() -> None:
    files = sorted(LEDGER.glob("tracker-*.jsonl"))
    items = tool.load_ledger(files)
    assert files and {f"tracker-{i['tracker']}.jsonl" for i in items} == {
        path.name for path in files
    }
    restricted = set(registry.PRIVATE_TRACKERS)
    states = {f"REVIEWED_{s}" for s in ("OPEN", "HISTORICAL", "SUPERSEDED")} | {
        "REVIEWED_STANDING_DIRECTIVE",
        "REVIEWED_SCOPED_RECEIPT",
    }
    for item in items:
        assert item["state"] in states
        assert item["reason"].strip() and item["next_action"].strip()
        assert item["scopes"] and item["evidence"]
        assert not restricted & {ref["tracker"] for ref in item["evidence"]}
