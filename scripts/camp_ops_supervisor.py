"""Unprivileged CAMP-OPS stage supervisor; explicit cutover required.

The adopted controller remains the only authoritative disposition writer.
No publication, agent dispatch, proposal submission, acceptance or merge command
is executed here. A missing external decision is a durable wait, not completion.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import hydra
from hydra.core.config_store import ConfigStore
from omegaconf import DictConfig, OmegaConf

if not TYPE_CHECKING and __package__:
    from . import tracker_lineage as _lineage
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import tracker_lineage as _lineage

ROOT = Path.home() / ".local/state/camp-whale-watch"
_TRACKERS = _lineage.load_registry()
#: Every public tracker in config/trackers.json, predecessors included (#2541 roll-over).
PUBLIC_TRACKERS = tuple(str(n) for n in _TRACKERS.all_trackers())
#: The first tracker of each lineage: always present in a coverage summary.
ORIGINAL_TRACKERS = tuple(str(n) for n in _TRACKERS.originals())
ENTRY_SHA = "6a7ebb3fd18649474805eb9914bd361a9c8700762ff34d7b8771ee43921e718b"
LEGACY_BATCH = 10
BATCH100 = 100
LOGICAL_TARGET = 500
ORIGINAL = (
    "WB-01",
    "PAIR-02",
    "CLI-01",
    "PROV-01",
    "COHORT-01",
    "V7-INT",
    "HELD-01",
    "READY-01",
    "QSTS-01",
    "SENS-01",
)
REQUIRED = (
    "scan",
    "dedup",
    "heartbeat_source",
    "heartbeat",
    "steward",
    "acceptance",
    "history",
    "matrix",
    "final_history",
)
Json = dict[str, Any]
Command = Callable[[str, tuple[str, ...]], Json]


class Blocked(RuntimeError):
    """A prerequisite was not independently established."""


class StopFlag:
    """Signal handler writes a plain flag, never acquires a condition lock."""

    def __init__(self) -> None:
        self.requested = False

    def set(self) -> None:
        self.requested = True

    def clear(self) -> None:
        self.requested = False

    def is_set(self) -> bool:
        return self.requested

    def wait(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while not self.requested:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(
                min(
                    0.25, remaining
                )  # arch01: operational stop-signal poll interval (s)
            )


STOP = StopFlag()


class Busy(Blocked):
    """The adopted controller refused custody; supervisor may revalidate and retry."""


class StopRequested(Blocked):
    """An ordinary stop request; child cleanup precedes return."""


class NotAdopted(Blocked):
    """Stop; the adopted runtime or explicit cutover is absent."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc() -> str:
    return datetime.now(UTC).isoformat()


def cycle_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%HZ")


def strict_json(raw: bytes | str) -> Any:
    """Bounded, unambiguous JSON for evidence and controller inputs."""
    if len(raw) > 16_777_216:  # arch01: operational 16 MiB byte limit on JSON payload
        raise Blocked("JSON input exceeds bound")

    def pairs(items: list[tuple[str, Any]]) -> Json:
        result: Json = {}
        for name, value in items:
            if name in result:
                raise Blocked("duplicate JSON member")
            result[name] = value
        return result

    def number(value: str) -> float:
        result = float(value)
        if not math.isfinite(result):
            raise Blocked("nonfinite JSON number")
        return result

    def constant(_: str) -> Any:
        raise Blocked("nonfinite JSON constant")

    try:
        return json.loads(
            raw, object_pairs_hook=pairs, parse_float=number, parse_constant=constant
        )
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Blocked("invalid JSON") from exc


def checked_json(raw: bytes) -> Json:
    value = strict_json(raw)
    if not isinstance(value, dict):
        raise Blocked("expected JSON object")
    return value


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=False, exist_ok=True)
    st = path.stat()
    if (
        path.is_symlink()
        or not path.is_dir()
        or st.st_uid != os.getuid()
        or st.st_mode & 0o077
    ):
        raise Blocked("unsafe private directory")


def read_regular(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise Blocked("unsafe receipt file")
        return stream.read()


def atomic_record(path: Path, obj: Json, *, replace: bool = False) -> None:
    """Publish a complete receipt, never overwrite attempt evidence."""
    data = (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    tmp = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)


class Journal:
    def __init__(self, directory: Path):
        self.directory = directory
        private_dir(directory)

    def write(self, kind: str, cycle: str, payload: Json) -> None:
        atomic_record(
            self.directory / f"{cycle}-{uuid4().hex}-{kind}.json",
            {
                "schema": "camp.supervisor.receipt.v1",
                "at": utc(),
                "cycle": cycle,
                "kind": kind,
                **payload,
            },
        )

    def latest(self, result: Json) -> None:
        self.write("tick", result["cycle"], result)
        atomic_record(self.directory / "latest.json", result, replace=True)


def verify_cutover(root: Path, expected: str, subject: str) -> None:
    """Local pin guard, NOT proof of external approval or OS isolation."""
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or not re.fullmatch(
        r"[0-9a-f]{64}", subject
    ):
        raise NotAdopted("cutover digest required")
    raw = read_regular(root / "supervisor-cutover.json")
    rec = checked_json(raw)
    refs = rec.get("review_receipts")
    if (
        digest(raw) != expected
        or rec.get("schema") != "camp.supervisor.cutover.v1"
        or rec.get("status") != "ADOPTED"
        or rec.get("supervisor_sha256") != subject
        or rec.get("entrypoint_sha256") != ENTRY_SHA
        or rec.get("exclusive_writer_verified") is not True
        or not isinstance(rec.get("owner_receipt"), str)
        or not rec["owner_receipt"].strip()
        or not isinstance(refs, list)
        or len(refs) != 2
        or not all(isinstance(x, str) and x.strip() for x in refs)
        or refs[0] == refs[1]
    ):
        raise NotAdopted("matching independently authorized cutover absent")


@dataclass(frozen=True)
class RuntimeBinding:
    """Explicit v2 cutover pins; never inferred from a generated candidate."""

    cutover_sha256: str
    supervisor_sha256: str
    entrypoint_sha256: str
    adoption_sha256: str
    manifest_sha256: str
    controller_sha256: str
    target: int = LOGICAL_TARGET

    def verify(self, root: Path) -> None:
        values = (
            self.cutover_sha256,
            self.supervisor_sha256,
            self.entrypoint_sha256,
            self.adoption_sha256,
            self.manifest_sha256,
            self.controller_sha256,
        )
        if any(
            not isinstance(x, str) or not re.fullmatch(r"[0-9a-f]{64}", x)
            for x in values
        ):
            raise NotAdopted("exact runtime binding required")
        if (
            type(self.target) is not int
            or self.target < LOGICAL_TARGET
            or self.target > 10000
            or self.target % BATCH100
        ):
            raise NotAdopted("invalid batch100 logical target")
        if digest(Path(__file__).read_bytes()) != self.supervisor_sha256:
            raise NotAdopted("supervisor source drift")
        raw = read_regular(root / "supervisor-cutover.json")
        rec = checked_json(raw)
        refs = rec.get("review_receipts")
        expected = {
            "schema": "camp.supervisor.cutover.v2",
            "status": "ADOPTED",
            "profile": "batch100",
            "supervisor_sha256": self.supervisor_sha256,
            "entrypoint_sha256": self.entrypoint_sha256,
            "adoption_pointer_sha256": self.adoption_sha256,
            "manifest_sha256": self.manifest_sha256,
            "controller_sha256": self.controller_sha256,
            "transaction_limit": BATCH100,
            "logical_target": self.target,
        }
        if (
            digest(raw) != self.cutover_sha256
            or any(rec.get(k) != v for k, v in expected.items())
            or rec.get("exclusive_writer_verified") is not True
            or not isinstance(rec.get("owner_receipt"), str)
            or not rec["owner_receipt"].strip()
            or not isinstance(refs, list)
            or len(refs) != 2
            or not all(isinstance(x, str) and x.strip() for x in refs)
            or refs[0] == refs[1]
        ):
            raise NotAdopted(
                "matching independently authorized batch100 cutover absent"
            )
        if digest(read_regular(root / "camp_ops_entry.py")) != self.entrypoint_sha256:
            raise NotAdopted("entrypoint digest mismatch")
        pointer_raw = read_regular(root / "camp-ops-active-release.json")
        pointer = checked_json(pointer_raw)
        if (
            digest(pointer_raw) != self.adoption_sha256
            or pointer.get("schema") != "camp.ops.adoption.v1"
            or pointer.get("status") != "ADOPTED"
            or pointer.get("manifest_sha256") != self.manifest_sha256
            or pointer.get("controller_sha256") != self.controller_sha256
        ):
            raise NotAdopted("adopted runtime pointer mismatch")

        def pinned(relative: Any, expected_hash: str) -> bytes:
            if (
                not isinstance(relative, str)
                or Path(relative).is_absolute()
                or ".." in Path(relative).parts
            ):
                raise NotAdopted("unsafe adoption evidence path")
            p = root / relative
            if p.resolve() != root.resolve() / relative:
                raise NotAdopted("linked adoption evidence")
            data = read_regular(p)
            if digest(data) != expected_hash:
                raise NotAdopted("adopted runtime subject drift")
            return data

        manifest = checked_json(
            pinned(pointer.get("manifest_path"), self.manifest_sha256)
        )
        pinned(pointer.get("controller_path"), self.controller_sha256)
        files = manifest.get("files")
        if (
            not isinstance(files, dict)
            or files.get("camp_ops_entry.py") != self.entrypoint_sha256
            or files.get("camp_cycle.py") != self.controller_sha256
        ):
            raise NotAdopted("manifest runtime mismatch")
        # The adopted entrypoint independently verifies all review receipts and
        # runtime utilities before executing the exact controller bytes.
        for name in (
            "camp_scan.py",
            "camp_acceptance.py",
            "camp_matrix.py",
            "camp_history_work.py",
            "steward_delta.py",
        ):
            expected_hash = files.get(name)
            if not isinstance(expected_hash, str) or not re.fullmatch(
                r"[0-9a-f]{64}", expected_hash
            ):
                raise NotAdopted("missing runtime utility pin")
            pinned(name, expected_hash)


def binding_from_cutover(
    root: Path, expected: str, subject: str, target: int
) -> RuntimeBinding:
    raw = read_regular(root / "supervisor-cutover.json")
    record = checked_json(raw)
    result = RuntimeBinding(
        expected,
        subject,
        str(record.get("entrypoint_sha256")),
        str(record.get("adoption_pointer_sha256")),
        str(record.get("manifest_sha256")),
        str(record.get("controller_sha256")),
        target,
    )
    result.verify(root)
    return result


def reviewed_count(state: Json, batch100: bool) -> int:
    rows = state["reviews"]
    if not isinstance(rows, list):
        raise Blocked("invalid review checkpoint")
    if batch100:
        if any(
            not isinstance(k, list)
            or len(k) != 3
            or not all(isinstance(v, str) for v in k)
            or k[0] not in (*PUBLIC_TRACKERS, "84")
            or not re.fullmatch(r"[1-9][0-9]*", k[1])
            or not re.fullmatch(r"[0-9a-f]{64}", k[2])
            for k in rows
        ):
            raise Blocked("invalid exact review key")
        if len({tuple(k) for k in rows}) != len(rows):
            raise Blocked("duplicate review credit")
    return len(rows)


def verified_reviewed_count(root: Path, state: Json) -> int:
    """Only current cycle keys with explicit SQLite disposition rows count."""
    count = reviewed_count(state, True)
    path = root / "historical-work.sqlite3"
    if path.is_symlink() or not path.is_file():
        raise Blocked("historical disposition database unavailable")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("pragma query_only=on")
        for key in state["reviews"]:
            matches = db.execute(
                "select state from dispositions where tracker=? and id=? and sha=?", key
            ).fetchall()
            if len(matches) != 1 or matches[0][0] not in (
                "REVIEWED_OPEN",
                "REVIEWED_HISTORICAL",
                "REVIEWED_STANDING_DIRECTIVE",
                "REVIEWED_SUPERSEDED",
                "REVIEWED_SCOPED_RECEIPT",
            ):
                raise Blocked("review credit not persisted exactly")
    return count


def run_process(command: list[str], timeout: int) -> tuple[int, bytes]:
    # Signal handlers only set STOP, including during process construction.
    if STOP.is_set():
        raise StopRequested("supervisor stop requested")
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        deadline = time.monotonic() + timeout
        try:
            while True:
                if STOP.is_set():
                    raise StopRequested("supervisor stop requested")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Blocked("command timeout; inspect controller checkpoint")
                try:
                    stdout, _ = process.communicate(
                        timeout=min(0.25, remaining)  # arch01: pipe poll interval (s)
                    )
                except subprocess.TimeoutExpired:
                    continue
                if STOP.is_set():
                    raise StopRequested("supervisor stop requested")
                return process.returncode, stdout
        except BaseException:
            # Retain singleton custody until our child is collected. SIGKILL
            # of the supervisor itself is outside this cooperative guarantee.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise


class AdoptedController:
    def __init__(
        self, root: Path, journal: Journal, binding: RuntimeBinding | None = None
    ):
        self.root = root
        self.journal = journal
        self.binding = binding

    def __call__(self, cycle: str, args: tuple[str, ...]) -> Json:
        batch = str(BATCH100 if self.binding else LEGACY_BATCH)
        allowed = {
            ("status",),
            ("resume",),
            ("prepare",),
            ("dedup",),
            ("advance",),
            ("finalize",),
            ("ingest-public", "--limit", "20"),
            ("ingest-restricted", "--limit", "20"),
            ("batch", "--operational", "--limit", batch),
        }
        allowed.update(
            ("batch", "--scope", scope, "--limit", batch)
            + (("--restricted",) if scope == "V7-INT" else ())
            for scope in ORIGINAL
        )
        if self.binding:
            allowed.update(batch100_selections())
        is_receipt = (
            len(args) == 2
            and args[0] == "receipt"
            and re.fullmatch(r"[1-9][0-9]*", args[1]) is not None
        )
        if args not in allowed and not is_receipt:
            raise Blocked("command outside supervisor allowlist")
        entry = self.root / "camp_ops_entry.py"
        if self.binding:
            self.binding.verify(self.root)
        elif digest(read_regular(entry)) != ENTRY_SHA:
            raise NotAdopted("entrypoint digest mismatch")
        command = [
            sys.executable,
            "-E",
            "-s",
            "-B",
            str(entry),
            "--cycle",
            cycle,
            *args,
        ]
        # No semantic bodies, raw stdout, credentials or restricted IDs in supervisor logs.
        attempt = uuid4().hex
        start = time.monotonic()
        self.journal.write("intent", cycle, {"attempt": attempt, "command": args[0]})
        try:
            code, output = run_process(command, 600)
        except (Blocked, OSError):
            self.journal.write(
                "terminal",
                cycle,
                {
                    "attempt": attempt,
                    "exit": None,
                    "seconds": time.monotonic() - start,
                    "status": "INTERRUPTED",
                },
            )
            raise
        self.journal.write(
            "terminal",
            cycle,
            {
                "attempt": attempt,
                "exit": code,
                "seconds": time.monotonic() - start,
                "output_sha256": digest(output),
            },
        )
        if code == 78:
            raise NotAdopted("controller refused adoption")
        if code == 75:
            raise Busy("controller contention")
        if code != 0:
            raise Blocked(f"controller {args[0]} exit {code}")
        return checked_json(output)


def batch100_selections() -> list[tuple[str, ...]]:
    """Operational first, original scopes before unscoped fallback in each phase."""
    selections = []
    for operational in (True, False):
        flag = ("--operational",) if operational else ()
        for scope in ORIGINAL:
            lane = ("--restricted",) if scope == "V7-INT" else ()
            selections.append(
                ("batch", "--scope", scope, "--limit", "100") + flag + lane
            )
        for restricted in (False, True):
            lane = ("--restricted",) if restricted else ()
            selections.append(("batch", "--limit", "100") + flag + lane)
    return selections


def matrix_summary_counts(matrix: Json) -> Json:
    """Reconstruct the adopted matrix summary from the raw matrix document."""
    columns = matrix["columns"]
    expected = {"WHALE": 25, "ANN": 21, "GEO": 12}
    controls = {
        "acceptance",
        "assurance",
        "authority",
        "ci",
        "closure",
        "custody",
        "domain",
        "engineering",
        "landing",
        "runtime",
        "scope",
        "tests",
    }
    if (
        len(columns) != 58
        or matrix["counts"] != expected
        or len({c["id"] for c in columns}) != 58
        or any(set(c["cells"]) != controls for c in columns)
        or matrix["original_ten_certified"] is not False
        or matrix["programme_release_authority"] != "NONE_MATRIX_ONLY"
    ):
        raise Blocked("authoritative matrix shape mismatch")
    counts = {}
    for programme, size in expected.items():
        group = [c["cells"] for c in columns if c["programme"] == programme]
        if len(group) != size:
            raise Blocked("authoritative matrix group mismatch")
        counts[programme] = {
            "columns": size,
            "mapped_landing_verified": sum(c["landing"]["state"] == "V" for c in group),
            "columns_with_observed_merged_prs": sum(
                any(
                    r.get("state") == "MERGED" and bool(r.get("merge"))
                    for r in c["engineering"]["receipts"]
                )
                for c in group
            ),
            "recorded_closure": sum(c["closure"]["state"] == "R" for c in group),
            "certified_by_matrix": 0,
            "cell_states": dict(Counter(v["state"] for c in group for v in c.values())),
        }
    return counts


def prior_active_offer(root: Path, cycle: str) -> bool:
    """Read every prior state, including minimum-met cycles omitted by resume."""
    directory = root / "camp-ops"
    if directory.is_symlink():
        raise Blocked("unsafe controller state directory")
    for path in sorted(directory.glob("*/state.json")):
        name = path.parent.name
        if path.parent.is_symlink() or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}Z", name
        ):
            raise Blocked("unsafe controller cycle directory")
        state = checked_json(read_regular(path))
        if state["cycle"] != name:
            raise Blocked("controller state identity mismatch")
        if name < cycle and state.get("active_batch"):
            return True
    return False


def stage_json(root: Path, cycle: str, state: Json, name: str) -> Json:
    stage = state["stages"][name]
    filename = stage["output"]
    if (
        stage.get("status") != "COMPLETE"
        or not isinstance(filename, str)
        or Path(filename).name != filename
    ):
        raise Blocked("invalid stage receipt")
    raw = read_regular(root / "camp-ops" / cycle / filename)
    if digest(raw) != stage["sha256"]:
        raise Blocked("altered stage receipt")
    return checked_json(raw)


def steward_checkpoint_fresh(
    root: Path, cycle: str, now: datetime | None = None
) -> bool:
    """Bound cached positive evidence by the adopted 90-second age limit."""
    state = checked_json(read_regular(root / "camp-ops" / cycle / "state.json"))
    if state.get("cycle") != cycle:
        raise Blocked("controller cycle mismatch")
    receipt = stage_json(root, cycle, state, "steward")
    instant = now or datetime.now(UTC)
    age = receipt["collector_age_seconds"]
    stage = state["stages"]["steward"]
    started = datetime.fromisoformat(stage["started"])
    generated = datetime.fromisoformat(receipt["generated"])
    finished = datetime.fromisoformat(stage["finished"])
    # The age sample occurs after the controller's durable stage start
    # and before the utility emits generated. Counting from the earlier
    # start overestimates age, including any BUSY retry or query delay.
    if not started <= generated <= finished <= instant:
        return False
    elapsed = (instant - started).total_seconds()
    return (
        receipt["caught_up"] is True
        and receipt["collector_fresh"] is True
        and receipt["anchor_count_match"] is True
        and receipt["version_discrepancies"] == 0
        and type(age) in (int, float)
        and age >= 0
        # Conservative allowance for the adopted timestamp/age rounding.
        and age + elapsed + 1 <= 90
    )


def matrix_signatures(matrix: Json) -> Json:
    """Recompute the adopted per-cell attribution signatures, not just counts."""

    def stable(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                k: stable(v)
                for k, v in value.items()
                if k not in ("observed", "recorded")
            }
        if isinstance(value, list):
            return [stable(v) for v in value]
        return value

    return {
        column["id"]: {
            name: digest(
                json.dumps(
                    stable(
                        {
                            k: cell[k]
                            for k in ("state", "note", "receipts", "exact_subject")
                        }
                    ),
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode()
            )
            for name, cell in column["cells"].items()
        }
        for column in matrix["columns"]
    }


def verify_final(root: Path, state: Json, cycle: str, target: int) -> dict[str, str]:
    """Verify exact controller state and required stage-output bytes."""
    directory = root / "camp-ops" / cycle
    raw = read_regular(directory / "state.json")
    if checked_json(raw) != state:
        raise Blocked("controller status changed during readback")
    final = state.get("final", {})
    if (
        state.get("cycle") != cycle
        or state.get("status") != "CYCLE_REVIEW_MINIMUM_MET"
        or state.get("active_batch")
        or type(final.get("reviewed")) is not int
        or final["reviewed"] < target
        or final["reviewed"] != len(state.get("reviews", []))
        or final.get("programme_certified") is not False
        or final.get("missing_observed_pending_bodies") != 0
        or not state.get("heartbeat_publisher")
    ):
        raise Blocked("accelerated cycle not qualified")
    for name in REQUIRED:
        stage = state.get("stages", {}).get(name, {})
        filename = stage.get("output")
        if (
            stage.get("status") != "COMPLETE"
            or not isinstance(filename, str)
            or Path(filename).name != filename
            or digest(read_regular(directory / filename)) != stage.get("sha256")
        ):
            raise Blocked(f"missing or altered stage receipt: {name}")
    matrix_raw = read_regular(root / "matrix.json")
    matrix = checked_json(matrix_raw)
    matrix_stage = state["stages"]["matrix"]
    summary_raw = read_regular(directory / matrix_stage["output"])
    summary = checked_json(summary_raw)
    if (
        digest(summary_raw) != matrix_stage["sha256"]
        or matrix.get("generated") != final.get("matrix_generated")
        or summary.get("generated") != matrix.get("generated")
        or summary.get("matrix_cells") != 696
        or summary.get("original_ten_certified") is not False
        or summary.get("programme_release_authority") != "NONE_MATRIX_ONLY"
        or matrix_summary_counts(matrix) != final.get("matrix_counts")
        or matrix_signatures(matrix) != matrix.get("signatures")
        or summary.get("counts") != final.get("matrix_counts")
    ):
        raise Blocked("authoritative matrix readback mismatch")
    if (
        read_regular(directory / "state.json") != raw
        or read_regular(root / "matrix.json") != matrix_raw
    ):
        raise Blocked(
            "controller state or raw matrix changed during stage verification"
        )
    return {"controller_state_sha256": digest(raw), "matrix_sha256": digest(matrix_raw)}


def publication_request(prepared: Json, cycle: str) -> str:
    """Construct only source-safe publication data; external gateway posts."""
    trackers = prepared.get("public_trackers")
    if not isinstance(trackers, list) or not (
        len(ORIGINAL_TRACKERS) <= len(trackers) <= len(PUBLIC_TRACKERS)
    ):
        raise Blocked("public coverage summary absent")
    counts = {}
    for row in trackers:
        tracker = row.get("tracker")
        if (
            tracker not in PUBLIC_TRACKERS
            or tracker in counts
            or row.get("coverage") != "BOUNDED_COMPLETE"
            or type(row.get("count")) is not int
            or row["count"] < 0
            or type(row.get("pending_count")) is not int
            or row["pending_count"] < 0
        ):
            raise Blocked("public coverage summary invalid")
        counts[tracker] = (row["count"], row["pending_count"])
    # Trackers roll to successors (config/trackers.json). The original tracker of
    # each lineage stays mandatory; a successor is reported when present.
    if not set(ORIGINAL_TRACKERS) <= set(counts):
        raise Blocked("public coverage summary invalid")
    census = ", ".join(
        f"#{k} {counts[k][0]} observed / {counts[k][1]} pending"
        for k in PUBLIC_TRACKERS
        if k in counts
    )
    return (
        f"CAMP WHALE | UTC cycle {cycle}\n"
        f"1. Item: CAMP reconciliation; bounded public census {census}.\n"
        "2. Role: existing CAMP coordinator and adopted controller; no new assignments.\n"
        "3. Custody: supervisor requires verified cutover; no further writer or ACK inferred.\n"
        "4. Current receipt: preparation and dedup observed; heartbeat readback still required.\n"
        f"5. Exact scope: current UTC cycle {cycle}; queue/base and STEWARD freshness separately verified.\n"
        "6. Blocker: authorized publication/readback, then actual source-specific review and acceptance evidence.\n"
        "7. Responsible party: existing authorized publisher and sole disposition coordinator.\n"
        "8. Next: fresh dedup, publish once, verify receipt, advance/ingest, reconcile exact offers.\n"
        "9. Revisit: actual terminal receipts or precise blocker; preserve HOLDs, confidentiality, "
        "original-ten precedence and TEST-02 NOT_READY. No programme closure."
    )


class Supervisor:
    def __init__(
        self,
        command: Command,
        journal: Journal,
        root: Path,
        *,
        target: int = 40,
        batch100: bool = False,
        now: Callable[[], str] = cycle_now,
        freshness: Callable[[Path, str], bool] = steward_checkpoint_fresh,
    ):
        if (
            type(target) is not int
            or (
                batch100
                and (not LOGICAL_TARGET <= target <= 10000 or target % BATCH100)
            )
            or (not batch100 and (not 10 <= target <= 100 or target % 10))
        ):
            raise ValueError("target incompatible with selected throughput profile")
        self.batch100 = batch100
        self.command = command
        self.journal = journal
        self.root = root
        self.target = target
        self.now = now
        self.freshness = freshness

    def tick(self) -> Json:
        cycle = self.now()
        started = time.monotonic()
        result: Json = {
            "cycle": cycle,
            "target": self.target,
            "transaction_limit": BATCH100 if self.batch100 else LEGACY_BATCH,
            "throughput_profile": "batch100" if self.batch100 else "legacy",
            "programme_certified": False,
        }
        try:
            result.update(self.advance(cycle))
        except StopRequested:
            result.update(status="INTERRUPTED")
        except NotAdopted:
            result.update(status="NOT_ADOPTED")
        except (
            Blocked,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            sqlite3.Error,
        ) as exc:
            # Do not put arbitrary source/provider error text in the receipt.
            result.update(status="PARTIAL", error_type=type(exc).__name__)
            if isinstance(exc, Blocked):
                result["blocker"] = str(exc)
        result.update(at=utc(), wall_seconds=time.monotonic() - started)
        self.journal.latest(result)
        return result

    def advance(self, cycle: str) -> Json:
        def call(*args: str) -> Json:
            for attempt in range(2):
                if STOP.is_set():
                    raise StopRequested("supervisor stop requested")
                if self.now() != cycle:
                    raise Blocked("hour changed; resume without old-hour publication")
                if args[0] == "batch" and not self.freshness(self.root, cycle):
                    raise Blocked(
                        "STEWARD evidence aged before semantic offer; refresh on next tick"
                    )
                try:
                    return self.command(cycle, args)
                except Busy:
                    if attempt:
                        raise
                    STOP.wait(2)
            raise Blocked("controller contention")

        state = call("status")
        if state.get("cycle") != cycle:
            raise Blocked("controller cycle mismatch")
        if not state.get("heartbeat_publisher"):
            prepared = call("prepare")
            if (
                prepared.get("cycle") != cycle
                or prepared.get("scan_complete") is not True
            ):
                raise Blocked("current source scan incomplete")
            dedup = call("dedup")
            ids = dedup["heartbeat_ids"]
            marker = "CAMP WHALE | UTC cycle " + cycle
            if dedup.get("cycle") != cycle or dedup.get("marker") != marker:
                raise Blocked("dedup marker mismatch")
            if self.now() != cycle:
                raise Blocked("hour changed; resume without old-hour publication")
            if ids == [] and dedup.get("publish_permitted") is True:
                return {
                    "status": "WAIT_PUBLICATION",
                    "marker": marker,
                    "publication_body": publication_request(prepared, cycle),
                }
            if (
                not isinstance(ids, list)
                or len(ids) != 1
                or type(ids[0]) is not int
                or ids[0] <= 0
                or dedup.get("publish_permitted") is not False
            ):
                raise Blocked("unique heartbeat not established")
            receipt = call("receipt", str(ids[0]))
            if receipt.get("cycle") != cycle or receipt.get("receipt") != ids[0]:
                raise Blocked("heartbeat receipt mismatch")

        def reconciled(advanced: Json) -> bool:
            steward = advanced["steward"]
            return (
                advanced.get("cycle") == cycle
                and steward.get("caught_up") is True
                and steward.get("collector_fresh") is True
                and steward.get("version_discrepancies") == 0
            )

        advanced = call("advance")
        if not reconciled(advanced) or not self.freshness(self.root, cycle):
            # The adopted finalize forces a fresh STEWARD scan even when
            # advance cached a stale but successful collector response.
            # Never treat this recovery finalization as target achievement.
            call("finalize")
            advanced = call("advance")
            if not reconciled(advanced) or not self.freshness(self.root, cycle):
                raise Blocked("STEWARD not reconciled after bounded refresh")
        for lane in ("ingest-public", "ingest-restricted"):
            for _ in range(3):
                ingestion = call(lane, "--limit", "20")
                remaining = ingestion.get("remaining_observed")
                if type(remaining) is not int or remaining < 0:
                    raise Blocked("invalid ingestion receipt")
                if remaining == 0:
                    break
            else:
                return {"status": "PARTIAL_INGESTION"}

        old = call("resume")
        if old.get("current_cycle") != cycle:
            raise Blocked("resume cycle mismatch")
        if any(
            x.get("cycle") != cycle and x.get("active_batch")
            for x in old["incomplete_cycles"]
        ) or prior_active_offer(self.root, cycle):
            return {"status": "WAIT_PRIOR_OFFER_RECONCILIATION"}
        state = call("status")
        if state.get("cycle") != cycle:
            raise Blocked("controller cycle mismatch")
        reviewed = (
            verified_reviewed_count(self.root, state)
            if self.batch100
            else reviewed_count(state, False)
        )
        if state.get("active_batch"):
            return {"status": "WAIT_SEMANTIC", "reviewed": reviewed}

        if reviewed >= self.target:
            final = call("finalize")
            if final.get("status") != "CYCLE_REVIEW_MINIMUM_MET":
                return {"status": "WAIT_FINAL_RECONCILIATION", "reviewed": reviewed}
            state = call("status")
            if state.get("final") != {k: v for k, v in final.items() if k != "status"}:
                raise Blocked("finalization response differs from durable state")
            return {
                "status": "TARGET_MET",
                "reviewed": reviewed,
                **verify_final(self.root, state, cycle, self.target),
            }

        # Prioritize actionable public exceptions, then the canonical original ten.
        # Restricted offers remain local to their authorized lane; no body is returned here.
        selections: list[tuple[str, ...]] = [
            ("batch", "--operational", "--limit", "10")
        ]
        selections += [
            ("batch", "--scope", scope, "--limit", "10")
            + (("--restricted",) if scope == "V7-INT" else ())
            for scope in ORIGINAL
        ]
        if self.batch100:
            selections = batch100_selections()
        for selection in selections:
            offer = call(*selection)
            rows = offer["rows"]
            if not isinstance(rows, list) or len(rows) > (
                BATCH100 if self.batch100 else LEGACY_BATCH
            ):
                raise Blocked("invalid offer")
            if rows:
                after = call("status")
                if not after.get("active_batch"):
                    raise Blocked("offer not durably recorded")
                return {
                    "status": "WAIT_SEMANTIC",
                    "reviewed": reviewed,
                    "offered": len(rows),
                    "restricted": selection[-1] == "--restricted",
                }
        if self.batch100:
            final = call("finalize")
            after = call("status")
            if (
                after.get("cycle") == cycle
                and not after.get("active_batch")
                and verified_reviewed_count(self.root, after) == reviewed
                and after.get("final")
                == {k: v for k, v in final.items() if k != "status"}
                and final.get("history_remaining") == 0
                and final.get("reviewed") == reviewed
                and final.get("programme_certified") is False
            ):
                # Exhaustion does not grant a controller minimum or programme qualification.
                return {
                    "status": "BACKLOG_EXHAUSTED_BELOW_TARGET",
                    "reviewed": reviewed,
                    "controller_status": final.get("status"),
                    "target_met": False,
                }
        return {"status": "WAIT_SCOPE_RECONCILIATION", "reviewed": reviewed}


def _default_gh_executable() -> str:
    override = os.environ.get("DUTCHBAY_GH_EXECUTABLE", "").strip()
    if override:
        return override
    search_path = os.pathsep.join(
        p
        for p in (
            os.environ.get("PATH", ""),
            os.defpath,
            "/opt/homebrew/bin",
            "/usr/local/bin",
        )
        if p
    )
    return shutil.which("gh", path=search_path) or "gh"


def queue_snapshot() -> Json:
    """Read-only observations, never merge eligibility or acceptance."""
    repos: Json = {}
    gh_bin = _default_gh_executable()
    for repo in ("arunakulat/dutchbay-epc-model", "arunakulat/DutchBay_RAG"):

        def main_ref(repository: str) -> str:
            code, raw = run_process(
                [
                    gh_bin,
                    "api",
                    "--method",
                    "GET",
                    f"repos/{repository}/git/ref/heads/main",
                ],
                30,
            )
            if code:
                raise Blocked("main read failed")
            value = checked_json(raw)["object"]["sha"]
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
                raise Blocked("invalid main identity")
            return value

        before = main_ref(repo)
        code, raw = run_process(
            [
                gh_bin,
                "pr",
                "list",
                "-R",
                repo,
                "--state",
                "open",
                "--limit",
                "100",
                "--json",
                "number,isDraft,headRefOid,baseRefOid,mergeStateStatus,statusCheckRollup",
            ],
            30,
        )
        if code:
            raise Blocked("queue read failed")
        rows = strict_json(raw)
        if not isinstance(rows, list) or len(rows) >= 100:
            raise Blocked("queue census incomplete")
        if main_ref(repo) != before:
            raise Blocked("queue base changed during observation")
        repos[repo] = {"main": before, "prs": rows}
    return repos


def health(root: Path, now: datetime | None = None) -> Json:
    """Read-only freshness observation for an external watchdog."""
    instant = now or datetime.now(UTC)
    cycle = instant.strftime("%Y-%m-%dT%HZ")
    try:
        latest = checked_json(read_regular(root / "supervisor/latest.json"))
        elapsed = (instant - datetime.fromisoformat(latest["at"])).total_seconds()
        if latest["cycle"] != cycle or elapsed < 0:
            raise Blocked("no fresh current-cycle observation")
        if latest["status"] == "TARGET_MET":
            state = checked_json(read_regular(root / "camp-ops" / cycle / "state.json"))
            if latest.get("throughput_profile") == "batch100":
                if verified_reviewed_count(root, state) < latest["target"]:
                    raise Blocked("logical target not persisted")
            observed = verify_final(root, state, cycle, latest["target"])
            if any(latest.get(k) != v for k, v in observed.items()):
                raise Blocked("terminal checkpoint drift")
            return {
                "status": "TARGET_MET_OBSERVED",
                "cycle": cycle,
                "age_seconds": elapsed,
                "programme_certified": False,
            }
        if elapsed > 300:
            raise Blocked("no recent tick")
        return {
            "status": "INCOMPLETE",
            "cycle": cycle,
            "age_seconds": elapsed,
            "last_stage": latest["status"],
            "programme_certified": False,
        }
    except (Blocked, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return {
            "status": "STALE_OR_UNVERIFIED",
            "cycle": cycle,
            "programme_certified": False,
        }


def run_cli(
    *,
    health_only: bool,
    cutover_sha256: str | None,
    target: int,
    loop: bool,
    batch100: bool = False,
) -> int:
    if health_only:
        observation = health(ROOT)
        print(json.dumps(observation), flush=True)
        return 1 if observation["status"] == "STALE_OR_UNVERIFIED" else 0
    if not cutover_sha256:
        return 78
    os.umask(0o077)
    STOP.clear()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _sig, _frame: STOP.set())
    try:
        venv = Path.home() / "Downloads/Dutchbay_EPC_Model/.venv"
        if (
            Path(sys.prefix).resolve() != venv.resolve()
            or Path(sys.executable).resolve() != (venv / "bin/python").resolve()
        ):
            raise NotAdopted("governed interpreter required")
        subject = digest(Path(__file__).read_bytes())
        binding = (
            binding_from_cutover(ROOT, cutover_sha256, subject, target)
            if batch100
            else None
        )
        if not binding:
            verify_cutover(ROOT, cutover_sha256, subject)
        private_dir(ROOT)
        directory = ROOT / "supervisor"
        journal = Journal(directory)
        fd = os.open(
            directory / "supervisor.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 75
            supervisor = Supervisor(
                AdoptedController(ROOT, journal, binding),
                journal,
                ROOT,
                target=target,
                batch100=batch100,
            )
            queue_cycle = ""
            completed_cycle = ""
            while not STOP.is_set():
                if binding:
                    if digest(Path(__file__).read_bytes()) != binding.supervisor_sha256:
                        raise NotAdopted("supervisor source drift")
                    binding.verify(ROOT)
                else:
                    verify_cutover(
                        ROOT, cutover_sha256, digest(Path(__file__).read_bytes())
                    )
                cycle = cycle_now()
                if completed_cycle == cycle:
                    STOP.wait(30)
                    continue
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = (
                        pool.submit(queue_snapshot) if queue_cycle != cycle else None
                    )
                    result = supervisor.tick()
                    if future:
                        try:
                            journal.write("queue", cycle, {"repos": future.result()})
                            queue_cycle = cycle
                        except (
                            Blocked,
                            OSError,
                            ValueError,
                            KeyError,
                            TypeError,
                            sqlite3.Error,
                        ):
                            journal.write("queue", cycle, {"status": "PARTIAL"})
                print(json.dumps(result), flush=True)
                if STOP.is_set() or result["status"] == "INTERRUPTED":
                    return 130
                if result["status"] == "NOT_ADOPTED":
                    return 78
                if not loop:
                    return 0 if result["status"] == "TARGET_MET" else 1
                if result["status"] == "TARGET_MET":
                    completed_cycle = result["cycle"]
                STOP.wait(30)
            return 130
    except (Blocked, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return 78


# Operational CLI conforms to CLI-01/CST-01. No logging or run-dir artifacts
# are needed; use the existing private journal for durable receipts.
ConfigStore.instance().store(
    name="camp_ops_supervisor",
    node={
        "defaults": [
            "_self_",
            {"override hydra/job_logging": "disabled"},
            {"override hydra/hydra_logging": "disabled"},
        ],
        "health_only": False,
        "cutover_sha256": None,
        "target": 40,
        "batch100": False,
        "loop": False,
        "hydra": {"run": {"dir": "."}, "output_subdir": None, "job": {"chdir": False}},
    },
)


@hydra.main(version_base="1.3", config_path=None, config_name="camp_ops_supervisor")
def main(cfg: DictConfig) -> None:
    raw = OmegaConf.to_container(cfg, resolve=True)
    if not isinstance(raw, dict):
        raise SystemExit(78)
    health_only, cutover, target, loop = (
        raw.get("health_only"),
        raw.get("cutover_sha256"),
        raw.get("target"),
        raw.get("loop"),
    )
    batch100 = raw.get("batch100")
    if (
        type(batch100) is not bool
        or type(health_only) is not bool
        or type(loop) is not bool
        or type(target) is not int
        or (batch100 and (not LOGICAL_TARGET <= target <= 10000 or target % BATCH100))
        or (not batch100 and (not 10 <= target <= 100 or target % 10))
        or (cutover is not None and not isinstance(cutover, str))
    ):
        raise SystemExit(78)
    raise SystemExit(
        run_cli(
            health_only=health_only,
            cutover_sha256=cutover,
            target=target,
            loop=loop,
            batch100=batch100,
        )
    )


if __name__ == "__main__":
    main()
