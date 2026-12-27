"""Parameterized online backup recovered from the adopted predecessor."""

import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import plistlib
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from contextlib import closing
from typing import TYPE_CHECKING, Any

from .config import Config, private_dir

if TYPE_CHECKING:  # mypy names scripts/ modules by basename
    import steward_volume as volume
else:
    from .. import steward_volume as volume

P = pathlib.Path
SCHEMA = "dutchbay.steward.backup.v1"
NAME = re.compile(r"^snapshot-\d{8}T\d{6}Z-[0-9a-f]{8}$")
KEEP_RECENT = 24  # arch01: operational backup retention count (recent snapshots)
KEEP_DAILY = 7  # arch01: operational backup retention count (daily snapshots)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def digest(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def syncdir(p: pathlib.Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(p: pathlib.Path, v: Any) -> None:
    fd, n = tempfile.mkstemp(dir=p.parent, prefix=".state-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(v, f, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(n, p)
        syncdir(p.parent)
    finally:
        if os.path.exists(n):
            os.unlink(n)


def ro(p: pathlib.Path) -> sqlite3.Connection:
    if not p.is_file() or p.is_symlink():
        raise ValueError("missing or symlink database")
    c = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5)
    c.execute("pragma query_only=on")
    return c


def identity(p: pathlib.Path) -> list[int]:
    st = p.stat()
    return [st.st_dev, st.st_ino]


def same_journal(cfg: Config, recorded: list[int]) -> bool:
    """Is the live journal the recorded file, allowing a proven disk renumbering?"""
    journal = cfg.journal_dir / "events.sqlite3"
    configured = cfg.journal_volume_uuid
    found = volume.volume_uuid(journal) if configured else None
    if configured and found is None:
        raise ValueError("journal volume identity unavailable")
    return volume.same_file(recorded, identity(journal), configured, found)


def inspect(p: pathlib.Path, kind: str, tracker_ids: tuple[int, ...]) -> dict[str, Any]:
    with closing(ro(p)) as c:
        if c.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise ValueError("integrity check failed")
        if c.execute("pragma user_version").fetchone()[0] != 1:
            raise ValueError("schema mismatch")
        if c.execute("pragma foreign_key_check").fetchone() is not None:
            raise ValueError("foreign key failure")
        if kind == "journal":
            r = c.execute(
                "select seq,kind,issue,observed,payload from events order by seq desc limit 1"
            ).fetchone()
            if not r:
                raise ValueError("journal empty")
            fp = hashlib.sha256(
                json.dumps(list(r), ensure_ascii=False, separators=(",", ":")).encode()
            ).hexdigest()
            anchors = [
                list(a)
                for a in c.execute(
                    "select issue,count,id,updated from anchors order by issue"
                )
            ]
            if {a[0] for a in anchors} != set(tracker_ids):
                raise ValueError("tracker scope mismatch")
            if any(
                c.execute(
                    "select count(*) from comments where issue=?", (a[0],)
                ).fetchone()[0]
                != a[1]
                for a in anchors
            ):
                raise ValueError("tracker counts mismatch")
            return {
                "first_seq": c.execute("select min(seq) from events").fetchone()[0],
                "tip": r[0],
                "anchor_hash": fp,
                "anchors": anchors,
                "acks": c.execute("select count(*) from acknowledgements").fetchone()[
                    0
                ],
            }
        if kind == "history":
            return {
                "source_versions": c.execute("select count(*) from sources").fetchone()[
                    0
                ],
                "dispositions": c.execute(
                    "select count(*) from dispositions"
                ).fetchone()[0],
            }
        if kind == "dispatch":
            return {
                "routes": c.execute("select count(*) from routes").fetchone()[0],
                "attempts": c.execute("select count(*) from attempts").fetchone()[0],
            }
        if kind in ("inbox-general", "inbox-restricted"):
            lane = kind.removeprefix("inbox-")
            if c.execute("select lane from inbox_meta").fetchall() != [(lane,)]:
                raise ValueError("inbox lane mismatch")
            if c.execute(
                "select count(*) from receipts r join inbox i on i.id=r.message_id where r.recipient!=i.recipient"
            ).fetchone()[0]:
                raise ValueError("inbox receipt recipient mismatch")
            for ident, recipient, _subject, payload, _created in c.execute(
                "select id,recipient,subject,payload,created from inbox"
            ):
                body = json.loads(payload)
                canonical = json.dumps(
                    body, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                )
                if (
                    body.get("lane") != lane
                    or hashlib.sha256(canonical.encode()).hexdigest() != ident
                    or body.get("package", {}).get("owner") != recipient
                ):
                    raise ValueError("inbox payload identity mismatch")
            return {
                "lane": lane,
                "messages": c.execute("select count(*) from inbox").fetchone()[0],
                "receipts": c.execute("select count(*) from receipts").fetchone()[0],
            }
        raise ValueError("unknown database kind")


def snapshot(
    src: pathlib.Path, dst: pathlib.Path, kind: str, tracker_ids: tuple[int, ...]
) -> dict[str, Any]:
    before = identity(src)
    start = time.monotonic()
    if dst.exists() or dst.is_symlink():
        raise ValueError("backup destination exists")
    a = ro(src)
    b = sqlite3.connect(dst, timeout=5)

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() - start > 60:
            raise TimeoutError("online backup exceeded 60 seconds")

    try:
        a.backup(
            b,
            pages=256,
            progress=progress,
            sleep=0.05,  # arch01: SQLite online backup page sleep interval (seconds)
        )
        b.commit()
        b.execute("pragma journal_mode=DELETE")
    finally:
        b.close()
        a.close()
    if identity(src) != before:
        raise ValueError("source identity changed during backup")
    dst.chmod(0o600)
    with dst.open("rb") as f:
        os.fsync(f.fileno())
    return inspect(dst, kind, tracker_ids)


def verify(folder: pathlib.Path, tracker_ids: tuple[int, ...]) -> dict[str, Any]:
    private_dir(folder)
    if (folder / "manifest.json").is_symlink():
        raise ValueError("manifest symlink")
    m = json.loads((folder / "manifest.json").read_text())
    if m["schema"] != SCHEMA or m["name"] != folder.name:
        raise ValueError("manifest identity mismatch")
    allowed = {
        "events.sqlite3",
        "historical-work.sqlite3",
        "dispatch.sqlite3",
        "epoch-bridge.json",
        "steward-delta.json",
        "ledger.json",
        "acceptance.json",
        "matrix.json",
        "general-inbox.sqlite3",
        "restricted-inbox.sqlite3",
    }
    if (
        not {
            "events.sqlite3",
            "historical-work.sqlite3",
            "dispatch.sqlite3",
            "epoch-bridge.json",
        }
        <= set(m["files"])
        or not set(m["files"]) <= allowed
    ):
        raise ValueError("unexpected backup contents")
    if set(x.name for x in folder.iterdir()) != set(m["files"]) | {"manifest.json"}:
        raise ValueError("backup census mismatch")
    expected = {
        "events.sqlite3": "journal",
        "historical-work.sqlite3": "history",
        "dispatch.sqlite3": "dispatch",
        "general-inbox.sqlite3": "inbox-general",
        "restricted-inbox.sqlite3": "inbox-restricted",
    }
    for n, v in m["files"].items():
        if v.get("kind") != expected.get(n):
            raise ValueError("database kind mismatch")
    inbox_names = {"general-inbox.sqlite3", "restricted-inbox.sqlite3"}
    if set(m["files"]) & inbox_names not in (set(), inbox_names):
        raise ValueError("incomplete inbox pair")
    for n in set(m["files"]) & inbox_names:
        if m["files"][n].get("kind") != "inbox-" + n.split("-")[0]:
            raise ValueError("inbox kind mismatch")
    for name, r in m["files"].items():
        p = folder / name
        if (
            not p.is_file()
            or p.is_symlink()
            or p.stat().st_size != r["bytes"]
            or digest(p) != r["sha256"]
        ):
            raise ValueError("backup hash mismatch")
        if "kind" in r and inspect(p, r["kind"], tracker_ids) != r["verified"]:
            raise ValueError("backup logical mismatch")
        if "kind" not in r:
            json.loads(p.read_bytes())
    bridge = json.loads((folder / "epoch-bridge.json").read_text())
    j = m["files"]["events.sqlite3"]["verified"]
    if (
        bridge["identity"] != m["journal_identity"]
        or bridge["epoch"] != m["epoch"]
        or j["first_seq"] != bridge["first_new_seq"]
        or j["tip"] < bridge["tip"]
    ):
        raise ValueError("epoch boundary mismatch")
    with closing(ro(folder / "events.sqlite3")) as c:
        row = c.execute(
            "select seq,kind,issue,observed,payload from events where seq=?",
            (bridge["tip"],),
        ).fetchone()
        if (
            not row
            or hashlib.sha256(
                json.dumps(
                    list(row), ensure_ascii=False, separators=(",", ":")
                ).encode()
            ).hexdigest()
            != bridge["anchor_hash"]
        ):
            raise ValueError("epoch baseline anchor mismatch")
    if not isinstance(m, dict):
        raise ValueError("manifest must be a JSON object")
    return m


def check_mount(cfg: Config) -> None:
    v = plistlib.loads(
        subprocess.check_output(
            ["/usr/sbin/diskutil", "info", "-plist", str(cfg.external_mount)],
            timeout=12,
        )
    )
    if (
        v.get("VolumeUUID") != cfg.volume_uuid
        or v.get("MountPoint") != str(cfg.external_mount)
        or cfg.external_mount.stat().st_dev == cfg.local_backup.stat().st_dev
    ):
        raise ValueError("expected external volume absent")


def copy_to_external(folder: P, cfg: Config) -> P:
    check_mount(cfg)
    private_dir(cfg.external_backup)
    temp = P(tempfile.mkdtemp(dir=cfg.external_backup, prefix=".incoming-"))
    try:
        target = temp / folder.name
        shutil.copytree(folder, target)
        verify(target, cfg.tracker_ids)
        for p in target.iterdir():
            with p.open("rb") as f:
                os.fsync(f.fileno())
        syncdir(target)
        check_mount(cfg)
        final = cfg.external_backup / folder.name
        if final.exists():
            raise ValueError("backup collision")
        target.rename(final)
        syncdir(cfg.external_backup)
        verify(final, cfg.tracker_ids)
        return final
    finally:
        # Only our private staging directory, never a prior backup.
        shutil.rmtree(temp, ignore_errors=True)


def retention(names: list[str]) -> set[str]:
    names = sorted(names, reverse=True)
    keep = set(names[:KEEP_RECENT])
    days: set[str] = set()
    for name in names:
        day = name[9:17]
        if day not in days and len(days) < KEEP_DAILY:
            days.add(day)
            keep.add(name)
    return set(names) - keep


def recorded_scope(
    folder: pathlib.Path, tracker_ids: tuple[int, ...]
) -> tuple[int, ...]:
    """Tracker scope a retained snapshot was taken with.

    A snapshot from before a tracker was added (#2541 succeeded #1353) recorded
    fewer anchors. It is still verified in full, against the scope it recorded,
    which must be at least three trackers and inside the configured set.
    """
    m = json.loads((folder / "manifest.json").read_text())
    anchors = m["files"]["events.sqlite3"]["verified"]["anchors"]
    scope = tuple(sorted({int(a[0]) for a in anchors}))
    if len(scope) < 3 or not set(scope) <= set(tracker_ids):
        raise ValueError("recorded tracker scope outside configuration")
    return scope


def prune(directory: pathlib.Path, tracker_ids: tuple[int, ...]) -> int:
    names = []
    for p in directory.iterdir():
        if p.is_symlink() or not p.is_dir() or not NAME.fullmatch(p.name):
            continue
        try:
            m = json.loads((p / "manifest.json").read_text())
            if m.get("schema") == SCHEMA and m.get("name") == p.name:
                names.append(p.name)
        except (OSError, ValueError, KeyError):
            continue
    removed = 0
    for name in sorted(retention(names)):
        p = directory / name
        # Refuse deletion of unexpected contents; manual archives are never eligible.
        m = verify(p, recorded_scope(p, tracker_ids))
        if set(x.name for x in p.iterdir()) != set(m["files"]) | {"manifest.json"}:
            continue
        shutil.rmtree(p)
        removed += 1
    syncdir(directory)
    return removed


def make(cfg: Config) -> P:
    private_dir(cfg.local_backup)
    journal = cfg.journal_dir / "events.sqlite3"
    bridge = cfg.journal_dir / "epoch-bridge.json"
    if bridge.is_symlink() or not bridge.is_file():
        raise ValueError("missing or symlink epoch bridge")
    epoch = json.loads(bridge.read_text())
    live = identity(journal)
    if not same_journal(cfg, epoch["identity"]):
        raise ValueError("canonical source identity changed")
    dbs = {
        "events.sqlite3": (journal, "journal"),
        "historical-work.sqlite3": (
            cfg.camp_dir / "historical-work.sqlite3",
            "history",
        ),
        "dispatch.sqlite3": (cfg.dispatch_db, "dispatch"),
    }
    dbs.update(
        {
            "general-inbox.sqlite3": (cfg.general_inbox, "inbox-general"),
            "restricted-inbox.sqlite3": (cfg.restricted_inbox, "inbox-restricted"),
        }
    )
    if shutil.disk_usage(cfg.local_backup).free < max(
        1024**3, 4 * sum(p.stat().st_size for p, k in dbs.values())
    ):
        raise ValueError("insufficient backup space")
    name = "snapshot-" + now().strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    temp = P(tempfile.mkdtemp(dir=cfg.local_backup, prefix=".incoming-"))
    folder = temp / name
    folder.mkdir(mode=0o700)
    private_dir(folder)
    try:
        files = {}
        for n, (src, kind) in dbs.items():
            verified = snapshot(src, folder / n, kind, cfg.tracker_ids)
            files[n] = {
                "kind": kind,
                "verified": verified,
                "sha256": digest(folder / n),
                "bytes": (folder / n).stat().st_size,
            }
        if identity(journal) != live:
            raise ValueError("source replaced")
        state = {
            "epoch-bridge.json": bridge,
            **{
                n: cfg.camp_dir / n
                for n in (
                    "steward-delta.json",
                    "ledger.json",
                    "acceptance.json",
                    "matrix.json",
                )
            },
        }
        for n, src in state.items():
            if not src.is_file():
                continue
            if src.is_symlink():
                raise ValueError("unexpected state symlink")
            raw = src.read_bytes()
            json.loads(raw)
            p = folder / n
            p.write_bytes(raw)
            p.chmod(0o600)
            with p.open("rb") as f:
                os.fsync(f.fileno())
            files[n] = {"sha256": digest(p), "bytes": p.stat().st_size}
        m = {
            "schema": SCHEMA,
            "name": name,
            "created_utc": now().isoformat(),
            "epoch": epoch["epoch"],
            "journal_identity": epoch["identity"],
            "files": files,
            "consistency": "each SQLite database is an independent online-consistent snapshot; JSON copies have separate observation times",
        }
        atomic_json(folder / "manifest.json", m)
        verify(folder, cfg.tracker_ids)
        syncdir(folder)
        final: P = cfg.local_backup / name
        if final.exists() or final.is_symlink():
            raise ValueError("backup collision")
        folder.rename(final)
        syncdir(cfg.local_backup)
        verify(final, cfg.tracker_ids)
        return final
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def restore_test(folder: P, cfg: Config) -> dict[str, Any]:
    m = verify(folder, cfg.tracker_ids)
    with tempfile.TemporaryDirectory(dir=cfg.local_backup, prefix="restore-test-") as d:
        dest = P(d) / folder.name
        shutil.copytree(folder, dest)
        x = verify(dest, cfg.tracker_ids)
        if x != m:
            raise ValueError("restore manifest mismatch")
    return {
        "restored_and_verified": folder.name,
        "epoch": m["epoch"],
        "tip": m["files"]["events.sqlite3"]["verified"]["tip"],
        "database_count": sum("kind" in r for r in m["files"].values()),
        "live_overwrite": False,
    }


def run(cfg: Config) -> int:
    private_dir(cfg.local_backup)
    with os.fdopen(
        os.open(
            cfg.local_backup / "backup.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        ),
        "a",
    ) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        s: dict[str, Any] = {
            "started": now().isoformat(),
            "status": "FAILED",
            "local": None,
            "external": None,
        }
        try:
            p = make(cfg)
            s["local"] = p.name
            # Preserve local even if external absent; no prune until both copies validate.
            q = copy_to_external(p, cfg)
            s["external"] = q.name
            s["journal"] = verify(p, cfg.tracker_ids)["files"]["events.sqlite3"][
                "verified"
            ]
            if verify(p, cfg.tracker_ids) != verify(q, cfg.tracker_ids):
                raise ValueError("backup copy parity mismatch")
            check_mount(cfg)
            s["removed_local"] = prune(cfg.local_backup, cfg.tracker_ids)
            check_mount(cfg)
            s["removed_external"] = prune(cfg.external_backup, cfg.tracker_ids)
            s["status"] = "OK"
        except Exception as e:
            s["status"] = "DEGRADED" if s["local"] else "FAILED"
            s["error"] = type(e).__name__ + ": " + str(e)[:200]
        s["finished"] = now().isoformat()
        atomic_json(cfg.local_backup / "status.json", s)
        print(json.dumps({k: v for k, v in s.items() if k != "journal"}))
        return 0 if s["status"] == "OK" else 1
