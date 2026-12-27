"""Read-only CAMP-OPS observability, linkage, REG-02 shadow and cutover preflight (#2343).

This module implements the remaining unprivileged, non-mutating operational
verification helpers documented in ``docs/governance/camp_ops_supervisor.md``:

1. Operational resolution and acceptance evidence linkage verification against
   controller stage receipts (``acceptance`` and ``matrix``) and the 58-column
   / 696-cell matrix, binding both per-cell signed ``kind`` and cross-artifact
   cycle/generation/count custody.
2. Read-only SQLite FTS5 ``REG-02`` shadow differential verification via
   ancestor-safe ``O_NOFOLLOW`` single-read hashing and isolated in-memory
   deserialization (zero TOCTOU, zero ``-wal``/``-shm`` sidecar drift, real
   ``PRAGMA table_list`` virtual-table check, FTS5 ``integrity-check``, and
   ``MATCH`` index parity).
3. Deterministic per-phase latency/contention metrics and hysteresis-bounded
   adaptive rate recommendations (read-only; never mutates supervisor config;
   forbids scale-up when STEWARD headroom telemetry is absent).
4. Read-only cutover preflight verification pinned strictly to canonical
   ``ENTRY_SHA`` without installing launchd agents or timers.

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
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from camp_ops_supervisor import (
        ENTRY_SHA,
        Blocked,
        Json,
        NotAdopted,
        RuntimeBinding,
        binding_from_cutover,
        checked_json,
        digest,
        matrix_signatures,
        matrix_summary_counts,
        verify_cutover,
    )
else:
    from scripts.camp_ops_supervisor import (
        ENTRY_SHA,
        Blocked,
        Json,
        NotAdopted,
        RuntimeBinding,
        binding_from_cutover,
        checked_json,
        digest,
        matrix_signatures,
        matrix_summary_counts,
        verify_cutover,
    )

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CYCLE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}Z$")
_LINKAGE_KINDS = frozenset({"operational_resolution", "acceptance"})
_JOURNAL_SKIP_KINDS = frozenset({"tick", "queue"})
_FTS5_CREATE_RE = re.compile(
    r"^\s*CREATE\s+VIRTUAL\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?:[\"`\[]?[A-Za-z_][A-Za-z0-9_]*[\"`\]]?\.)?"
    r"[\"`\[]?([A-Za-z_][A-Za-z0-9_]*)[\"`\]]?\s+USING\s+fts5\s*\(",
    re.IGNORECASE,
)
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_DARWIN_ROOT_OS_LINKS = frozenset({"var", "tmp", "etc"})
_SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
_MAX_READ_BYTES = 128 * 1024 * 1024

MIN_TARGET = 10
MAX_TARGET = 100
TARGET_STEP = 10
MIN_POLL_SECONDS = (
    30  # arch01: operational supervisor poll interval lower bound (seconds)
)
MAX_POLL_SECONDS = (
    300  # arch01: operational supervisor poll interval upper bound (seconds)
)


def _check_cycle(cycle: str) -> None:
    if not isinstance(cycle, str) or not _CYCLE.fullmatch(cycle):
        raise Blocked("invalid UTC cycle identifier")


def _check_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise Blocked(f"invalid 64-hex digest for {label}")
    return value


def _is_allowed_darwin_root_symlink(ancestor: Path, lst: os.stat_result) -> bool:
    return (
        sys.platform == "darwin"
        and ancestor.parent == Path("/")
        and ancestor.name in _DARWIN_ROOT_OS_LINKS
        and lst.st_uid == 0
    )


def _check_no_symlink_ancestors(path: Path) -> None:
    """Reject symlinks at any ancestor directory component along ``path``."""
    abs_path = Path(os.path.abspath(os.fspath(path)))
    for ancestor in reversed(abs_path.parents):
        if ancestor == Path("/"):
            continue
        try:
            lst = os.lstat(ancestor)
        except OSError as exc:
            raise Blocked(
                f"ancestor directory missing or unreadable: {ancestor.name}"
            ) from exc
        if stat.S_ISLNK(lst.st_mode):
            if _is_allowed_darwin_root_symlink(ancestor, lst):
                continue
            raise Blocked(f"symlinked ancestor directory rejected: {ancestor.name}")
        if not stat.S_ISDIR(lst.st_mode):
            raise Blocked(f"non-directory ancestor rejected: {ancestor.name}")


def _read_fd_checked(fd: int, label: str) -> bytes:
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise Blocked(f"unsafe receipt file: {label}")
        if st.st_size > _MAX_READ_BYTES:
            raise Blocked(f"file exceeds maximum read bound: {label}")
        data = stream.read(_MAX_READ_BYTES + 1)
        if len(data) > _MAX_READ_BYTES:
            raise Blocked(f"file exceeds maximum read bound: {label}")
        return data


def _read_regular_nofollow(path: Path) -> bytes:
    """Read a UID-owned regular file while rejecting symlinks on all ancestors."""
    _check_no_symlink_ancestors(path)
    abs_path = Path(os.path.abspath(os.fspath(path)))
    parent = abs_path.parent
    try:
        dir_fd = os.open(parent, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError as exc:
        raise Blocked(f"parent directory unsafe or unreadable: {parent.name}") from exc
    try:
        try:
            file_fd = os.open(
                abs_path.name,
                os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=dir_fd,
            )
        except OSError as exc:
            raise Blocked(
                f"unsafe or unreadable regular file: {abs_path.name}"
            ) from exc
    finally:
        os.close(dir_fd)
    return _read_fd_checked(file_fd, abs_path.name)


def _read_regular_under(root: Path, *rel_parts: str) -> bytes:
    """Traverse from ``root`` component-by-component with ``O_NOFOLLOW``."""
    if not rel_parts:
        raise Blocked("relative path parts required")
    for part in rel_parts:
        if not isinstance(part, str) or not part or part in (".", "..") or "/" in part:
            raise Blocked(f"unsafe relative path component: {part!r}")
    _check_no_symlink_ancestors(root)
    try:
        cur_fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except OSError as exc:
        raise Blocked(f"root directory unsafe or unreadable: {root.name}") from exc
    try:
        for part in rel_parts[:-1]:
            try:
                next_fd = os.open(
                    part,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY,
                    dir_fd=cur_fd,
                )
            except OSError as exc:
                raise Blocked(
                    f"symlinked or unreadable directory under root: {part}"
                ) from exc
            os.close(cur_fd)
            cur_fd = next_fd
        try:
            file_fd = os.open(
                rel_parts[-1],
                os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=cur_fd,
            )
        except OSError as exc:
            raise Blocked(
                f"unsafe or unreadable file under root: {rel_parts[-1]}"
            ) from exc
    finally:
        os.close(cur_fd)
    return _read_fd_checked(file_fd, rel_parts[-1])


def _check_private_dir_readonly(path: Path) -> None:
    """Verify an existing directory is private (0700), owned by UID, no symlinks."""
    _check_no_symlink_ancestors(path)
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


def _require_stage_complete(
    root: Path,
    cycle: str,
    state: Mapping[str, Any],
    stage_name: str,
) -> tuple[bytes, str, Json]:
    stages = state.get("stages")
    if not isinstance(stages, Mapping):
        raise Blocked("controller state lacks stages mapping")
    stage = stages.get(stage_name)
    if not isinstance(stage, Mapping):
        raise Blocked(f"{stage_name} stage receipt missing")
    filename = stage.get("output")
    if (
        stage.get("status") != "COMPLETE"
        or not isinstance(filename, str)
        or not filename
        or Path(filename).name != filename
        or filename in (".", "..")
    ):
        raise Blocked(f"{stage_name} stage receipt invalid or incomplete")
    raw = _read_regular_under(root, "camp-ops", cycle, filename)
    sha = digest(raw)
    if sha != stage.get("sha256"):
        raise Blocked(f"{stage_name} stage receipt digest mismatch")
    return raw, sha, checked_json(raw)


def verify_acceptance_linkage(
    root: Path,
    cycle: str,
    *,
    linkage_records: Sequence[Mapping[str, Any]],
) -> Json:
    """Verify operational resolution and acceptance evidence linkage (read-only).

    Every supplied linkage record must bind cleanly to:
    - a verified ``COMPLETE`` controller ``acceptance`` stage receipt for ``cycle``,
    - a verified ``COMPLETE`` controller ``matrix`` stage summary for ``cycle``
      whose ``generated``, ``counts``, ``matrix_cells == 696``, and governance
      flags bind ``matrix.json`` across artifacts (matching ``verify_final``),
    - a valid ``(column_id, control)`` cell in the 58-column / 696-cell matrix
      whose per-cell signatures and counts match ``matrix.json``,
    - a matching receipt entry on that cell whose signed ``kind`` and
      ``sha256`` match the caller record (and matching SHA-256 bytes if an
      ``evidence_path`` relative to ``root`` is provided).
    """
    _check_cycle(cycle)
    if not isinstance(linkage_records, Sequence) or isinstance(
        linkage_records, (str, bytes)
    ):
        raise Blocked("linkage_records must be a sequence")
    if not linkage_records:
        raise Blocked("at least one linkage record is required")

    state_raw = _read_regular_under(root, "camp-ops", cycle, "state.json")
    state = checked_json(state_raw)
    if state.get("cycle") != cycle:
        raise Blocked("controller state cycle mismatch")

    _acc_raw, acc_sha, acc_doc = _require_stage_complete(
        root, cycle, state, "acceptance"
    )
    if "cycle" in acc_doc and acc_doc.get("cycle") != cycle:
        raise Blocked("acceptance stage receipt cycle mismatch")

    stage_linked_ids = acc_doc.get("linked_receipt_ids")
    if not isinstance(stage_linked_ids, list) or not all(
        isinstance(x, str) and x.strip() for x in stage_linked_ids
    ):
        raise Blocked("acceptance stage receipt lacks linked_receipt_ids list")
    stage_id_set = set(stage_linked_ids)

    _summary_raw, matrix_stage_sha, matrix_summary = _require_stage_complete(
        root, cycle, state, "matrix"
    )
    if "cycle" in matrix_summary and matrix_summary.get("cycle") != cycle:
        raise Blocked("matrix stage summary cycle mismatch")

    matrix_raw = _read_regular_under(root, "matrix.json")
    matrix_sha = digest(matrix_raw)
    matrix = checked_json(matrix_raw)

    # Revalidate authoritative matrix shape, counts, signatures and cross-artifact binding.
    matrix_counts = matrix_summary_counts(matrix)
    if matrix_signatures(matrix) != matrix.get("signatures"):
        raise Blocked("matrix per-cell signatures mismatch")

    matrix_generated = matrix.get("generated")
    if (
        not isinstance(matrix_generated, str)
        or not matrix_generated.strip()
        or matrix_summary.get("generated") != matrix_generated
        or matrix_summary.get("matrix_cells") != 696
        or matrix_summary.get("original_ten_certified") is not False
        or matrix_summary.get("programme_release_authority") != "NONE_MATRIX_ONLY"
        or matrix_summary.get("counts") != matrix_counts
    ):
        raise Blocked("matrix cross-artifact binding mismatch with controller cycle")

    if (
        "matrix_sha256" in matrix_summary
        and matrix_summary.get("matrix_sha256") != matrix_sha
    ):
        raise Blocked("matrix stage summary sha256 mismatch")
    if (
        "matrix_generated" in acc_doc
        and acc_doc.get("matrix_generated") != matrix_generated
    ):
        raise Blocked("acceptance stage receipt matrix_generated mismatch")
    if "matrix_sha256" in acc_doc and acc_doc.get("matrix_sha256") != matrix_sha:
        raise Blocked("acceptance stage receipt matrix_sha256 mismatch")

    final_block = state.get("final")
    if final_block is not None:
        if not isinstance(final_block, Mapping):
            raise Blocked("controller state final block malformed")
        if (
            final_block.get("matrix_generated") != matrix_generated
            or final_block.get("matrix_counts") != matrix_counts
            or final_block.get("programme_certified") is not False
        ):
            raise Blocked("controller final block disagrees with matrix binding")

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
        cell_kind = matched[0].get("kind")
        if cell_kind not in _LINKAGE_KINDS or cell_kind != kind:
            raise Blocked(
                f"linkage kind mismatch for receipt {receipt_id!r} in {col_id}/{control}: "
                f"signed={cell_kind!r}, claimed={kind!r}"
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
            rel_parts = tuple(p for p in Path(ev_path).parts if p != ".")
            if not rel_parts:
                raise Blocked("evidence_path must name a file under root")
            ev_bytes = _read_regular_under(root, *rel_parts)
            if digest(ev_bytes) != ev_sha:
                raise Blocked(
                    f"evidence file bytes mismatch for receipt {receipt_id!r}"
                )

        by_kind[str(kind)] += 1

    # Confirm neither state.json nor matrix.json changed during readback.
    if (
        _read_regular_under(root, "camp-ops", cycle, "state.json") != state_raw
        or _read_regular_under(root, "matrix.json") != matrix_raw
    ):
        raise Blocked("controller state or matrix changed during linkage verification")

    return {
        "schema": "camp.ops.acceptance-linkage.v1",
        "cycle": cycle,
        "verified_count": len(seen_keys),
        "by_kind": by_kind,
        "controller_state_sha256": digest(state_raw),
        "acceptance_stage_sha256": acc_sha,
        "matrix_stage_sha256": matrix_stage_sha,
        "matrix_sha256": matrix_sha,
        "matrix_generated": matrix_generated,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }


def _check_no_sqlite_sidecars(sqlite_path: Path) -> None:
    """Reject present ``-wal``, ``-shm``, or ``-journal`` sidecar files."""
    abs_path = Path(os.path.abspath(os.fspath(sqlite_path)))
    for suffix in _SQLITE_SIDECAR_SUFFIXES:
        sidecar = abs_path.with_name(abs_path.name + suffix)
        try:
            os.lstat(sidecar)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise Blocked(f"unable to inspect SQLite sidecar: {sidecar.name}") from exc
        raise Blocked(f"SQLite sidecar file present: {sidecar.name}")


def verify_reg02_shadow(
    sqlite_path: Path,
    *,
    expected_records: Mapping[str, str],
    table_name: str = "reg02_shadow",
    sample_query: str | None = None,
) -> Json:
    """Verify a read-only SQLite FTS5 REG-02 shadow index against expected digests.

    Reads the database bytes once through an ancestor-safe ``O_NOFOLLOW`` file
    descriptor after rejecting present ``-wal``/``-shm``/``-journal`` sidecars,
    hashes those exact bytes, and deserializes them into an isolated in-memory
    SQLite connection (zero TOCTOU, zero on-disk mutation). Verifies the target
    is a true virtual FTS5 table via ``PRAGMA table_list`` and anchored DDL,
    runs FTS5 ``integrity-check`` plus live ``MATCH`` parity, and fails closed
    on missing/extra rows, digest drift, duplicate IDs, or index corruption.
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

    _check_no_symlink_ancestors(sqlite_path)
    _check_no_sqlite_sidecars(sqlite_path)
    db_bytes = _read_regular_nofollow(sqlite_path)
    db_sha = digest(db_bytes)

    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.deserialize(db_bytes)
        except (sqlite3.Error, ValueError) as exc:
            raise Blocked(f"invalid SQLite database bytes: {exc}") from exc

        table_rows = conn.execute("PRAGMA table_list").fetchall()
        matching_tables = [
            row for row in table_rows if row[0] == "main" and row[1] == table_name
        ]
        if len(matching_tables) != 1 or matching_tables[0][2] != "virtual":
            raise Blocked(
                f"table {table_name!r} is missing or not a virtual FTS5 table"
            )

        row = conn.execute(
            "SELECT type, sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        if (
            row is None
            or not isinstance(row[1], str)
            or _FTS5_CREATE_RE.match(row[1]) is None
        ):
            raise Blocked(
                f"table {table_name!r} DDL is not a CREATE VIRTUAL TABLE USING fts5"
            )

        # Run FTS5 native integrity-check inside the isolated in-memory copy.
        # Rejects non-FTS5 virtual tables, corrupt indexes, and unpopulated or
        # out-of-sync external-content FTS5 indexes.
        try:
            conn.execute(
                f"INSERT INTO {table_name}({table_name}, rank) "  # noqa: S608
                "VALUES('integrity-check', 1)"
            )
        except sqlite3.Error as exc:
            raise Blocked(
                f"FTS5 integrity-check failed for {table_name!r}: {exc}"
            ) from exc

        conn.execute("PRAGMA query_only = ON")
        try:
            rows = conn.execute(
                f"SELECT record_id, content FROM {table_name}"  # noqa: S608
            ).fetchall()
        except sqlite3.Error as exc:
            raise Blocked(f"failed reading REG-02 shadow rows: {exc}") from exc

        observed: dict[str, str] = {}
        observed_content: dict[str, str] = {}
        for rec_id, content in rows:
            if not isinstance(rec_id, str) or not isinstance(content, str):
                raise Blocked("REG-02 shadow row has non-string record_id or content")
            if rec_id in observed:
                raise Blocked(f"duplicate record_id in REG-02 shadow: {rec_id!r}")
            observed[rec_id] = digest(content.encode("utf-8"))
            observed_content[rec_id] = content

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

        # Live FTS5 MATCH parity check on indexed content tokens.
        for rec_id, content in observed_content.items():
            tok_match = _WORD_TOKEN_RE.search(content)
            if tok_match is None:
                continue
            phrase = '"' + tok_match.group(0).replace('"', '""') + '"'
            try:
                hit = conn.execute(
                    f"SELECT 1 FROM {table_name} "  # noqa: S608
                    f"WHERE record_id = ? AND {table_name} MATCH ? LIMIT 1",
                    (rec_id, phrase),
                ).fetchone()
            except sqlite3.Error as exc:
                raise Blocked(
                    f"FTS5 MATCH parity failed for {rec_id!r}: {exc}"
                ) from exc
            if hit is None:
                raise Blocked(
                    f"FTS5 index parity mismatch: record {rec_id!r} not searchable via MATCH"
                )

        sample_hits: int | None = None
        if sample_query is not None:
            if not isinstance(sample_query, str) or not sample_query.strip():
                raise Blocked("sample_query must be a non-empty string")
            try:
                hit_row = conn.execute(
                    f"SELECT COUNT(*) FROM {table_name} WHERE {table_name} MATCH ?",  # noqa: S608
                    (sample_query,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise Blocked(f"FTS5 sample_query failed: {exc}") from exc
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
        "fts5_integrity_checked": True,
        "sample_query_hits": sample_hits,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
        "programme_certified": False,
        "test_02_status": "NOT_READY",
    }


def _validate_terminal_receipt(rec: Mapping[str, Any], filename: str) -> None:
    attempt = rec.get("attempt")
    seconds = rec.get("seconds")
    if (
        not isinstance(attempt, str)
        or not attempt
        or not isinstance(seconds, (int, float))
        or isinstance(seconds, bool)
        or not math.isfinite(seconds)
        or seconds < 0
    ):
        raise Blocked(f"malformed terminal receipt: {filename}")

    exit_code = rec.get("exit")
    if exit_code is not None and type(exit_code) is not int:
        raise Blocked(f"malformed terminal exit code (non-int): {filename}")

    status = rec.get("status")
    if status is not None and not isinstance(status, str):
        raise Blocked(f"malformed terminal status: {filename}")

    if status == "INTERRUPTED" and exit_code is not None:
        raise Blocked(
            f"contradictory terminal receipt (INTERRUPTED with exit={exit_code}): {filename}"
        )
    if exit_code is None and status != "INTERRUPTED":
        raise Blocked(
            f"contradictory terminal receipt (null exit without INTERRUPTED status): {filename}"
        )
    if status == "OK" and exit_code != 0:
        raise Blocked(
            f"contradictory terminal receipt (OK with exit={exit_code}): {filename}"
        )
    if status == "BUSY" and exit_code != 75:
        raise Blocked(
            f"contradictory terminal receipt (BUSY with exit={exit_code}): {filename}"
        )


def compute_phase_metrics(
    journal_dir: Path,
    *,
    cycle: str,
    steward_age_seconds: float | None = None,
) -> Json:
    """Compute deterministic per-command latency and contention metrics for a cycle.

    Reads immutable ``<cycle>-*-intent.json`` and ``<cycle>-*-terminal.json``
    supervisor journal receipts via ancestor-safe ``O_NOFOLLOW`` reads. Fails
    closed on malformed, contradictory, or unsafe receipt files.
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
        rec = checked_json(_read_regular_under(journal_dir, path.name))
        if (
            rec.get("schema") != "camp.supervisor.receipt.v1"
            or rec.get("cycle") != cycle
        ):
            raise Blocked(f"unexpected journal receipt schema or cycle: {path.name}")
        kind = rec.get("kind")
        if kind in _JOURNAL_SKIP_KINDS:
            continue
        if kind == "intent":
            attempt = rec.get("attempt")
            command = rec.get("command")
            if (
                not isinstance(attempt, str)
                or not attempt
                or not isinstance(command, str)
                or not command
            ):
                raise Blocked(f"malformed intent receipt: {path.name}")
            if attempt in intents:
                raise Blocked(f"duplicate intent attempt: {attempt}")
            intents[attempt] = command
        elif kind == "terminal":
            _validate_terminal_receipt(rec, path.name)
            attempt = str(rec["attempt"])
            if attempt in terminals:
                raise Blocked(f"duplicate terminal attempt: {attempt}")
            terminals[attempt] = rec
        else:
            raise Blocked(f"unexpected journal receipt kind {kind!r}: {path.name}")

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
        succeeded = sum(
            1 for e in entries if type(e.get("exit")) is int and e["exit"] == 0
        )
        busy = sum(1 for e in entries if type(e.get("exit")) is int and e["exit"] == 75)
        interrupted = sum(
            1
            for e in entries
            if e.get("status") == "INTERRUPTED" and e.get("exit") is None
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
            "p95_seconds": round(
                _percentile(durations, 0.95), 4  # arch01: 95th percentile quantile
            ),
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


def _require_nonneg_int(metrics: Mapping[str, Any], key: str) -> int:
    val = metrics.get(key)
    if type(val) is not int or val < 0:
        raise Blocked(f"metric {key!r} must be a non-negative integer")
    return val


def _require_unit_rate(metrics: Mapping[str, Any], key: str) -> float:
    val = metrics.get(key)
    if (
        not isinstance(val, (int, float))
        or isinstance(val, bool)
        or not math.isfinite(val)
        or not 0.0 <= val <= 1.0
    ):
        raise Blocked(f"metric {key!r} must be a finite number in [0.0, 1.0]")
    return float(val)


def _require_nonneg_float(metrics: Mapping[str, Any], key: str) -> float:
    val = metrics.get(key)
    if (
        not isinstance(val, (int, float))
        or isinstance(val, bool)
        or not math.isfinite(val)
        or val < 0.0
    ):
        raise Blocked(f"metric {key!r} must be a non-negative finite number")
    return float(val)


def select_adaptive_rate(
    metrics: Mapping[str, Any],
    *,
    current_target: int,
    current_poll_seconds: int,
    batch100: bool = False,
) -> Json:
    """Compute a deterministic, hysteresis-bounded rate/poll recommendation.

    Pure read-only calculation: never writes configuration or alters a running
    supervisor. Target is strictly clamped to multiples of 10 in ``[10, 100]``
    and poll interval to ``[30, 300]`` seconds. Scale-up is forbidden when
    STEWARD headroom telemetry is missing (``None``).
    """
    minimum, maximum, step = (
        (500, 10000, 100) if batch100 else (MIN_TARGET, MAX_TARGET, TARGET_STEP)
    )
    if (
        type(current_target) is not int
        or not minimum <= current_target <= maximum
        or current_target % step
    ):
        raise ValueError("current_target incompatible with selected profile")
    if (
        type(current_poll_seconds) is not int
        or not MIN_POLL_SECONDS <= current_poll_seconds <= MAX_POLL_SECONDS
    ):
        raise ValueError("current_poll_seconds must be an integer in [30, 300]")
    if (
        not isinstance(metrics, Mapping)
        or metrics.get("schema") != "camp.ops.phase-metrics.v1"
    ):
        raise Blocked("unsupported phase metrics schema")

    total_attempts = _require_nonneg_int(metrics, "total_attempts")
    orphan_intents = _require_nonneg_int(metrics, "orphan_intents")
    busy_rate = _require_unit_rate(metrics, "busy_rate")
    interruption_rate = _require_unit_rate(metrics, "interruption_rate")
    failure_rate = _require_unit_rate(metrics, "failure_rate")
    max_stage_seconds = _require_nonneg_float(metrics, "max_stage_seconds")
    raw_headroom = metrics.get("steward_headroom_seconds")
    headroom: float | None
    if raw_headroom is None:
        headroom = None
    elif type(raw_headroom) in (int, float) and math.isfinite(raw_headroom):
        headroom = float(raw_headroom)
    else:
        raise Blocked(
            "metric 'steward_headroom_seconds' must be a finite number or None"
        )

    down_reasons: list[str] = []
    if busy_rate >= 0.20:
        down_reasons.append(f"busy_rate={busy_rate:.4f} >= 0.20")
    if interruption_rate >= 0.15:
        down_reasons.append(f"interruption_rate={interruption_rate:.4f} >= 0.15")
    if failure_rate > 0.0:
        down_reasons.append(f"failure_rate={failure_rate:.4f} > 0")
    if orphan_intents > 0:
        down_reasons.append(f"orphan_intents={orphan_intents} > 0")
    if headroom is not None and headroom < 15.0:
        down_reasons.append(f"steward_headroom_seconds={headroom:.2f} < 15.0")

    if down_reasons:
        rec_target = max(minimum, current_target - step)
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
        and headroom is not None
        and headroom >= 45.0
    ):
        rec_target = min(maximum, current_target + step)
        rec_poll = max(MIN_POLL_SECONDS, current_poll_seconds - 15)
        direction = "scale_up"
        reasons = ["clean cycle with low latency and sufficient STEWARD headroom"]
    else:
        rec_target = current_target
        rec_poll = current_poll_seconds
        direction = "hold"
        if headroom is None:
            reasons = ["STEWARD headroom telemetry missing; scale_up forbidden"]
        else:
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
    batch100: bool = False,
    logical_target: int = 500,
) -> Json:
    """Read-only cutover preflight without installing launchd or mutating state.

    Verifies directory permissions (``0700``) and ancestor-safe no-symlink
    custody for the pinned supervisor, canonical ``camp_ops_entry.py`` (strictly
    pinned to ``ENTRY_SHA``), and the exact ``camp.supervisor.cutover.v1``
    cutover record. Never creates directories, lock files, or timers.
    """
    failures: list[str] = []
    supervisor_sha: str | None = None
    entry_sha: str | None = None

    try:
        _check_private_dir_readonly(root)
    except Blocked as exc:
        failures.append(f"root: {exc}")

    try:
        supervisor_sha = digest(_read_regular_nofollow(supervisor_path))
    except (Blocked, OSError) as exc:
        failures.append(f"supervisor: {exc}")

    if not batch100 and expected_entry_sha256 != ENTRY_SHA:
        failures.append(
            "entrypoint: expected_entry_sha256 diverges from canonical ENTRY_SHA"
        )

    try:
        entry_sha = digest(_read_regular_under(root, "camp_ops_entry.py"))
        if not batch100 and entry_sha != ENTRY_SHA:
            failures.append("entrypoint: digest mismatch against canonical ENTRY_SHA")
    except (Blocked, OSError) as exc:
        failures.append(f"entrypoint: {exc}")

    try:
        _read_regular_under(root, "supervisor-cutover.json")
    except (Blocked, OSError) as exc:
        failures.append(f"cutover: {exc}")
    else:
        if supervisor_sha is not None:
            try:
                if batch100:
                    binding: RuntimeBinding = binding_from_cutover(
                        root, expected_cutover_sha256, supervisor_sha, logical_target
                    )
                    if binding.entrypoint_sha256 != entry_sha:
                        raise NotAdopted("entrypoint pin mismatch")
                else:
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
