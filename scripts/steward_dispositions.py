"""Back up, ingest and record a ledger of semantic dispositions (#2670).

A disposition is one verdict on one exact version of a tracker comment. The ledgers
under ``docs/governance/dispositions/`` hold them as JSON lines. ``apply`` runs in a
fixed order and stops at the first failed check:

1. back up the journal, the register and the search index, and check each copy;
2. re-link the register to the journal when macOS has only renumbered the disk;
3. collect the trackers once with ``steward_persist`` (skip with ``--no-collect``);
4. rehearse the whole ledger on a copy of the register, then record it with the
   installed, hash-pinned recorder and read every verdict back;
5. rebuild and verify the search index, then write a receipt.

``undo`` puts the register back as it was before one run. ``check`` writes nothing.

``--lane restricted`` takes a ledger for the restricted tracker instead. That ledger stays
private: it must be an owner-only file outside every Git folder. ``read-restricted`` brings
that tracker's comments into the register, and step 3 does the same.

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
import re
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # mypy names scripts/ modules by basename (no __init__.py)
    import camp_runtime
    import steward_persist
    import steward_registry
    import steward_restricted
    import steward_semantic_ingest as ingest
    import steward_volume
    from steward_recovery.config import Config
else:
    if not __package__:  # run as a file: make ``scripts`` importable
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts import (
        camp_runtime,
        steward_persist,
        steward_registry,
        steward_restricted,
    )
    from scripts import steward_semantic_ingest as ingest
    from scripts import (
        steward_volume,
    )
    from scripts.steward_recovery.config import Config

JOURNAL = "events.sqlite3"
LOCK = "historical-work.lock"
RECORDER = "camp_history_work.py"
RECEIPT = "receipt.json"
PUBLIC, RESTRICTED = "public", "restricted"
LANES = {
    PUBLIC: steward_registry.PUBLIC_TRACKERS,
    RESTRICTED: steward_registry.PRIVATE_TRACKERS,
}
CURSOR = "semantic_event_cursor_v1"
LOCK_WAIT = 20.0  # seconds; ingest holds the lock for a moment on each cycle
BATCH = 100  # the recorder takes at most this many in one transaction
MIN_REASON, MIN_ACTION = 35, 12  # the recorder's own minimum lengths
OPEN, SUPERSEDED = "REVIEWED_OPEN", "REVIEWED_SUPERSEDED"
STATES = frozenset(
    {
        OPEN,
        SUPERSEDED,
        "REVIEWED_HISTORICAL",
        "REVIEWED_STANDING_DIRECTIVE",
        "REVIEWED_SCOPED_RECEIPT",
    }
)
CONTENT = ("state", "scopes", "reason", "evidence", "next_action")
REFERENCE = frozenset({"tracker", "id", "sha"})
FIELDS = REFERENCE | {*CONTENT, "judged"}
SELECT = (
    "SELECT at,state,scopes,reason,evidence,next_action FROM dispositions "
    "WHERE tracker=? AND id=? AND sha=?"
)


class Stopped(RuntimeError):
    """A check failed; the message says which, and what was left unwritten."""


class Unchanged(Stopped):
    """An undo was refused before it changed the register."""


@dataclass(frozen=True)
class Places:
    """The three live databases, as the STEWARD settings file names them."""

    journal: Path
    history: Path
    registry: Path

    def __post_init__(self) -> None:
        # A backup folder holds each database under its own file name, so equal names would
        # overwrite one backup with another. The Mac's disks ignore case in names.
        names = [path.name for path in self.files()]
        if len({name.casefold() for name in names}) != len(names):
            raise Stopped(
                "the journal, the register and the search index need different file "
                f"names, because one backup folder holds all three: {', '.join(names)}"
            )

    @classmethod
    def load(cls, config: Path) -> Places:
        """Read the same settings as the collector, so both use one search index."""
        settings = Config.load(config)
        semantic = settings.semantic()
        if semantic is None:
            raise Stopped(
                "the settings name no semantic_history and semantic_registry, so the "
                "register and its search index are unknown"
            )
        return cls(settings.journal_dir / JOURNAL, *semantic)

    @property
    def recorder(self) -> Path:
        return self.history.parent / RECORDER

    def files(self) -> tuple[Path, Path, Path]:
        return self.journal, self.history, self.registry


FAULTS = (
    Stopped,
    ValueError,
    KeyError,
    TypeError,
    OSError,
    sqlite3.Error,
)


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def key(item: dict[str, Any]) -> tuple[str, str, str]:
    return item["tracker"], item["id"], item["sha"]


def moment(text: Any) -> dt.datetime:
    """An ISO 8601 time that names its UTC offset."""
    when = dt.datetime.fromisoformat(text)
    if when.tzinfo is None:
        raise ValueError("the time names no UTC offset")
    return when


def is_reference(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == REFERENCE
        and all(isinstance(part, str) for part in value.values())
        and re.fullmatch(r"[0-9]+", value["id"]) is not None
        and re.fullmatch(r"[0-9a-f]{64}", value["sha"]) is not None
    )


def fault(item: Any, lane: str = PUBLIC) -> str | None:
    """What is wrong with one record, as far as the record alone can show.

    A record cites evidence from its own lane only. The recorder has the same rule.
    """
    if not isinstance(item, dict) or set(item) != FIELDS:
        return "must have exactly the ledger fields"
    own = {name: item[name] for name in REFERENCE}
    if not is_reference(own):
        return "needs a tracker, a comment number and a SHA-256, all as text"
    if own["tracker"] not in LANES[lane]:
        return f"is not on a {lane} tracker"
    if item["state"] not in STATES:
        return "has an unknown verdict"
    for name, least in (("reason", MIN_REASON), ("next_action", MIN_ACTION)):
        if not isinstance(item[name], str) or len(item[name].strip()) < least:
            return f"needs a {name} of at least {least} characters"
    scopes, evidence = item["scopes"], item["evidence"]
    if (
        not isinstance(scopes, list)
        or not scopes
        or not all(isinstance(scope, str) and scope for scope in scopes)
    ):
        return "needs a list of scopes"
    if (
        not isinstance(evidence, list)
        or not evidence
        or not all(is_reference(ref) for ref in evidence)
    ):
        return "needs evidence, each with only a tracker, a number and a SHA-256"
    if any(ref["tracker"] not in LANES[lane] for ref in evidence):
        return f"cites evidence that is not on a {lane} tracker"
    if item["state"] == SUPERSEDED and all(ref == own for ref in evidence):
        return "is superseded but cites no other record"
    try:
        judged = moment(item["judged"])
    except (TypeError, ValueError):
        return "needs the time it was judged, with its UTC offset"
    if judged > dt.datetime.now(dt.UTC):
        return "was judged in the future, so it would outrank every newer verdict"
    return None


def require_private(path: Path) -> None:
    """Refuse a restricted ledger that others could read or that Git could publish."""
    real = path.resolve(strict=True)
    if any((folder / ".git").exists() for folder in real.parents):
        raise Stopped(f"{path.name} is inside a Git folder; a restricted ledger is not")
    info = real.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Stopped(f"{path.name} must be readable by its owner only (chmod 600)")


def load_ledger(paths: Sequence[Path], lane: str = PUBLIC) -> list[dict[str, Any]]:
    """Read JSON-lines ledgers; refuse malformed, repeated or wrong-lane records."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for path in paths:
        if lane == RESTRICTED:
            require_private(path)
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            where = f"{path.name}:{number}"
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise Stopped(f"{where} is not JSON") from exc
            if problem := fault(item, lane):
                raise Stopped(f"{where} {problem}")
            if key(item) in seen:
                raise Stopped(f"{where} repeats an earlier record")
            seen.add(key(item))
            items.append(item)
    if not items:
        raise Stopped("the ledger is empty")
    return items


def readonly(path: Path) -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10))


def utc_stamp() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S.%fZ")


def copy_database(source: Path, target: Path) -> None:
    """Copy with SQLite's own backup, so a write-ahead log is included."""
    with readonly(source) as old, closing(sqlite3.connect(target, timeout=10)) as new:
        old.backup(new)


def back_up(files: Sequence[Path], root: Path, name: str, stamp: str) -> Path:
    """Copy each database and check every copy."""
    folder = root / f"{name}-{stamp}"
    folder.mkdir(mode=0o700)
    manifest: dict[str, Any] = {"created_utc": stamp, "files": {}}
    for path in files:
        copy = folder / path.name
        copy_database(path, copy)
        with closing(sqlite3.connect(copy)) as target:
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
    """Hold the register's lock, waiting a short while for another program's turn."""
    give_up = time.monotonic() + LOCK_WAIT
    with open(directory / LOCK, "a", encoding="utf-8") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= give_up:
                    raise Stopped(
                        f"another program kept the register for {LOCK_WAIT:g} seconds"
                    ) from exc
                time.sleep(0.1)  # arch01: seconds between tries, not a model value
        yield


def relink(journal: Path, history: Path, backup: Path) -> str:
    """Accept a renumbered disk; refuse a different journal file or history.

    The register names its journal by device and inode. macOS may give a disk a new
    device number at restart. The inode and the digest of the last ingested event must
    both still match, otherwise the journal is not the one the register was reading. Once
    ingest has recorded the disk's permanent ID, that must match as well.
    """
    with closing(sqlite3.connect(history, timeout=10)) as db, readonly(journal) as j:
        row = db.execute("SELECT value FROM meta WHERE key=?", (CURSOR,)).fetchone()
        if row is None:
            raise Stopped("the register has no ingest position")
        cursor = json.loads(row[0])
        before, now = cursor["identity"], ingest.identity(journal)
        known = db.execute(
            "SELECT value FROM meta WHERE key=?", (ingest.VOLUME,)
        ).fetchone()
        disk = steward_volume.volume_uuid(journal)
        if known is not None and disk is not None and known[0] != disk:
            raise Stopped("the journal is on a different disk, not a renumbered one")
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


def read_restricted(history: Path, api: Any) -> dict[str, dict[str, int]]:
    """Bring every restricted tracker's comments into the register."""
    done = {}
    for tracker in LANES[RESTRICTED]:
        try:
            rows = steward_restricted.read(api.request, tracker)
        except (steward_persist.PollError, steward_restricted.ReadError) as exc:
            raise Stopped(
                f"the restricted tracker was not read: {exc}. Nothing was stored"
            ) from exc
        with history_lock(history.parent):
            done[tracker] = steward_restricted.store(history, tracker, rows)
    return done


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


def stored(
    db: sqlite3.Connection, item: dict[str, Any]
) -> tuple[str, tuple[Any, ...]] | None:
    """When the register's verdict was recorded, and what it says."""
    row = db.execute(SELECT, key(item)).fetchone()
    if row is None:
        return None
    return row[0], (row[1], json.loads(row[2]), row[3], json.loads(row[4]), row[5])


def wanted(item: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(item[name] for name in CONTENT)


def protected(item: dict[str, Any], at: str, state: str) -> bool:
    """A closed verdict, or an open one recorded after the ledger's judgement."""
    if state != OPEN:
        return True
    try:
        return moment(at) > moment(item["judged"])
    except (TypeError, ValueError):
        return True  # an unreadable time cannot show that the verdict is older


def to_write(
    db: sqlite3.Connection, items: list[dict[str, Any]], replace: Collection[str]
) -> list[dict[str, Any]]:
    """The records that differ from the register, once each may be written."""
    names = {f"{item['tracker']}/{item['id']}" for item in items}
    if unknown := sorted(set(replace) - names):
        raise Stopped(f"--replace names records not in the ledger: {unknown}")
    changed, conflicts = [], []
    for item in items:
        name = f"{item['tracker']}/{item['id']}"
        if not db.execute(
            "SELECT 1 FROM sources WHERE tracker=? AND id=? AND sha=?", key(item)
        ).fetchone():
            raise Stopped(f"{name} is not in the register with that text")
        old = stored(db, item)
        if old is not None and old[1] == wanted(item):
            continue
        changed.append(item)
        if old and name not in replace and protected(item, old[0], old[1][0]):
            conflicts.append(name)
    if conflicts:
        raise Stopped(
            f"{len(conflicts)} verdicts in the register are closed, or newer than the "
            "ledger, and differ from it. Read each one, then name those to overwrite "
            f"with --replace: {' '.join(conflicts)}"
        )
    return changed


def write(
    recorder: Any, history: Path, items: list[dict[str, Any]], replace: Collection[str]
) -> dict[str, int]:
    """Write the verdicts that differ from the register and read every one back."""
    db = recorder.connect(history)
    try:
        changed = to_write(db, items, replace)
        for start in range(0, len(changed), BATCH):
            recorder.record(db, changed[start : start + BATCH])
        for item in items:
            now = stored(db, item)
            if now is None or now[1] != wanted(item):
                raise Stopped(f"{item['tracker']}/{item['id']} did not read back")
        if (
            db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone() is not None
        ):
            raise Stopped("the register failed its checks")
        return {"written": len(changed), "already recorded": len(items) - len(changed)}
    finally:
        db.close()


def rehearse(
    recorder: Any,
    history: Path,
    items: list[dict[str, Any]],
    replace: Collection[str],
    scratch: Path | None = None,
) -> dict[str, int]:
    """Record the whole ledger on a throwaway copy, under the recorder's own rules.

    The recorder commits each batch by itself, so a fault in a later batch would leave
    the earlier ones written. Here that happens to the copy, never to the register.
    """
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        copy = Path(folder) / history.name
        copy_database(history, copy)
        try:
            return write(recorder, copy, items, replace)
        except FAULTS as exc:
            raise Stopped(
                f"{describe(exc)}{culprit(recorder, copy, items)}. "
                "No verdict was written"
            ) from exc


def describe(exc: Exception) -> str:
    return str(exc) if isinstance(exc, Stopped) else f"{type(exc).__name__}: {exc}"


def culprit(recorder: Any, copy: Path, items: list[dict[str, Any]]) -> str:
    """Name the first record that the recorder refuses, if it is one record's fault."""
    db = recorder.connect(copy)
    try:
        for item in items:
            try:
                recorder.record(db, [item])
            except FAULTS:
                return f" (at {item['tracker']}/{item['id']})"
        return ""
    finally:
        db.close()


def verdicts_sha(history: Path) -> str:
    """One digest over every verdict, to notice any later change."""
    with readonly(history) as db:
        rows = db.execute("SELECT * FROM dispositions ORDER BY tracker,id,sha")
        return hashlib.sha256(json.dumps(rows.fetchall()).encode()).hexdigest()


def counts(history: Path) -> dict[str, int]:
    with readonly(history) as db:
        return dict(
            db.execute(
                "SELECT coalesce(d.state,'UNDECIDED'),count(*) FROM sources s "
                "LEFT JOIN dispositions d USING(tracker,id,sha) GROUP BY 1"
            ).fetchall()
        )


def undecided(history: Path, lane: str = PUBLIC) -> list[str]:
    """Current comments on one lane's trackers that still have no verdict."""
    marks = ",".join("?" * len(LANES[lane]))
    with readonly(history) as db:
        rows = db.execute(
            "SELECT s.tracker,s.id FROM sources s LEFT JOIN dispositions d "
            "USING(tracker,id,sha) WHERE d.id IS NULL AND s.current_version=1 "
            f"AND s.tracker IN ({marks}) ORDER BY 1,2",
            LANES[lane],
        ).fetchall()
    return [f"{tracker}/{ident}" for tracker, ident in rows]


def apply(
    ledger: Sequence[Path],
    places: Places,
    backup_root: Path,
    *,
    api: Any = None,
    replace: Collection[str] = (),
    pin: str | None = None,
    lane: str = PUBLIC,
    say: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Run every step. ``api=None`` skips collection."""
    items = load_ledger(ledger, lane)
    journal, history, registry = places.files()
    journal_dir, history_dir = journal.parent, history.parent
    for path in (*places.files(), places.recorder):
        if not path.is_file():
            raise Stopped(f"missing {path.name}")
    recorder = load_recorder(places.recorder, pin or camp_runtime.PREDECESSOR[RECORDER])
    stamp = utc_stamp()
    with steward_persist.singleton(journal_dir):
        backup = back_up(places.files(), backup_root, "before-dispositions", stamp)
        say(f"1/5 backup checked: {backup}")
        before = counts(history)
        with history_lock(history_dir):
            say(f"2/5 journal link: {relink(journal, history, backup)}")
        if api is None:
            say("3/5 collection skipped")
        elif lane == RESTRICTED:
            say(f"3/5 restricted tracker read: {read_restricted(history, api)}")
        else:
            collect(journal_dir, history, registry, api)
            say("3/5 trackers collected")
        receipt = {
            "at": stamp,
            "backup": str(backup),
            "ledger": {path.name: file_sha(path) for path in ledger},
            "before": before,
        }
        try:
            with history_lock(history_dir):
                rehearse(recorder, history, items, replace, backup)
                receipt["result"] = "interrupted"
                receipt["result"] = write(recorder, history, items, replace)
            say(f"4/5 verdicts written and read back: {receipt['result']}")
            steward_registry.build(history, registry, "general")
            with closing(steward_registry.ro(registry)) as db:
                steward_registry.verify(db, "general")
            say("5/5 search index rebuilt and checked")
        except FAULTS as exc:
            if "result" not in receipt:
                raise  # the rehearsal refused the ledger; nothing was written
            raise Stopped(
                f"{describe(exc)}. Verdicts may already be in the register, and the "
                f"search index may not show them. To go back, run undo on {backup}"
            ) from exc
        finally:
            if "result" in receipt:
                receipt["after"] = counts(history)
                receipt["verdicts_sha256"] = verdicts_sha(history)
                receipt[f"undecided_{lane}"] = undecided(history, lane)
                (backup / RECEIPT).write_text(json.dumps(receipt, indent=1), "utf-8")
    return receipt


def bring_in_restricted(
    places: Places,
    backup_root: Path,
    api: Any,
    say: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Read the restricted tracker before it is judged. Records no verdict.

    The collector may keep running: the register's lock gives each program its turn.
    """
    history = places.history
    if not history.is_file():
        raise Stopped(f"missing {history.name}")
    backup = back_up(places.files(), backup_root, "before-restricted-read", utc_stamp())
    say(f"1/2 backup checked: {backup}")
    receipt: dict[str, Any] = {"backup": str(backup)}
    receipt["result"] = read_restricted(history, api)
    say("2/2 restricted tracker read")
    receipt["verdicts_sha256"] = verdicts_sha(history)
    receipt[f"undecided_{RESTRICTED}"] = undecided(history, RESTRICTED)
    (backup / RECEIPT).write_text(json.dumps(receipt, indent=1), "utf-8")
    return receipt


def undo(
    backup: Path,
    places: Places,
    backup_root: Path,
    *,
    discard_later: bool = False,
    say: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Put the register back as one run found it. Records no verdict.

    The register is backed up again first. It is then linked to the journal's present
    disk number, and the collector's own ingest replays every later tracker event.
    """
    journal, history, registry = places.files()
    journal_dir, history_dir = journal.parent, history.parent
    copy = backup / history.name
    for path in (*places.files(), copy, backup / "manifest.json"):
        if not path.is_file():
            raise Stopped(f"missing {path}")
    manifest = json.loads((backup / "manifest.json").read_text("utf-8"))
    if manifest["files"][history.name]["sha256"] != file_sha(copy):
        raise Stopped("the backup does not match its manifest; nothing was changed")
    receipt = backup / RECEIPT
    left = json.loads(receipt.read_text("utf-8")) if receipt.is_file() else {}
    with steward_persist.singleton(journal_dir):
        safety = back_up(places.files(), backup_root, "before-undo", utc_stamp())
        say(f"1/3 present state backed up: {safety}")
        before = counts(history)
        try:
            with history_lock(history_dir):
                if not discard_later and left.get("verdicts_sha256") != verdicts_sha(
                    history
                ):
                    raise Unchanged(
                        "verdicts changed after that run, or it left no receipt. Undo "
                        "the newer run first, or give --discard-later to lose them. "
                        "Nothing was changed"
                    )
                restore(copy, history)
                say(f"2/3 restored; journal link: {relink(journal, history, safety)}")
            steward_persist.semantic_projection(journal_dir, history, registry)()
        except Unchanged:
            raise
        except FAULTS as exc:
            raise Stopped(
                f"{describe(exc)}. The undo did not finish; the state before it is in "
                f"{safety}"
            ) from exc
        say("3/3 later tracker events replayed and search index rebuilt")
    return {
        "restored": str(backup),
        "backup": str(safety),
        "before": before,
        "after": counts(history),
    }


def restore(copy: Path, history: Path) -> None:
    """Overwrite the register in place, keeping its journal mode."""
    with closing(sqlite3.connect(history, timeout=10)) as db:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
    copy_database(copy, history)
    with closing(sqlite3.connect(history, timeout=10)) as db:
        db.execute(f"PRAGMA journal_mode={mode}")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise Stopped("the restored register failed its integrity check")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="validate ledger files; writes nothing")
    run = sub.add_parser("apply", help="back up, ingest and record a ledger")
    back = sub.add_parser("undo", help="put the register back as one run found it")
    bring = sub.add_parser(
        "read-restricted",
        help="bring the restricted tracker's comments into the register",
    )
    for command in (check, run):
        command.add_argument("ledger", type=Path, nargs="+")
        command.add_argument(
            "--replace",
            action="append",
            default=[],
            metavar="TRACKER/COMMENT",
            help="overwrite this closed or newer verdict; repeat for each one",
        )
        command.add_argument(
            "--lane",
            choices=tuple(LANES),
            default=PUBLIC,
            help="restricted: a private ledger for the restricted tracker",
        )
    check.add_argument(
        "--config", type=Path, help="also rehearse on a copy of this setup's register"
    )
    back.add_argument("backup", type=Path, help="the run's before-dispositions folder")
    back.add_argument("--discard-later", action="store_true")
    for command in (run, back, bring):
        command.add_argument(
            "--config", type=Path, required=True, help="the STEWARD settings file"
        )
        command.add_argument("--backup-root", type=Path, required=True)
    for command in (run, bring):
        command.add_argument(
            "--gh", default="gh", help="GitHub CLI used for collection"
        )
    run.add_argument("--no-collect", action="store_true")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == "check":
            items = load_ledger(args.ledger, args.lane)
            print(f"{len(items)} verdicts, all well formed")
            if args.config:
                places = Places.load(args.config)
                pin = camp_runtime.PREDECESSOR[RECORDER]
                recorder = load_recorder(places.recorder, pin)
                done = rehearse(recorder, places.history, items, args.replace)
                print(f"rehearsed: {done}")
            return 0
        places = Places.load(args.config)
        if args.command == "undo":
            receipt = undo(
                args.backup, places, args.backup_root, discard_later=args.discard_later
            )
        elif args.command == "read-restricted":
            api = steward_persist.GitHub(args.gh)
            receipt = bring_in_restricted(places, args.backup_root, api)
        else:
            collect_api = None if args.no_collect else steward_persist.GitHub(args.gh)
            receipt = apply(
                args.ledger,
                places,
                args.backup_root,
                api=collect_api,
                replace=args.replace,
                lane=args.lane,
            )
    except FAULTS as exc:
        print(f"STOPPED: {describe(exc)}", file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=1))
    print("DONE")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
