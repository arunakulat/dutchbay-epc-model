"""Read-only reboot continuity evidence, never an identity rebind or authorization."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import sqlite3
import stat
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

Json = dict[str, Any]
SCHEMA = "steward.reboot.continuity.v1"
FILES = {
    "events.sqlite3",
    "historical-work.sqlite3",
    "dispatch.sqlite3",
    "general-inbox.sqlite3",
    "restricted-inbox.sqlite3",
    "epoch-bridge.json",
    "steward-delta.json",
    "ledger.json",
    "acceptance.json",
    "matrix.json",
}
EVENTS = "select seq,kind,issue,observed,payload from events"
ACKS = "select consumer,seq,acknowledged from acknowledgements order by consumer,seq"
MAX_BYTES = 128 * 1024 * 1024


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


def canonical(path: Path) -> Path:
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("canonical absolute path required")
    return path


def identity(path: Path) -> list[int]:
    st = canonical(path).stat()
    return [st.st_dev, st.st_ino]


def unique(pairs: list[tuple[str, Any]]) -> Json:
    result: Json = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON field")
        result[k] = v
    return result


def obj(raw: bytes) -> Json:
    value = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("JSON object required")
    return value


def read(path: Path, pin: str | None = None) -> bytes:
    canonical(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    a = os.fstat(fd)
    if not stat.S_ISREG(a.st_mode) or a.st_size > MAX_BYTES:
        os.close(fd)
        raise ValueError("bounded regular file required")
    with os.fdopen(fd, "rb") as f:
        raw = f.read(MAX_BYTES + 1)
        b = os.fstat(f.fileno())
    if len(raw) != a.st_size or (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) != (
        b.st_dev,
        b.st_ino,
        b.st_size,
        b.st_mtime_ns,
    ):
        raise ValueError("input changed during read")
    if pin is not None and (
        not re.fullmatch(r"[0-9a-f]{64}", pin) or digest(raw) != pin
    ):
        raise ValueError("input pin mismatch")
    return raw


def private_dir(path: Path) -> None:
    s = canonical(path).lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("owner-private directory required")


def volume(mount: Path, path: Path) -> str:
    canonical(mount)
    if identity(path)[0] != identity(mount)[0]:
        raise ValueError("file not on declared volume")
    raw = subprocess.check_output(
        ["/usr/sbin/diskutil", "info", "-plist", str(mount)], timeout=12
    )
    info = plistlib.loads(raw)
    uuid = info.get("VolumeUUID")
    if (
        info.get("MountPoint") != str(mount)
        or not isinstance(uuid, str)
        or not re.fullmatch(
            r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}", uuid
        )
    ):
        raise ValueError("stable mounted volume identity unavailable")
    return uuid.upper()


def boot_token() -> int:
    raw = subprocess.check_output(
        ["/usr/sbin/sysctl", "-n", "kern.boottime"], timeout=5
    ).decode()
    match = re.search(r"sec = (\d+),", raw)
    if match is None or int(match.group(1)) <= 0:
        raise ValueError("boot identity unavailable")
    return int(match.group(1))


def connect(path: Path, *, detached: bool = False) -> sqlite3.Connection:
    canonical(path)
    if not path.is_file():
        raise ValueError("missing database")
    if detached and any(
        path.with_name(path.name + suffix).exists()
        for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError("detached database has sidecars")
    db = sqlite3.connect(
        path.as_uri() + "?mode=ro" + ("&immutable=1" if detached else ""),
        uri=True,
        timeout=5,
    )
    try:
        db.execute("pragma query_only=on")
        db.execute("begin")
        if (
            db.execute("pragma integrity_check").fetchall() != [("ok",)]
            or db.execute("pragma foreign_key_check").fetchall()
            or db.execute("pragma user_version").fetchone() != (1,)
        ):
            raise ValueError("SQLite integrity/schema failure")
    except BaseException:
        db.close()
        raise
    return db


def anchor(row: Any) -> str:
    if row is None:
        raise ValueError("missing journal anchor")
    return digest(
        json.dumps(list(row), ensure_ascii=False, separators=(",", ":")).encode()
    )


def prefix(db: sqlite3.Connection, through: int) -> tuple[int, str]:
    h = hashlib.sha256()
    count = 0
    for row in db.execute(EVENTS + " where seq<=? order by seq", (through,)):
        h.update(encode(list(row)))
        count += 1
    return count, h.hexdigest()


def verify_snapshot(local: Path, external: Path, pin: str) -> Json:
    canonical(local)
    canonical(external)
    if local.name != external.name or identity(local)[0] == identity(external)[0]:
        raise ValueError("distinct backup volumes required")
    a = read(local / "manifest.json", pin)
    b = read(external / "manifest.json", pin)
    m = obj(a)
    if (
        a != b
        or m.get("schema") != "dutchbay.steward.backup.v1"
        or m.get("name") != local.name
        or set(m["files"]) != FILES
    ):
        raise ValueError("backup manifest/census mismatch")
    for root in (local, external):
        if {p.name for p in root.iterdir()} != FILES | {"manifest.json"}:
            raise ValueError("unexpected backup payload")
        for name, item in m["files"].items():
            raw = read(root / name, item["sha256"])
            if len(raw) != item["bytes"]:
                raise ValueError("payload size mismatch")
            if name.endswith(".sqlite3"):
                with closing(connect(root / name, detached=True)):
                    pass
    return m


def check_checkpoint(
    db: sqlite3.Connection, cp: Json, bridge: Json
) -> set[tuple[Any, ...]]:
    if cp["identity"] != bridge["identity"] or cp.get("schema") != 1:
        raise ValueError("checkpoint identity mismatch")
    for record in (cp, bridge):
        tip = record["through"] if record is cp else record["tip"]
        if (
            anchor(db.execute(EVENTS + " where seq=?", (tip,)).fetchone())
            != record["anchor_hash"]
        ):
            raise ValueError("checkpoint/epoch anchor mismatch")
    acks = set(db.execute(ACKS))
    if not set(map(tuple, cp["acks"])) <= acks:
        raise ValueError("checkpoint ACK prefix changed")
    for v in cp["versions"]:
        row = db.execute(
            "select kind,issue,payload from events where seq=?", (v["seq"],)
        ).fetchone()
        if row is None:
            raise ValueError("checkpoint version missing")
        p = obj(row[2].encode())
        if (row[0], row[1], p["id"], p["updated"], digest(p["body"].encode())) != (
            v["kind"],
            v["issue"],
            v["comment_id"],
            v["updated"],
            v["body_sha256"],
        ):
            raise ValueError("checkpoint source version changed")
    return acks


def verify(cfg: Json, baseline: Json | None = None) -> Json:
    j, bp, dp = (Path(cfg[k]) for k in ("journal", "bridge", "checkpoint"))
    local, external = (Path(cfg[k]) for k in ("local", "external"))
    before = identity(j)
    boot = boot_token()
    uuid = volume(Path(cfg["mount"]), j)
    external_uuid = volume(Path(cfg["external_mount"]), external)
    if (
        uuid != cfg["volume_uuid"].upper()
        or external_uuid != cfg["external_uuid"].upper()
        or uuid == external_uuid
    ):
        raise ValueError("mounted volume pin mismatch")
    braw, draw = read(bp, cfg["bridge_sha256"]), read(dp, cfg["checkpoint_sha256"])
    bridge, cp = obj(braw), obj(draw)
    old = bridge["identity"]
    if baseline is None:
        if old != before:
            raise ValueError("baseline requires current identity parity")
    elif (
        baseline.get("schema") != SCHEMA
        or baseline.get("status") != "PRE_REBOOT_BASELINE"
        or baseline["boot_token"] >= boot
        or baseline["journal_path"] != str(j)
        or baseline["volume_uuid"] != uuid
        or baseline["identity"] != old
        or old[1] != before[1]
        or old[0] == before[0]
        or baseline["bridge_sha256"] != cfg["bridge_sha256"]
        or baseline["checkpoint_sha256"] != cfg["checkpoint_sha256"]
        or baseline["manifest_sha256"] != cfg["manifest_sha256"]
        or baseline["external_uuid"] != external_uuid
    ):
        raise ValueError("pre-reboot pin or device-only transition mismatch")
    if identity(local)[0] != before[0]:
        raise ValueError("local backup volume mismatch")
    m = verify_snapshot(local, external, cfg["manifest_sha256"])
    if (
        m["journal_identity"] != old
        or m["epoch"] != bridge["epoch"]
        or read(local / "epoch-bridge.json") != braw
    ):
        raise ValueError("backup epoch/identity mismatch")
    with (
        closing(connect(j)) as db,
        closing(connect(local / "events.sqlite3", detached=True)) as snap,
    ):
        acks = check_checkpoint(db, cp, bridge)
        tip = db.execute("select max(seq) from events").fetchone()[0]
        bt = snap.execute("select max(seq) from events").fetchone()[0]
        if bt != m["files"]["events.sqlite3"]["verified"]["tip"] or prefix(
            db, bt
        ) != prefix(snap, bt):
            raise ValueError("backup journal prefix changed")
        if not set(snap.execute(ACKS)) <= acks:
            raise ValueError("backup ACK prefix changed")
        if (
            tip
            != db.execute(
                "select seq from sqlite_sequence where name='events'"
            ).fetchone()[0]
            or tip < cp["through"]
        ):
            raise ValueError("journal allocator/checkpoint mismatch")
        reserved = cfg["reserved_intervals"]
        if not isinstance(reserved, list) or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(v) is not int for v in pair)
            for pair in reserved
        ):
            raise ValueError("invalid reserved intervals")
        for lo, hi in reserved:
            if not (0 < lo <= hi <= tip) or db.execute(
                "select count(*) from events where seq between ? and ?", (lo, hi)
            ).fetchone() != (0,):
                raise ValueError("reserved interval changed")
        rows, ph = prefix(db, tip)
        if baseline is not None:
            if (
                reserved != baseline["reserved_intervals"]
                or tip < baseline["tip"]
                or prefix(db, baseline["tip"])
                != (baseline["rows"], baseline["prefix_sha256"])
                or not set(map(tuple, baseline["acks"])) <= acks
            ):
                raise ValueError("pre-reboot journal/ACK prefix changed")
    if (
        identity(j) != before
        or boot_token() != boot
        or read(bp) != braw
        or read(dp) != draw
        or volume(Path(cfg["mount"]), j) != uuid
        or volume(Path(cfg["external_mount"]), external) != external_uuid
    ):
        raise ValueError("source or mount changed during verification")
    # Repeat detached census and exact hashes to detect a concurrent replacement.
    if verify_snapshot(local, external, cfg["manifest_sha256"]) != m:
        raise ValueError("backup changed during verification")
    return {
        "schema": SCHEMA,
        "status": (
            "PRE_REBOOT_BASELINE"
            if baseline is None
            else "DEVICE_RENUMBER_EVIDENCE_ONLY"
        ),
        "identity": before,
        "boot_token": boot,
        "observed_utc": dt.datetime.now(dt.UTC).isoformat(),
        "journal_path": str(j),
        "previous_identity": old,
        "volume_uuid": uuid,
        "external_uuid": external_uuid,
        "bridge_sha256": cfg["bridge_sha256"],
        "checkpoint_sha256": cfg["checkpoint_sha256"],
        "manifest_sha256": cfg["manifest_sha256"],
        "tip": tip,
        "rows": rows,
        "prefix_sha256": ph,
        "acks": sorted(map(list, acks)),
        "checkpoint_through": cp["through"],
        "checkpoint_versions": len(cp["versions"]),
        "backup_tip": bt,
        "reserved_intervals": reserved,
        "activation_authorized": False,
        "identity_rebind_authorized": False,
        "journal_mutated": False,
    }


def main() -> None:
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("baseline", "prove"))
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--config-sha256", required=True)
    args = p.parse_args()
    private_dir(args.config.parent)
    cfg = obj(read(args.config, args.config_sha256))
    baseline = (
        None
        if args.command == "baseline"
        else obj(read(Path(cfg["baseline"]), cfg["baseline_sha256"]))
    )
    result = verify(cfg, baseline)
    dest = canonical(Path(cfg["destination"]))
    private_dir(dest.parent)
    source_dirs = [Path(cfg[key]).parent for key in ("journal", "bridge", "checkpoint")]
    source_dirs += [Path(cfg[key]) for key in ("local", "external")]
    if any(dest == root or root in dest.parents for root in source_dirs):
        raise ValueError("output overlaps live or backup state")
    if any(
        (x / ".git").exists() or (x / "camp-ops-active-release.json").exists()
        for x in (dest, *dest.parents)
    ):
        raise ValueError("output outside Git and adopted state required")
    with os.fdopen(
        os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as f:
        f.write(encode(result))
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print(
        encode({k: result[k] for k in ("status", "tip", "rows", "backup_tip")})
        .decode()
        .strip()
    )


if __name__ == "__main__":
    main()
