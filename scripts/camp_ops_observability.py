"""Read-only CAMP-OPS observability, linkage, REG-02 shadow and cutover preflight (#2343).

This module implements the remaining unprivileged, non-mutating operational
verification helpers documented in ``docs/governance/camp_ops_supervisor.md``:

1. Operational resolution and acceptance evidence linkage verification against
   controller stage receipts and the 58-column / 696-cell matrix.
2. Read-only SQLite FTS5 ``REG-02`` shadow differential verification.
3. Deterministic per-phase latency/contention metrics and hysteresis-bounded
   adaptive rate recommendations (read-only; never mutates supervisor config).
4. Read-only cutover preflight verification without installing launchd agents
   or timers.

No controller state, source/disposition/acceptance database, publication
channel, or merge/release authority is mutated here. Every summary explicitly
preserves ``original_ten_certified: False``,
``programme_release_authority: "NONE_MATRIX_ONLY"``, and
``test_02_status: "NOT_READY"``.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import stat
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from scripts.camp_ops_supervisor import (
    ENTRY_SHA,
    Blocked,
    Json,
    NotAdopted,
    checked_json,
    digest,
    matrix_signatures,
    matrix_summary_counts,
    read_regular,
    verify_cutover,
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CYCLE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}Z$")
_LINKAGE_KINDS = frozenset({"operational_resolution", "acceptance"})

MIN_TARGET = 10
MAX_TARGET = 100
TARGET_STEP = 10
MIN_POLL_SECONDS = 30
MAX_POLL_SECONDS = 300


def _check_cycle(cycle: str) -> None:
    if not isinstance(cycle, str) or not _CYCLE.fullmatch(cycle):
        raise Blocked("invalid UTC cycle identifier")


def _check_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise Blocked(f"invalid 64-hex digest for {label}")
    return value


def _check_private_dir_readonly(path: Path) -> None:
    """Verify an existing directory is private (0700), owned by UID, not a symlink."""
    try:
        lst = os.lstat(path)
    except OSError as exc:
        raise Blocked(f"private directory missing or unreadable: {path.name}") from exc
    if (
        stat.S_ISLNK(lst.st_mode)
        or not stat.S_ISDIR(lst.st_mode)
        or lst.st_uid != os.getuid()
        or lst.st_mode & 0o077
    ):
        raise Blocked(f"unsafe private directory: {path.name}")


def _percentile(sorted_values: Sequence[float], quantile: float) -> float:
    """Deterministic linear-interpolated percentile on non-empty finite values."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = quantile * (len(sorted_values) - 1)
    low = int(math.floor(pos))
    high = int(math.ceil(pos))
    if low == high:
        return float(sorted_values[low])
    weight = pos - low
    return float(sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight)


def verify_acceptance_linkage(
    root: Path,
    cycle: str,
    *,
    linkage_records: Sequence[Mapping[str, Any]],
) -> Json:
    """Verify operational resolution and acceptance evidence linkage (read-only).

    Every supplied linkage record must bind cleanly to:
    - a verified ``COMPLETE`` controller ``acceptance`` stage receipt for ``cycle``,
    - a valid ``(column_id, control)`` cell in the 58-column / 696-cell matrix
      whose per-cell signatures and counts match ``matrix.json``,
    - a matching receipt entry on that cell (and matching SHA-256 bytes if an
      ``evidence_path`` relative to ``root`` is provided).
    """
    _check_cycle(cycle)
    if not isinstance(linkage_records, Sequence) or isinstance(
        linkage_records, (str, bytes)
    ):
        raise Blocked("linkage_records must be a sequence")
    if not linkage_records:
        raise Blocked("at least one linkage record is required")

    cycle_dir = root / "camp-ops" / cycle
    state_raw = read_regular(cycle_dir / "state.json")
    state = checked_json(state_raw)
    if state.get("cycle") != cycle:
        raise Blocked("controller state cycle mismatch")

    acc_stage = state.get("stages", {}).get("acceptance")
    if not isinstance(acc_stage, dict):
        raise Blocked("acceptance stage receipt missing")
    acc_filename = acc_stage.get("output")
    if (
        acc_stage.get("status") != "COMPLETE"
        or not isinstance(acc_filename, str)
        or Path(acc_filename).name != acc_filename
    ):
        raise Blocked("acceptance stage receipt invalid or incomplete")
    acc_raw = read_regular(cycle_dir / acc_filename)
    acc_sha = digest(acc_raw)
    if acc_sha != acc_stage.get("sha256"):
        raise Blocked("acceptance stage receipt digest mismatch")
    acc_doc = checked_json(acc_raw)

    stage_linked_ids = acc_doc.get("linked_receipt_ids")
    if not isinstance(stage_linked_ids, list) or not all(
        isinstance(x, str) and x.strip() for x in stage_linked_ids
    ):
        raise Blocked("acceptance stage receipt lacks linked_receipt_ids list")
    stage_id_set = set(stage_linked_ids)

    matrix_raw = read_regular(root / "matrix.json")
    matrix = checked_json(matrix_raw)
    # Revalidate authoritative matrix shape, counts, signatures and non-certification.
    matrix_summary_counts(matrix)
    if matrix_signatures(matrix) != matrix.get("signatures"):
        raise Blocked("matrix per-cell signatures mismatch")

    columns_by_id: dict[str, Json] = {col["id"]: col for col in matrix["columns"]}
    seen_keys: set[tuple[str, str, str]] = set()
    by_kind: dict[str, int] = {"operational_resolution": 0, "acceptance": 0}

    for rec in linkage_records:
        if not isinstance(rec, Mapping):
            raise Blocked("linkage record must be a mapping")
        col_id = rec.get("column_id")
        control = rec.get("control")
        receipt_id = rec.get("receipt_id")
        kind = rec.get("kind")
        ev_sha = _check_hex64(rec.get("evidence_sha256"), "evidence_sha256")
        if (
            not isinstance(col_id, str)
            or col_id not in columns_by_id
            or not isinstance(control, str)
            or control not in columns_by_id[col_id]["cells"]
            or not isinstance(receipt_id, str)
            or not receipt_id.strip()
            or kind not in _LINKAGE_KINDS
        ):
            raise Blocked("invalid linkage record coordinates or kind")

        key = (col_id, control, receipt_id)
        if key in seen_keys:
            raise Blocked(f"duplicate linkage record: {key!r}")
        seen_keys.add(key)

        if receipt_id not in stage_id_set:
            raise Blocked(
                f"receipt {receipt_id!r} absent from verified acceptance stage receipt"
            )

        cell_receipts = columns_by_id[col_id]["cells"][control].get("receipts")
        if not isinstance(cell_receipts, list):
            raise Blocked(f"matrix cell receipts malformed for {col_id}/{control}")
        matched = [
            item
            for item in cell_receipts
            if isinstance(item, dict) and item.get("id") == receipt_id
        ]
        if len(matched) != 1:
            raise Blocked(
                f"receipt {receipt_id!r} not uniquely linked in matrix cell {col_id}/{control}"
            )
        if matched[0].get("sha256") != ev_sha:
            raise Blocked(
                f"evidence digest mismatch for receipt {receipt_id!r} in {col_id}/{control}"
            )

        ev_path = rec.get("evidence_path")
        if ev_path is not None:
            if (
                not isinstance(ev_path, str)
                or not ev_path
                or Path(ev_path).is_absolute()
                or ".." in Path(ev_path).parts
            ):
                raise Blocked("evidence_path must be a safe relative path under root")
            candidate = (root / ev_path).resolve()
            if not candidate.is_relative_to(root.resolve()):
                raise Blocked("evidence_path escapes root")
            if digest(read_regular(candidate)) != ev_sha:
                raise Blocked(f"evidence file bytes mismatch for receipt {receipt_id!r}")

        by_kind[str(kind)] += 1

    return {
        "schema": "camp.ops.acceptance-linkage.v1",
        "cycle": cycle,
        "verified_count": len(seen_keys),
        "by_kind": by_kind,
        "controller_state_sha256": digest(state_raw),
        "acceptance_stage_sha256": acc_sha,
        "matrix_sha256": digest(matrix_raw),
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }


def verify_reg02_shadow(
    sqlite_path: Path,
    *,
    expected_records: Mapping[str, str],
    table_name: str = "reg02_shadow",
    sample_query: str | None = None,
) -> Json:
    """Verify a read-only SQLite FTS5 REG-02 shadow index against expected digests.

    Opens the database strictly in read-only mode (``mode=ro``) after verifying
    the path is a regular, UID-owned file with no symlink traversal. Fails
    closed on missing/extra rows, digest drift, duplicate IDs, or non-FTS5
    table definitions.
    """
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise Blocked("unsafe REG-02 shadow table identifier")
    if not isinstance(expected_records, Mapping) or not expected_records:
        raise Blocked("expected_records must be a non-empty mapping")

    validated_expected: dict[str, str] = {}
    for rec_id, expected_sha in expected_records.items():
        if not isinstance(rec_id, str) or not rec_id.strip():
            raise Blocked("invalid expected REG-02 record_id")
        validated_expected[rec_id] = _check_hex64(expected_sha, f"record {rec_id}")

    # Verify regular file + no symlink + UID ownership before SQLite opens it.
    db_bytes = read_regular(sqlite_path)
    db_sha = digest(db_bytes)

    uri = f"file:{quote(str(sqlite_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute(
            "SELECT type, sql FROM sqlite_master WHERE name = ?",
            (table_name,),
        ).fetchone()
        if row is None or not isinstance(row[1], str) or "USING FTS5" not in row[1].upper():
            raise Blocked(f"table {table_name!r} is missing or not an FTS5 virtual table")

        rows = conn.execute(
            f"SELECT record_id, content FROM {table_name}"  # noqa: S608 - identifier regex-validated
        ).fetchall()

        observed: dict[str, str] = {}
        for rec_id, content in rows:
            if not isinstance(rec_id, str) or not isinstance(content, str):
                raise Blocked("REG-02 shadow row has non-string record_id or content")
            if rec_id in observed:
                raise Blocked(f"duplicate record_id in REG-02 shadow: {rec_id!r}")
            observed[rec_id] = digest(content.encode("utf-8"))

        missing = sorted(set(validated_expected) - set(observed))
        extra = sorted(set(observed) - set(validated_expected))
        mismatched = sorted(
            rec_id
            for rec_id in set(validated_expected) & set(observed)
            if observed[rec_id] != validated_expected[rec_id]
        )
        if missing or extra or mismatched:
            raise Blocked(
                "REG-02 shadow drift detected: "
                f"missing={len(missing)}, extra={len(extra)}, mismatched={len(mismatched)}"
            )

        sample_hits: int | None = None
        if sample_query is not None:
            if not isinstance(sample_query, str) or not sample_query.strip():
                raise Blocked("sample_query must be a non-empty string")
            hit_row = conn.execute(
                f"SELECT COUNT(*) FROM {table_name} WHERE {table_name} MATCH ?",  # noqa: S608
                (sample_query,),
            ).fetchone()
            sample_hits = int(hit_row[0]) if hit_row is not None else 0
    finally:
        conn.close()

    return {
        "schema": "camp.ops.reg02-shadow-verify.v1",
        "table": table_name,
        "sqlite_sha256": db_sha,
        "verified_count": len(observed),
        "missing_ids": [],
        "extra_ids": [],
        "digest_mismatches": [],
        "fts5_verified": True,
        "sample_query_hits": sample_hits,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }


def compute_phase_metrics(
    journal_dir: Path,
    *,
    cycle: str,
    steward_age_seconds: float | None = None,
) -> Json:
    """Compute deterministic per-command latency and contention metrics for a cycle.

    Reads immutable ``<cycle>-*-intent.json`` and ``<cycle>-*-terminal.json``
    supervisor journal receipts via ``read_regular``. Fails closed on malformed
    or unsafe receipt files.
    """
    _check_cycle(cycle)
    _check_private_dir_readonly(journal_dir)
    if steward_age_seconds is not None and (
        type(steward_age_seconds) not in (int, float)
        or not math.isfinite(steward_age_seconds)
        or steward_age_seconds < 0
    ):
        raise Blocked("steward_age_seconds must be a non-negative finite number")

    intents: dict[str, str] = {}
    terminals: dict[str, Json] = {}

    for path in sorted(journal_dir.glob(f"{cycle}-*.json")):
        rec = checked_json(read_regular(path))
        if rec.get("schema") != "camp.supervisor.receipt.v1" or rec.get("cycle") != cycle:
            raise Blocked(f"unexpected journal receipt schema or cycle: {path.name}")
        kind = rec.get("kind")
        if kind == "intent":
            attempt = rec.get("attempt")
            command = rec.get("command")
            if not isinstance(attempt, str) or not isinstance(command, str):
                raise Blocked(f"malformed intent receipt: {path.name}")
            if attempt in intents:
                raise Blocked(f"duplicate intent attempt: {attempt}")
            intents[attempt] = command
        elif kind == "terminal":
            attempt = rec.get("attempt")
            seconds = rec.get("seconds")
            if (
                not isinstance(attempt, str)
                or not isinstance(seconds, (int, float))
                or isinstance(seconds, bool)
                or not math.isfinite(seconds)
                or seconds < 0
            ):
                raise Blocked(f"malformed terminal receipt: {path.name}")
            if attempt in terminals:
                raise Blocked(f"duplicate terminal attempt: {attempt}")
            terminals[attempt] = rec

    by_command: dict[str, list[Json]] = defaultdict(list)
    orphan_intents = 0
    for attempt, command in intents.items():
        term = terminals.get(attempt)
        if term is None:
            orphan_intents += 1
            continue
        by_command[command].append(term)

    orphan_terminals = len(set(terminals) - set(intents))
    if orphan_terminals:
        raise Blocked("terminal receipt without matching intent receipt")

    phases: dict[str, Json] = {}
    total_attempts = 0
    total_busy = 0
    total_interrupted = 0
    total_failed = 0
    all_durations: list[float] = []

    for command in sorted(by_command):
        entries = by_command[command]
        durations = sorted(float(e["seconds"]) for e in entries)
        all_durations.extend(durations)
        succeeded = sum(1 for e in entries if e.get("exit") == 0)
        busy = sum(1 for e in entries if e.get("exit") == 75)
        interrupted = sum(
            1 for e in entries if e.get("status") == "INTERRUPTED" or e.get("exit") is None
        )
        failed = len(entries) - succeeded - busy - interrupted
        total_attempts += len(entries)
        total_busy += busy
        total_interrupted += interrupted
        total_failed += failed
        phases[command] = {
            "attempts": len(entries),
            "succeeded": succeeded,
            "busy_retries": busy,
            "interrupted": interrupted,
            "failed": failed,
            "p50_seconds": round(_percentile(durations, 0.50), 4),
            "p95_seconds": round(_percentile(durations, 0.95), 4),
            "max_seconds": round(max(durations), 4),
        }

    headroom = (
        round(90.0 - float(steward_age_seconds), 4)
        if steward_age_seconds is not None
        else None
    )
    return {
        "schema": "camp.ops.phase-metrics.v1",
        "cycle": cycle,
        "total_attempts": total_attempts,
        "orphan_intents": orphan_intents,
        "busy_rate": round(total_busy / total_attempts, 4) if total_attempts else 0.0,
        "interruption_rate": (
            round(total_interrupted / total_attempts, 4) if total_attempts else 0.0
        ),
        "failure_rate": (
            round(total_failed / total_attempts, 4) if total_attempts else 0.0
        ),
        "max_stage_seconds": round(max(all_durations), 4) if all_durations else 0.0,
        "steward_headroom_seconds": headroom,
        "phases": phases,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }


def select_adaptive_rate(
    metrics: Mapping[str, Any],
    *,
    current_target: int,
    current_poll_seconds: int,
) -> Json:
    """Compute a deterministic, hysteresis-bounded rate/poll recommendation.

    Pure read-only calculation: never writes configuration or alters a running
    supervisor. Target is strictly clamped to multiples of 10 in ``[10, 100]``
    and poll interval to ``[30, 300]`` seconds.
    """
    if (
        type(current_target) is not int
        or not MIN_TARGET <= current_target <= MAX_TARGET
        or current_target % TARGET_STEP
    ):
        raise ValueError("current_target must be a multiple of 10 in [10, 100]")
    if (
        type(current_poll_seconds) is not int
        or not MIN_POLL_SECONDS <= current_poll_seconds <= MAX_POLL_SECONDS
    ):
        raise ValueError("current_poll_seconds must be an integer in [30, 300]")
    if metrics.get("schema") != "camp.ops.phase-metrics.v1":
        raise Blocked("unsupported phase metrics schema")

    total_attempts = int(metrics["total_attempts"])
    orphan_intents = int(metrics["orphan_intents"])
    busy_rate = float(metrics["busy_rate"])
    interruption_rate = float(metrics["interruption_rate"])
    failure_rate = float(metrics["failure_rate"])
    max_stage_seconds = float(metrics["max_stage_seconds"])
    headroom = metrics.get("steward_headroom_seconds")

    down_reasons: list[str] = []
    if busy_rate >= 0.20:
        down_reasons.append(f"busy_rate={busy_rate:.4f} >= 0.20")
    if interruption_rate >= 0.15:
        down_reasons.append(f"interruption_rate={interruption_rate:.4f} >= 0.15")
    if failure_rate > 0.0:
        down_reasons.append(f"failure_rate={failure_rate:.4f} > 0")
    if orphan_intents > 0:
        down_reasons.append(f"orphan_intents={orphan_intents} > 0")
    if headroom is not None and float(headroom) < 15.0:
        down_reasons.append(f"steward_headroom_seconds={float(headroom):.2f} < 15.0")

    if down_reasons:
        rec_target = max(MIN_TARGET, current_target - TARGET_STEP)
        rec_poll = min(MAX_POLL_SECONDS, current_poll_seconds + 30)
        direction = "scale_down"
        reasons = down_reasons
    elif (
        total_attempts >= 5
        and busy_rate == 0.0
        and interruption_rate == 0.0
        and failure_rate == 0.0
        and orphan_intents == 0
        and max_stage_seconds <= 30.0
        and (headroom is None or float(headroom) >= 45.0)
    ):
        rec_target = min(MAX_TARGET, current_target + TARGET_STEP)
        rec_poll = max(MIN_POLL_SECONDS, current_poll_seconds - 15)
        direction = "scale_up"
        reasons = ["clean cycle with low latency and sufficient STEWARD headroom"]
    else:
        rec_target = current_target
        rec_poll = current_poll_seconds
        direction = "hold"
        reasons = ["within hysteresis deadband"]

    return {
        "schema": "camp.ops.adaptive-rate.v1",
        "cycle": metrics.get("cycle"),
        "current_target": current_target,
        "current_poll_seconds": current_poll_seconds,
        "recommended_target": rec_target,
        "recommended_poll_seconds": rec_poll,
        "direction": direction,
        "reasons": reasons,
        "read_only_recommendation": True,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }


def preflight_cutover(
    root: Path,
    *,
    expected_cutover_sha256: str,
    supervisor_path: Path,
    expected_entry_sha256: str = ENTRY_SHA,
    strict: bool = True,
) -> Json:
    """Read-only cutover preflight without installing launchd or mutating state.

    Verifies directory permissions (``0700``), regular-file no-symlink custody
    for the pinned supervisor and entrypoint, and the exact
    ``camp.supervisor.cutover.v1`` cutover record. Never creates directories,
    lock files, or timers.
    """
    failures: list[str] = []
    supervisor_sha: str | None = None
    entry_sha: str | None = None

    try:
        _check_private_dir_readonly(root)
    except Blocked as exc:
        failures.append(f"root: {exc}")

    try:
        supervisor_sha = digest(read_regular(supervisor_path))
    except (Blocked, OSError) as exc:
        failures.append(f"supervisor: {exc}")

    try:
        entry_sha = digest(read_regular(root / "camp_ops_entry.py"))
        if entry_sha != expected_entry_sha256:
            failures.append("entrypoint: digest mismatch")
    except (Blocked, OSError) as exc:
        failures.append(f"entrypoint: {exc}")

    if supervisor_sha is not None:
        try:
            verify_cutover(root, expected_cutover_sha256, supervisor_sha)
        except (NotAdopted, Blocked, OSError, ValueError) as exc:
            failures.append(f"cutover: {exc}")
    else:
        failures.append("cutover: skipped due to unreadable supervisor")

    ready = not failures
    if strict and not ready:
        raise NotAdopted("; ".join(failures))

    return {
        "schema": "camp.ops.cutover-preflight.v1",
        "ready_for_human_cutover": ready,
        "failures": failures,
        "supervisor_sha256": supervisor_sha,
        "entrypoint_sha256": entry_sha,
        "expected_cutover_sha256": expected_cutover_sha256,
        "launchd_installed": False,
        "mutation_performed": False,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }
