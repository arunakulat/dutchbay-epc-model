"""Back up, ingest and record a ledger of semantic dispositions (#2670).

A disposition is one verdict on one exact version of a tracker comment. The ledgers
under ``docs/governance/dispositions/`` hold them as JSON lines. ``apply`` runs in a
fixed order and stops at the first failed check:

1. back up the journal, the register and the search index, and check each copy;
2. re-link the register to the journal when macOS has only renumbered the disk;
3. collect the trackers once with ``steward_persist`` (skip with ``--no-collect``);
4. record the verdicts with the installed, hash-pinned recorder and read them back;
5. rebuild and verify the search index, then write a receipt.

A verdict sorts a comment. It accepts no work, closes no issue and changes no HOLD.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # mypy names scripts/ modules by basename (no __init__.py)
    import camp_runtime
    import steward_persist
    import steward_registry
    import steward_semantic_ingest as ingest
else:
    if not __package__:  # run as a file: make ``scripts`` importable
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts import camp_runtime, steward_persist, steward_registry
    from scripts import steward_semantic_ingest as ingest

JOURNAL = "events.sqlite3"
HISTORY = "historical-work.sqlite3"
REGISTRY = "general-registry.sqlite3"
LOCK = "historical-work.lock"
RECORDER = "camp_history_work.py"
CURSOR = "semantic_event_cursor_v1"
BATCH = 100  # the recorder takes at most this many in one transaction
MIN_REASON, MIN_ACTION = 35, 12  # the recorder's own minimum lengths
FIELDS = frozenset(
    {"tracker", "id", "sha", "state", "scopes", "reason", "evidence", "next_action"}
)
SELECT = (
    "SELECT state,scopes,reason,evidence,next_action FROM dispositions "
    "WHERE tracker=? AND id=? AND sha=?"
)


class Stopped(RuntimeError):
    """A check failed; the message says which, and what was left unwritten."""


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def key(item: dict[str, Any]) -> tuple[str, str, str]:
    return item["tracker"], item["id"], item["sha"]


def load_ledger(paths: Sequence[Path]) -> list[dict[str, Any]]:
    """Read JSON-lines ledgers; refuse malformed, restricted or repeated records."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for path in paths:
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            where = f"{path.name}:{number}"
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise Stopped(f"{where} is not JSON") from exc
            if not isinstance(item, dict) or set(item) != FIELDS:
                raise Stopped(f"{where} must have exactly the ledger fields")
            if item["tracker"] not in steward_registry.PUBLIC_TRACKERS:
                raise Stopped(f"{where} is not on a public tracker")
            if (
                len(item["reason"].strip()) < MIN_REASON
                or len(item["next_action"].strip()) < MIN_ACTION
                or not item["scopes"]
                or not item["evidence"]
            ):
                raise Stopped(
                    f"{where} needs a scope, a reason, evidence and an action"
                )
            if key(item) in seen:
                raise Stopped(f"{where} repeats an earlier record")
            seen.add(key(item))
            items.append(item)
    if not items:
        raise Stopped("the ledger is empty")
    return items


def readonly(path: Path) -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10))


def back_up(files: Sequence[Path], root: Path, stamp: str) -> Path:
    """Copy each database with SQLite's own backup and check every copy."""
    folder = root / f"before-dispositions-{stamp}"
    folder.mkdir(mode=0o700)
    manifest: dict[str, Any] = {"created_utc": stamp, "files": {}}
    for path in files:
        copy = folder / path.name
        with readonly(path) as source, closing(sqlite3.connect(copy)) as target:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Stopped(f"the backup of {path.name} failed its integrity check")
        manifest["files"][path.name] = {
            "bytes": copy.stat().st_size,
            "sha256": file_sha(copy),
        }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=1), "utf-8")
    return folder


@contextmanager
def history_lock(directory: Path) -> Iterator[None]:
    with open(directory / LOCK, "a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Stopped("another program is using the register") from exc
        yield


def relink(journal: Path, history: Path, backup: Path) -> str:
    """Accept a renumbered disk; refuse a different journal file or history.

    The register names its journal by device and inode. macOS may give a disk a new
    device number at restart. The inode and the digest of the last ingested event must
    both still match, otherwise the journal is not the one the register was reading.
    """
    with closing(sqlite3.connect(history, timeout=10)) as db, readonly(journal) as j:
        row = db.execute("SELECT value FROM meta WHERE key=?", (CURSOR,)).fetchone()
        if row is None:
            raise Stopped("the register has no ingest position")
        cursor = json.loads(row[0])
        before, now = cursor["identity"], ingest.identity(journal)
        if before == now:
            return "unchanged"
        if before[1] != now[1]:
            raise Stopped("the journal is a different file, not a renumbered disk")
        if ingest.anchor(j, cursor["through"]) != cursor["anchor"]:
            raise Stopped("the journal does not match the register's position")
        cursor["identity"] = now
        with db:
            db.execute(
                "UPDATE meta SET value=? WHERE key=?", (ingest.encode(cursor), CURSOR)
            )
        receipt = {"before": before, "after": now, "through": cursor["through"]}
        (backup / "relink-receipt.json").write_text(json.dumps(receipt), "utf-8")
        return f"device {before[0]} -> {now[0]}"


def collect(journal_dir: Path, history: Path, registry: Path, api: Any) -> None:
    project = steward_persist.semantic_projection(journal_dir, history, registry)
    with steward_persist.connect(journal_dir) as db:
        steward_persist.run(
            db, api, threading.Event(), max_polls=1, project=project, state=journal_dir
        )
        gap = db.execute("SELECT gap FROM health").fetchone()[0]
    health = json.loads((journal_dir / steward_persist.SEMANTIC_HEALTH).read_text())
    if gap or health["status"] != "OK":
        raise Stopped(
            f"collection did not finish (gap={gap}, projection={health['status']}); "
            "no verdict was written"
        )


def load_recorder(path: Path, pin: str) -> Any:
    """Import the installed recorder only if it is byte-for-byte the pinned one."""
    if file_sha(path) != pin:
        raise Stopped(f"{path.name} is not the pinned recorder")
    spec = importlib.util.spec_from_file_location("camp_history_work", path)
    if spec is None or spec.loader is None:
        raise Stopped(f"cannot import {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stored(db: sqlite3.Connection, item: dict[str, Any]) -> tuple[Any, ...] | None:
    row = db.execute(SELECT, key(item)).fetchone()
    if row is None:
        return None
    return row[0], json.loads(row[1]), row[2], json.loads(row[3]), row[4]


def wanted(item: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(
        item[name] for name in ("state", "scopes", "reason", "evidence", "next_action")
    )


def record(
    recorder: Any, history: Path, items: list[dict[str, Any]], replace: bool
) -> dict[str, int]:
    """Write the verdicts that differ from the register and read every one back."""
    db = recorder.connect(history)
    try:
        for item in items:
            if not db.execute(
                "SELECT 1 FROM sources WHERE tracker=? AND id=? AND sha=?", key(item)
            ).fetchone():
                raise Stopped(
                    f"{item['tracker']}/{item['id']} is not in the register with that "
                    "text; no verdict was written"
                )
        current = [stored(db, item) for item in items]
        changed = [i for i, old in zip(items, current, strict=True) if old != wanted(i)]
        conflicts = sum(
            old is not None and old != wanted(item) and old[0] != "REVIEWED_OPEN"
            for item, old in zip(items, current, strict=True)
        )
        if conflicts and not replace:
            raise Stopped(
                f"{conflicts} closed verdicts in the register differ from the ledger; "
                "use --replace to overwrite them. No verdict was written"
            )
        for start in range(0, len(changed), BATCH):
            recorder.record(db, changed[start : start + BATCH])
        if any(stored(db, item) != wanted(item) for item in items):
            raise Stopped("a recorded verdict does not match; restore the backup")
        if (
            db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone() is not None
        ):
            raise Stopped("the register failed its checks; restore the backup")
        return {"written": len(changed), "already recorded": len(items) - len(changed)}
    finally:
        db.close()


def counts(history: Path) -> dict[str, int]:
    with readonly(history) as db:
        return dict(
            db.execute(
                "SELECT coalesce(d.state,'UNDECIDED'),count(*) FROM sources s "
                "LEFT JOIN dispositions d USING(tracker,id,sha) GROUP BY 1"
            ).fetchall()
        )


def undecided(history: Path) -> list[str]:
    """Current comments on public trackers that still have no verdict."""
    marks = ",".join("?" * len(steward_registry.PUBLIC_TRACKERS))
    with readonly(history) as db:
        rows = db.execute(
            "SELECT s.tracker,s.id FROM sources s LEFT JOIN dispositions d "
            "USING(tracker,id,sha) WHERE d.id IS NULL AND s.current_version=1 "
            f"AND s.tracker IN ({marks}) ORDER BY 1,2",
            steward_registry.PUBLIC_TRACKERS,
        ).fetchall()
    return [f"{tracker}/{ident}" for tracker, ident in rows]


def apply(
    ledger: Sequence[Path],
    journal_dir: Path,
    history_dir: Path,
    backup_root: Path,
    *,
    api: Any = None,
    replace: bool = False,
    pin: str | None = None,
    say: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run every step. ``api=None`` skips collection."""
    items = load_ledger(ledger)
    journal_dir, history_dir = journal_dir.resolve(), history_dir.resolve()
    journal, registry = journal_dir / JOURNAL, journal_dir / REGISTRY
    history, tool = history_dir / HISTORY, history_dir / RECORDER
    for path in (journal, history, registry, tool):
        if not path.is_file():
            raise Stopped(f"missing {path.name}")
    recorder = load_recorder(tool, pin or camp_runtime.PREDECESSOR[RECORDER])
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    with steward_persist.singleton(journal_dir):
        backup = back_up((journal, history, registry), backup_root, stamp)
        say(f"1/5 backup checked: {backup}")
        before = counts(history)
        with history_lock(history_dir):
            say(f"2/5 journal link: {relink(journal, history, backup)}")
        if api is None:
            say("3/5 collection skipped")
        else:
            collect(journal_dir, history, registry, api)
            say("3/5 trackers collected")
        with history_lock(history_dir):
            result = record(recorder, history, items, replace)
        say(f"4/5 verdicts written and read back: {result}")
        steward_registry.build(history, registry, "general")
        with closing(steward_registry.ro(registry)) as db:
            steward_registry.verify(db, "general")
        say("5/5 search index rebuilt and checked")
    receipt = {
        "at": stamp,
        "backup": str(backup),
        "ledger": {path.name: file_sha(path) for path in ledger},
        "result": result,
        "before": before,
        "after": counts(history),
        "undecided_public": undecided(history),
    }
    (backup / "receipt.json").write_text(json.dumps(receipt, indent=1), "utf-8")
    return receipt


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="validate ledger files; opens no database")
    run = sub.add_parser("apply", help="back up, ingest and record a ledger")
    for command in (check, run):
        command.add_argument("ledger", type=Path, nargs="+")
    run.add_argument("--journal-dir", type=Path, required=True)
    run.add_argument("--history-dir", type=Path, required=True)
    run.add_argument("--backup-root", type=Path, required=True)
    run.add_argument("--gh", default="gh", help="GitHub CLI used for collection")
    run.add_argument("--no-collect", action="store_true")
    run.add_argument(
        "--replace", action="store_true", help="overwrite closed verdicts that differ"
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            print(f"{len(load_ledger(args.ledger))} verdicts, all well formed")
            return 0
        os.umask(0o077)
        api = None if args.no_collect else steward_persist.GitHub(args.gh)
        receipt = apply(
            args.ledger,
            args.journal_dir,
            args.history_dir,
            args.backup_root,
            api=api,
            replace=args.replace,
        )
    except (Stopped, ValueError, OSError, sqlite3.Error) as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=1))
    print("DONE")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
