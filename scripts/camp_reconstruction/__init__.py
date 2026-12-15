"""Offline CAMP reconstruction; never an adoption or delivery authority."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

Json = dict[str, Any]
MAX_BYTES = 128 * 1024 * 1024
DB_KINDS = {
    "events.sqlite3": "journal",
    "historical-work.sqlite3": "history",
    "dispatch.sqlite3": "dispatch",
    "general-inbox.sqlite3": "inbox-general",
    "restricted-inbox.sqlite3": "inbox-restricted",
}
JSON_FILES = frozenset(
    (
        "acceptance.json",
        "ledger.json",
        "matrix.json",
        "steward-delta.json",
        "epoch-bridge.json",
    )
)
FILES = frozenset(DB_KINDS) | JSON_FILES
FLAGS = {
    "hold": r"\b(?:WITHHOLD|HOLD|DO NOT MERGE|NOT_READY)\b",
    "ack": r"\bACK\b",
    "review": r"\b(?:review|assurance|domain)\b",
    "closure": r"\b(?:closure|closed|landed|merged)\b",
    "custody": r"\b(?:custody|lease|writer)\b",
    "owner": r"\bowner\b",
}


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode()


def unique(pairs: list[tuple[str, Any]]) -> Json:
    result: Json = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON field")
        result[k] = v
    return result


def obj(raw: bytes) -> Json:
    def invalid_constant(_: str) -> Any:
        raise ValueError("nonfinite JSON constant")

    value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("JSON object required")
    return value


def private_dir(path: Path) -> None:
    if path != path.resolve() or not path.is_absolute():
        raise ValueError("canonical absolute directory required")
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("private directory required")


def read(path: Path, expected: str | None = None) -> bytes:
    private_dir(path.parent)
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("canonical input required")
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        s = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(s.st_mode)
            or s.st_uid != os.getuid()
            or s.st_mode & 0o077
            or s.st_size > MAX_BYTES
        ):
            raise ValueError("private bounded file required")
        raw = f.read(MAX_BYTES + 1)
        end = os.fstat(f.fileno())
        if len(raw) != s.st_size or (s.st_size, s.st_mtime_ns, s.st_ino) != (
            end.st_size,
            end.st_mtime_ns,
            end.st_ino,
        ):
            raise ValueError("input changed")
    if expected is not None and digest(raw) != expected:
        raise ValueError("input pin mismatch")
    return raw


def fresh(path: Path) -> None:
    private_dir(path.parent)
    if path != path.resolve() or any(
        (p / ".git").exists() or (p / "camp-ops-active-release.json").exists()
        for p in (path, *path.parents)
    ):
        raise ValueError("output must remain outside Git and adopted state")
    path.mkdir(mode=0o700)


def write(path: Path, raw: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp required")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timezone required")
    return t


def tracker_ids(public: list[str], restricted: str) -> set[str]:
    ids = [*public, restricted]
    if (
        len(public) != 3
        or len(set(ids)) != 4
        or any(
            not isinstance(x, str) or not re.fullmatch(r"[1-9][0-9]*", x) for x in ids
        )
    ):
        raise ValueError("three public and one distinct restricted tracker required")
    return set(ids)


def index(
    snapshot: Json, name: str, snapshot_hash: str, public: list[str], restricted: str
) -> Json:
    """Validate a complete count-first detached export; classify retrieval hints only."""
    expected = tracker_ids(public, restricted)
    if (
        snapshot.get("schema") != 1
        or set(snapshot["trackers"]) != expected
        or Path(name).name != name
    ):
        raise ValueError("baseline scope/schema mismatch")
    stamp(snapshot["created"])
    records: Json = {}
    for tracker, data in snapshot["trackers"].items():
        comments = data["comments"]
        count = data["count"]
        if (
            not isinstance(comments, list)
            or type(count) is not int
            or count != len(comments)
            or data.get("stable") is not True
            or data.get("end_count") != count
            or data.get("unique") != count
            or data.get("duplicate_count") != 0
            or data.get("concurrent_changes") != 0
        ):
            raise ValueError("incomplete or unstable export")
        for row in comments:
            ident = row["id"]
            body = row["body"]
            if (
                type(ident) is not int
                or ident <= 0
                or str(ident) in records
                or not isinstance(body, str)
            ):
                raise ValueError("duplicate or malformed source")
            if (
                stamp(row["created"]) > stamp(row["updated"])
                or digest(body.encode()) != row["sha256"]
            ):
                raise ValueError("source version mismatch")
            records[str(ident)] = {
                "tracker": tracker,
                "created": row["created"],
                "updated": row["updated"],
                "sha256": row["sha256"],
                "refs": sorted(
                    {int(n) for n in re.findall(r"(?<!\w)#(\d{3,5})(?!\d)", body)}
                ),
                "flags": [
                    k for k, pattern in FLAGS.items() if re.search(pattern, body, re.I)
                ],
                "title": body.splitlines()[0][:180] if body else "",
            }
    return {"snapshot": name, "sha256": snapshot_hash, "records": records}


def build_baseline(
    public_export: Path,
    public_sha: str,
    restricted_export: Path,
    restricted_sha: str,
    public: list[str],
    restricted: str,
    destination: Path,
) -> Json:
    """Join separately pinned lane exports only within one owner-private bundle."""
    a = obj(read(public_export, public_sha))
    b = obj(read(restricted_export, restricted_sha))
    if (
        a.get("schema") != 1
        or b.get("schema") != 1
        or set(a["trackers"]) != set(public)
        or set(b["trackers"]) != {restricted}
    ):
        raise ValueError("source lane mismatch")
    created = max((a["created"], b["created"]), key=stamp)
    snapshot = {
        "schema": 1,
        "created": created,
        "trackers": a["trackers"] | b["trackers"],
    }
    raw = encode(snapshot)
    name = "history-baseline.json"
    idx = index(snapshot, name, digest(raw), public, restricted)
    fresh(destination)
    write(destination / name, raw)
    write(destination / "history-index.json", encode(idx))
    result = {
        "status": "BASELINE_CANDIDATE_NOT_ADOPTED",
        "records": len(idx["records"]),
        "snapshot_sha256": digest(raw),
        "index_sha256": digest(encode(idx)),
        "public_export_sha256": public_sha,
        "restricted_export_sha256": restricted_sha,
        "semantic_credit": 0,
    }
    write(destination / "baseline-receipt.json", encode(result))
    sync_dir(destination)
    return result


def verify_index(
    snapshot_raw: bytes, idx: Json, public: list[str], restricted: str
) -> None:
    generated = index(
        obj(snapshot_raw), idx["snapshot"], digest(snapshot_raw), public, restricted
    )
    if idx["sha256"] != generated["sha256"] or set(idx["records"]) != set(
        generated["records"]
    ):
        raise ValueError("baseline index census mismatch")
    for ident, actual in generated["records"].items():
        old = idx["records"][ident]
        if any(
            old[k] != actual[k] for k in ("tracker", "created", "updated", "sha256")
        ):
            raise ValueError("baseline index version mismatch")
        if not isinstance(old["flags"], list) or any(
            not isinstance(x, str) for x in old["flags"]
        ):
            raise ValueError("invalid index hints")


@contextmanager
def detached_db(path: Path) -> Iterator[sqlite3.Connection]:
    if any(
        path.with_name(path.name + suffix).exists()
        for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError("detached database required, no live sidecars")
    raw = read(path)
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        db.execute("pragma trusted_schema=off")
        db.execute("pragma query_only=on")
        if (
            db.execute("pragma user_version").fetchone()[0] != 1
            or db.execute("pragma integrity_check").fetchall() != [("ok",)]
            or db.execute("pragma foreign_key_check").fetchone()
        ):
            raise ValueError("database integrity or schema version mismatch")
        if any(
            x[0] not in ("table", "index")
            for x in db.execute("select type from sqlite_schema")
        ):
            raise ValueError("unexpected database schema objects")
        yield db
    if read(path) != raw:
        raise ValueError("detached database changed")


def anchor(db: sqlite3.Connection, seq: int) -> str:
    row = db.execute(
        "select seq,kind,issue,observed,payload from events where seq=?", (seq,)
    ).fetchone()
    if row is None:
        raise ValueError("checkpoint anchor absent")
    return digest(
        json.dumps(list(row), ensure_ascii=False, separators=(",", ":")).encode()
    )


def inspect_journal(
    path: Path, cp: Json, bridge: Json, identity: list[int], public: list[str]
) -> Json:
    if cp["identity"] != identity or bridge["identity"] != identity:
        raise ValueError("source epoch identity mismatch")
    with detached_db(path) as db:
        tip = db.execute("select max(seq) from events").fetchone()[0]
        if (
            type(tip) is not int
            or cp["through"] > tip
            or anchor(db, cp["through"]) != cp["anchor_hash"]
        ):
            raise ValueError("checkpoint not contained in snapshot")
        if not {tuple(x) for x in cp["acks"]} <= set(
            db.execute("select consumer,seq,acknowledged from acknowledgements")
        ):
            raise ValueError("prior ACK missing")
        for v in cp["versions"]:
            row = db.execute(
                "select kind,issue,payload from events where seq=?", (v["seq"],)
            ).fetchone()
            if not row:
                raise ValueError("prior version absent")
            body = obj(row[2].encode())
            if (
                row[0],
                row[1],
                body["id"],
                body["updated"],
                digest(body["body"].encode()),
            ) != (
                v["kind"],
                v["issue"],
                v["comment_id"],
                v["updated"],
                v["body_sha256"],
            ):
                raise ValueError("prior version mismatch")
        if any(
            str(row[0]) not in public
            for row in db.execute("select distinct issue from comments")
        ):
            raise ValueError("unexpected public journal scope")
        return {
            "tip": tip,
            "anchor_hash": anchor(db, tip),
            "ack_count": db.execute("select count(*) from acknowledgements").fetchone()[
                0
            ],
            "sequence_high": db.execute(
                "select seq from sqlite_sequence where name='events'"
            ).fetchone()[0],
        }


def verify_snapshot(folder: Path, expected: str) -> tuple[Json, dict[str, bytes]]:
    raw = read(folder / "manifest.json", expected)
    m = obj(raw)
    if (
        m.get("schema") != "dutchbay.steward.backup.v1"
        or set(m["files"]) != FILES
        or {p.name for p in folder.iterdir()} != FILES | {"manifest.json"}
    ):
        raise ValueError("snapshot manifest census mismatch")
    result = {}
    for name, entry in m["files"].items():
        data = read(folder / name, entry["sha256"])
        if len(data) != entry["bytes"] or entry.get("kind") != DB_KINDS.get(name):
            raise ValueError("snapshot metadata mismatch")
        result[name] = data
    return m, result


def inspect_history(path: Path, allowed: set[str], restricted: str) -> Json:
    with detached_db(path) as db:
        keys = set()
        current = set()
        for tracker, ident, sha, body, latest in db.execute(
            "select tracker,id,sha,body,current_version from sources"
        ):
            k = (tracker, ident, sha)
            if (
                tracker not in allowed
                or digest(body.encode()) != sha
                or k in keys
                or latest not in (0, 1)
            ):
                raise ValueError("invalid history source")
            keys.add(k)
            if latest:
                if k[:2] in current:
                    raise ValueError("duplicate current version")
                current.add(k[:2])
        for tracker, ident, sha, evidence in db.execute(
            "select tracker,id,sha,evidence from dispositions"
        ):
            if (tracker, ident, sha) not in keys:
                raise ValueError("orphan disposition")
            for ref in json.loads(evidence):
                if (
                    isinstance(ref, dict)
                    and "tracker" in ref
                    and (
                        (ref["tracker"] == restricted) != (tracker == restricted)
                        or (ref["tracker"], ref["id"], ref["sha"]) not in keys
                    )
                ):
                    raise ValueError("disposition evidence boundary")
        return {
            "source_versions": len(keys),
            "dispositions": db.execute("select count(*) from dispositions").fetchone()[
                0
            ],
        }


def stage(
    local: Path,
    external: Path,
    manifest_sha: str,
    baseline: Path,
    baseline_sha: str,
    index_path: Path,
    index_sha: str,
    public: list[str],
    restricted: str,
    destination: Path,
) -> Json:
    """Reconstruct detached state bytes, not activate or rebind a live runtime."""
    if local == external or local.samefile(external):
        raise ValueError("distinct snapshot copies required")
    m, data = verify_snapshot(local, manifest_sha)
    other, other_data = verify_snapshot(external, manifest_sha)
    if m != other or data != other_data:
        raise ValueError("snapshot copy parity mismatch")
    baseline_raw = read(baseline, baseline_sha)
    idx_raw = read(index_path, index_sha)
    idx = obj(idx_raw)
    if (
        Path(idx["snapshot"]).name != idx["snapshot"]
        or idx["snapshot"] in FILES
        or idx["snapshot"]
        in ("history-index.json", "manifest.json", "reconstruction-receipt.json")
    ):
        raise ValueError("unsafe snapshot filename")
    verify_index(baseline_raw, idx, public, restricted)
    cp = obj(data["steward-delta.json"])
    journal = inspect_journal(
        local / "events.sqlite3",
        cp,
        obj(data["epoch-bridge.json"]),
        m["journal_identity"],
        public,
    )
    if journal["tip"] != m["files"]["events.sqlite3"]["verified"]["tip"]:
        raise ValueError("journal tip pin mismatch")
    history = inspect_history(
        local / "historical-work.sqlite3", tracker_ids(public, restricted), restricted
    )
    for name, lane in (
        ("general-inbox.sqlite3", "general"),
        ("restricted-inbox.sqlite3", "restricted"),
    ):
        with detached_db(local / name) as db:
            # Reuse landed verifier, not the predecessor's role-display reader.
            native = importlib.import_module("scripts.steward_ops_connect")
            native.validate_inbox(db, lane)
            if db.execute("select lane from inbox_meta").fetchall() != [(lane,)]:
                raise ValueError("inbox lane mismatch")
            if db.execute(
                "select 1 from receipts r left join inbox i on r.message_id=i.id where i.id is null or r.recipient!=i.recipient limit 1"
            ).fetchone():
                raise ValueError("inbox receipt mismatch")
    with detached_db(local / "dispatch.sqlite3") as db:
        db.execute("select count(*) from routes").fetchone()
        db.execute("select count(*) from attempts").fetchone()
    if set(obj(data["ledger.json"])["trackers"]) != tracker_ids(public, restricted):
        raise ValueError("ledger scope mismatch")
    for name in JSON_FILES:
        obj(data[name])
    if verify_snapshot(local, manifest_sha) != (m, data) or verify_snapshot(
        external, manifest_sha
    ) != (other, other_data):
        raise ValueError("snapshot changed during logical verification")
    fresh(destination)
    files = data | {
        idx["snapshot"]: baseline_raw,
        "history-index.json": idx_raw,
        "snapshot-manifest.json": read(local / "manifest.json", manifest_sha),
    }
    for name, raw in files.items():
        write(destination / name, raw)
    receipt = {
        "status": "DETACHED_RECONSTRUCTION_NOT_ADOPTED",
        "manifest_sha256": manifest_sha,
        "files": {name: digest(raw) for name, raw in files.items()},
        "journal": journal,
        "history": history,
        "source_identity": m["journal_identity"],
        "identity_rebound": False,
        "ack_replay": False,
        "programme_certified": False,
        "dispatch_enabled": False,
    }
    write(destination / "reconstruction-receipt.json", encode(receipt))
    sync_dir(destination)
    sync_dir(destination.parent)
    return receipt


def verify_stage(destination: Path, expected: str) -> Json:
    rec = obj(read(destination / "reconstruction-receipt.json", expected))
    if rec["status"] != "DETACHED_RECONSTRUCTION_NOT_ADOPTED" or set(
        p.name for p in destination.iterdir()
    ) != set(rec["files"]) | {"reconstruction-receipt.json"}:
        raise ValueError("incomplete reconstruction")
    for name, sha in rec["files"].items():
        if Path(name).name != name:
            raise ValueError("unsafe reconstruction name")
        read(destination / name, sha)
    return rec


def suffix(prior: Json, verified_tip: int, observed: Json, public: list[str]) -> Json:
    """Recover independently observed exact source versions as evidence, not events."""
    if (
        type(verified_tip) is not int
        or verified_tip < 0
        or prior["through"] < verified_tip
    ):
        raise ValueError("invalid prior prefix")
    if set(observed["trackers"]) != set(public):
        raise ValueError("public suffix evidence only")
    rows = {}
    for tracker, data in observed["trackers"].items():
        for item in data["comments"]:
            sha = digest(item["body"].encode())
            if sha != item["sha256"]:
                raise ValueError("suffix evidence hash mismatch")
            k = (int(tracker), item["id"], item["updated"], sha)
            if k in rows:
                raise ValueError("duplicate suffix evidence")
            rows[k] = item
    found = []
    missing = []
    seen = set()
    for v in prior["versions"]:
        seq = v["seq"]
        if seq in seen or seq > prior["through"] or str(v["issue"]) not in public:
            raise ValueError("invalid prior version identity")
        seen.add(seq)
        if seq <= verified_tip:
            continue
        k = (v["issue"], v["comment_id"], v["updated"], v["body_sha256"])
        if k in rows:
            found.append({"prior_version": v, "source": rows[k]})
        else:
            missing.append(v)
    return {
        "status": "SUFFIX_EVIDENCE_ONLY",
        "verified_prefix_tip": verified_tip,
        "prior_checkpoint": prior["through"],
        "recovered": found,
        "unverified": missing,
        "unknown_intervening_revisions_possible": True,
        "journal_rows_created": 0,
        "acks_created": 0,
        "reservation_is_not_loss_count": True,
    }


def capture_export(
    repo: str, trackers: list[str], api: Callable[[str], Any], destination: Path
) -> Json:
    """Read-only count-first two-pass lane export; no approval or historical coverage inference."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("explicit repository slug required")
    if (
        not trackers
        or len(trackers) not in (1, 3)
        or len(set(trackers)) != len(trackers)
        or any(not re.fullmatch(r"[1-9][0-9]*", x) for x in trackers)
    ):
        raise ValueError("one restricted or three public tracker IDs required")
    out: Json = {}
    for tracker in trackers:
        started = datetime.now(UTC).isoformat()
        path = f"repos/{repo}/issues/{tracker}"
        url = f"https://api.github.com/{path}"

        def scan(path: str = path, url: str = url) -> tuple[int, list[Json]]:
            count = api(path)["comments"]
            if type(count) is not int or not 0 <= count <= 10000:
                raise ValueError("unbounded source count")
            rows: list[Json] = []
            ids = set()
            for page in range(1, (count + 99) // 100 + 1):
                batch = api(f"{path}/comments?per_page=100&page={page}")
                if not isinstance(batch, list) or len(batch) != min(
                    100, count - 100 * (page - 1)
                ):
                    raise ValueError("incomplete source page")
                for item in batch:
                    ident = item["id"]
                    if (
                        type(ident) is not int
                        or ident <= 0
                        or ident in ids
                        or item["issue_url"] != url
                    ):
                        raise ValueError("source identity mismatch")
                    ids.add(ident)
                    body = item["body"]
                    if not isinstance(body, str) or stamp(item["created_at"]) > stamp(
                        item["updated_at"]
                    ):
                        raise ValueError("invalid source version")
                    rows.append(
                        {
                            "id": ident,
                            "body": body,
                            "sha256": digest(body.encode()),
                            "created": item["created_at"],
                            "updated": item["updated_at"],
                            "author": (
                                None
                                if item.get("user") is None
                                else item["user"]["login"]
                            ),
                            "url": item["html_url"],
                        }
                    )
            if api(path)["comments"] != count or len(rows) != count:
                raise ValueError("source count changed")
            return count, sorted(rows, key=lambda x: x["id"])

        first, second = scan(), scan()
        if first != second:
            raise ValueError("source versions changed between full scans")
        count, rows = first
        out[tracker] = {
            "tracker": tracker,
            "repo": repo,
            "issue": int(tracker),
            "comments": rows,
            "count": count,
            "end_count": count,
            "unique": count,
            "duplicate_count": 0,
            "concurrent_changes": 0,
            "stable": True,
            "started": started,
            "finished": datetime.now(UTC).isoformat(),
            "pages": 2 * ((count + 99) // 100),
        }
    result = {"schema": 1, "created": datetime.now(UTC).isoformat(), "trackers": out}
    raw = encode(result)
    if len(raw) > MAX_BYTES:
        raise ValueError("export exceeds size bound")
    fresh(destination)
    write(destination / "source-export.json", raw)
    sync_dir(destination)
    return {
        "status": "DETACHED_EXPORT_NOT_ADOPTED",
        "sha256": digest(raw),
        "records": sum(x["count"] for x in out.values()),
    }


RUNTIME_FILES = frozenset(
    (
        "camp_ops_entry.py",
        "camp_cycle.py",
        "camp_scan.py",
        "camp_acceptance.py",
        "camp_matrix.py",
        "camp_history_work.py",
        "steward_delta.py",
        "test_batch100.py",
        "test_camp_cycle.py",
        "test_camp_ops_entry.py",
        "test_camp_ops_regression.py",
    )
)


def runtime_subject(runtime: Path, expected: str) -> Json:
    private_dir(runtime)
    if any(
        (p / ".git").exists() or (p / "camp-ops-active-release.json").exists()
        for p in (runtime, *runtime.parents)
    ):
        raise ValueError("runtime must remain outside Git and adopted state")
    manifest = obj(read(runtime / "candidate-manifest.json", expected))
    if (
        manifest.get("schema") != "camp.runtime.candidate.v1"
        or manifest.get("status") != "CANDIDATE_NOT_ADOPTED"
        or set(manifest["files"]) != RUNTIME_FILES
    ):
        raise ValueError("unqualified runtime candidate")
    for name, sha in manifest["files"].items():
        read(runtime / name, sha)
    return manifest


def hydrate(
    reconstruction: Path, reconstruction_sha: str, runtime: Path, runtime_sha: str
) -> Json:
    """Attach verified private state to the separately generated runtime candidate.

    No interpreter launch, adoption pointer, journal rebinding, ACK or dispatch.
    """
    if (
        reconstruction == runtime
        or reconstruction in runtime.parents
        or runtime in reconstruction.parents
    ):
        raise ValueError("distinct private candidate roots required")
    rec = verify_stage(reconstruction, reconstruction_sha)
    manifest = runtime_subject(runtime, runtime_sha)
    if {p.name for p in runtime.iterdir()} != RUNTIME_FILES | {
        "candidate-manifest.json"
    }:
        raise ValueError("runtime candidate not pristine")
    if set(rec["files"]) & (
        RUNTIME_FILES | {"candidate-manifest.json", "hydration-receipt.json"}
    ):
        raise ValueError("source/state name collision")
    for name, sha in rec["files"].items():
        write(runtime / name, read(reconstruction / name, sha))
    result = {
        "status": "HYDRATED_NOT_ADOPTED",
        "runtime_manifest_sha256": runtime_sha,
        "reconstruction_receipt_sha256": reconstruction_sha,
        "source_files": manifest["files"],
        "state_files": rec["files"],
        "dispatch_enabled": False,
        "identity_rebound": False,
        "ack_replay": False,
    }
    write(runtime / "hydration-receipt.json", encode(result))
    sync_dir(runtime)
    return result


def verify_hydrated(runtime: Path, receipt_sha: str) -> Json:
    receipt = obj(read(runtime / "hydration-receipt.json", receipt_sha))
    manifest = runtime_subject(runtime, receipt["runtime_manifest_sha256"])
    if (
        receipt["status"] != "HYDRATED_NOT_ADOPTED"
        or manifest["files"] != receipt["source_files"]
    ):
        raise ValueError("hydrated runtime subject mismatch")
    expected = (
        RUNTIME_FILES
        | {"candidate-manifest.json", "hydration-receipt.json"}
        | set(receipt["state_files"])
    )
    if {p.name for p in runtime.iterdir()} != expected:
        raise ValueError("hydrated candidate census mismatch")
    for name, sha in receipt["state_files"].items():
        if Path(name).name != name or name in RUNTIME_FILES:
            raise ValueError("invalid state file name")
        read(runtime / name, sha)
    return receipt
