"""Verified offline recovery staging. No live replacement, ACK replay or launch."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from . import backup
from .config import Config, fresh_dir, private_dir


def fingerprint(row: tuple[Any, ...]) -> str:
    return hashlib.sha256(
        json.dumps(list(row), ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def anchor(db: sqlite3.Connection, seq: int) -> str:
    row = db.execute(
        "select seq,kind,issue,observed,payload from events where seq=?", (seq,)
    ).fetchone()
    if not row:
        raise ValueError("missing checkpoint anchor")
    return fingerprint(row)


def verify_prefix(
    db: sqlite3.Connection, checkpoint: dict[str, Any], identity: list[int]
) -> None:
    if checkpoint["identity"] != identity:
        raise ValueError("checkpoint source identity mismatch")
    if anchor(db, checkpoint["through"]) != checkpoint["anchor_hash"]:
        raise ValueError("checkpoint anchor mismatch")
    actual = set(db.execute("select consumer,seq,acknowledged from acknowledgements"))
    if not {tuple(x) for x in checkpoint["acks"]} <= actual:
        raise ValueError("prior acknowledgement missing or changed")
    for v in checkpoint["versions"]:
        row = db.execute(
            "select kind,issue,payload from events where seq=?", (v["seq"],)
        ).fetchone()
        if not row:
            raise ValueError("prior version missing")
        body = json.loads(row[2])
        if (
            row[0],
            row[1],
            body["id"],
            body["updated"],
            hashlib.sha256(body["body"].encode()).hexdigest(),
        ) != (v["kind"], v["issue"], v["comment_id"], v["updated"], v["body_sha256"]):
            raise ValueError("prior version mismatch")


def stage(
    cfg: Config,
    name: str,
    expected_manifest: str,
    checkpoint_file: Path,
    expected_checkpoint: str,
    destination: Path,
    reserve_through: int | None = None,
) -> dict[str, Any]:
    """Create a private recovery candidate from a verified dual-copy prefix.

    A reservation is an explicit operator-selected upper bound, not a loss count.
    A checkpoint beyond the backup is refused; its suffix requires separate
    evidence recovery. No automatic replacement of live state is implemented.
    """
    if not backup.NAME.fullmatch(name):
        raise ValueError("invalid snapshot name")
    if destination in (cfg.journal_dir, cfg.camp_dir) or any(
        x in destination.parents
        for x in (
            cfg.journal_dir,
            cfg.camp_dir,
            cfg.local_backup,
            cfg.external_backup,
            cfg.watchdog_dir,
        )
    ):
        raise ValueError("restore destination overlaps operational state")
    backup.check_mount(cfg)
    local = cfg.local_backup / name
    external = cfg.external_backup / name
    for folder in (local, external):
        if backup.digest(folder / "manifest.json") != expected_manifest:
            raise ValueError("manifest pin mismatch")
    m = backup.verify(local, cfg.tracker_ids)
    if m != backup.verify(external, cfg.tracker_ids):
        raise ValueError("dual-copy manifest mismatch")
    private_dir(checkpoint_file.parent)
    if checkpoint_file.is_symlink() or checkpoint_file.stat().st_mode & 0o077:
        raise ValueError("private checkpoint required")
    cp_bytes = checkpoint_file.read_bytes()
    if hashlib.sha256(cp_bytes).hexdigest() != expected_checkpoint:
        raise ValueError("checkpoint pin mismatch")
    cp = json.loads(cp_bytes)
    j = m["files"]["events.sqlite3"]["verified"]
    tip = j["tip"]
    if cp["through"] > tip:
        raise ValueError("checkpoint beyond verified backup; recover suffix separately")
    if reserve_through is not None and (
        type(reserve_through) is not int or not tip <= reserve_through < 2**63 - 1
    ):
        raise ValueError("invalid sequence reservation")
    with closing(backup.ro(local / "events.sqlite3")) as db:
        verify_prefix(db, cp, m["journal_identity"])
        if anchor(db, tip) != j["anchor_hash"]:
            raise ValueError("snapshot tip mismatch")
        acks = set(db.execute("select consumer,seq,acknowledged from acknowledgements"))
        counter = db.execute(
            "select seq from sqlite_sequence where name='events'"
        ).fetchone()[0]
    # A previously reserved high watermark must never be reduced.
    high = max(counter, tip if reserve_through is None else reserve_through)
    backup.check_mount(cfg)
    fresh_dir(destination)
    staged = destination / "journal"
    staged.mkdir(mode=0o700)
    target = staged / "events.sqlite3"
    shutil.copyfile(local / "events.sqlite3", target)
    target.chmod(0o600)
    if backup.digest(target) != m["files"]["events.sqlite3"]["sha256"]:
        raise ValueError("staged copy digest mismatch")
    with closing(sqlite3.connect(target)) as db:
        with db:
            db.execute("update sqlite_sequence set seq=? where name='events'", (high,))
        if db.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise ValueError("staged journal integrity failure")
        if (
            set(db.execute("select consumer,seq,acknowledged from acknowledgements"))
            != acks
            or anchor(db, tip) != j["anchor_hash"]
        ):
            raise ValueError("staged prefix changed")
    new_identity = backup.identity(target)
    record = {
        "status": "STAGED_NOT_ACTIVATED",
        "snapshot": name,
        "snapshot_manifest_sha256": expected_manifest,
        "prior_checkpoint_sha256": hashlib.sha256(cp_bytes).hexdigest(),
        "verified_prefix_tip": tip,
        "verified_prefix_anchor": j["anchor_hash"],
        "prior_consumer_seq": cp["through"],
        "prior_identity": m["journal_identity"],
        "new_identity": new_identity,
        "ack_count": len(acks),
        "ack_replay": False,
        "reserved_interval": [tip + 1, high] if high > tip else None,
        "reservation_is_not_loss_count": True,
        "unknown_intervening_revisions_possible": True,
        "live_overwrite": False,
        "dispatch_enabled": False,
    }
    bridge = json.loads((local / "epoch-bridge.json").read_bytes())
    bridge["identity"] = new_identity
    bridge["staged_recovery"] = record
    # Preserve all old bridge history and old sequence reservations.
    backup.atomic_json(staged / "epoch-bridge.json", bridge)
    backup.atomic_json(
        destination / "steward-delta.json", cp | {"identity": new_identity}
    )
    with (destination / "prior-checkpoint.json").open("xb") as f:
        f.write(cp_bytes)
        f.flush()
        os.fsync(f.fileno())
    (destination / "prior-checkpoint.json").chmod(0o600)
    with target.open("rb") as f:
        os.fsync(f.fileno())
    backup.syncdir(staged)
    record["journal_sha256"] = backup.digest(target)
    record["bridge_sha256"] = backup.digest(staged / "epoch-bridge.json")
    record["checkpoint_sha256"] = backup.digest(destination / "steward-delta.json")
    backup.atomic_json(destination / "recovery-candidate.json", record)
    backup.syncdir(destination.parent)
    return record


def verify_stage(destination: Path) -> dict[str, Any]:
    """Reopen a complete, unchanged recovery candidate without activating it."""
    private_dir(destination)
    journal = destination / "journal"
    private_dir(journal)
    paths = {
        "journal_sha256": journal / "events.sqlite3",
        "bridge_sha256": journal / "epoch-bridge.json",
        "checkpoint_sha256": destination / "steward-delta.json",
        "prior_checkpoint_sha256": destination / "prior-checkpoint.json",
    }
    receipt = destination / "recovery-candidate.json"
    for p in (receipt, *paths.values()):
        if (
            not p.is_file()
            or p.is_symlink()
            or p.stat().st_uid != os.getuid()
            or p.stat().st_mode & 0o077
            or p.stat().st_nlink != 1
        ):
            raise ValueError("candidate file custody mismatch")
    record = json.loads(receipt.read_bytes())
    if record["status"] != "STAGED_NOT_ACTIVATED":
        raise ValueError("candidate not staged")
    if any(backup.digest(p) != record[k] for k, p in paths.items()):
        raise ValueError("candidate drift")
    j = paths["journal_sha256"]
    if backup.identity(j) != record["new_identity"]:
        raise ValueError("candidate identity mismatch")
    cp = json.loads(paths["checkpoint_sha256"].read_bytes())
    old = json.loads(paths["prior_checkpoint_sha256"].read_bytes())
    if cp != old | {"identity": record["new_identity"]}:
        raise ValueError("checkpoint rebound mismatch")
    bridge = json.loads(paths["bridge_sha256"].read_bytes())
    if bridge["identity"] != record["new_identity"]:
        raise ValueError("bridge rebound mismatch")
    with closing(backup.ro(j)) as db:
        verify_prefix(db, cp, record["new_identity"])
        if (
            db.execute("pragma integrity_check").fetchone()[0] != "ok"
            or db.execute("pragma foreign_key_check").fetchone()
        ):
            raise ValueError("candidate SQLite integrity failure")
        tip = db.execute("select max(seq) from events").fetchone()[0]
        if (
            tip != record["verified_prefix_tip"]
            or anchor(db, tip) != record["verified_prefix_anchor"]
        ):
            raise ValueError("candidate tip mismatch")
        if (
            db.execute("select count(*) from acknowledgements").fetchone()[0]
            != record["ack_count"]
        ):
            raise ValueError("candidate acknowledgement mismatch")
        reserved = record["reserved_interval"]
        high = reserved[1] if reserved else tip
        if (
            db.execute(
                "select seq from sqlite_sequence where name='events'"
            ).fetchone()[0]
            != high
        ):
            raise ValueError("candidate reservation mismatch")
    return dict(record)
