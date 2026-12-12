"""Independent tests for CAMP-OPS observability, REG-02 shadow and preflight (#2343)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_ops_observability as obs
from scripts import camp_ops_supervisor as sup

CYCLE = "2026-12-12T02Z"


def _build_matrix(
    *,
    generated: str = "2026-12-12T02:00:00Z",
    receipt_id: str = "REC-001",
    ev_sha: str,
    receipt_kind: str = "acceptance",
) -> dict[str, Any]:
    groups = {"WHALE": 25, "ANN": 21, "GEO": 12}
    controls = (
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
    )
    columns: list[dict[str, Any]] = []
    for group, size in groups.items():
        for idx in range(size):
            cells: dict[str, dict[str, Any]] = {
                k: {"state": "U", "receipts": [], "note": "", "exact_subject": None}
                for k in controls
            }
            if group == "WHALE" and idx == 0:
                cells["acceptance"]["receipts"] = [
                    {"id": receipt_id, "sha256": ev_sha, "kind": receipt_kind}
                ]
            columns.append({"id": f"{group}-{idx}", "programme": group, "cells": cells})

    matrix: dict[str, Any] = {
        "generated": generated,
        "counts": groups,
        "columns": columns,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
    }
    matrix["signatures"] = sup.matrix_signatures(matrix)
    return matrix


def _make_matrix_and_acceptance(
    root: Path,
    *,
    receipt_id: str = "REC-001",
    receipt_kind: str = "acceptance",
    evidence_bytes: bytes = b"acceptance-evidence-payload\n",
    generated: str = "2026-12-12T02:00:00Z",
) -> tuple[str, str]:
    ev_rel = "evidence/rec-001.txt"
    ev_path = root / ev_rel
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    ev_path.write_bytes(evidence_bytes)
    ev_sha = sup.digest(evidence_bytes)

    matrix = _build_matrix(
        generated=generated,
        receipt_id=receipt_id,
        ev_sha=ev_sha,
        receipt_kind=receipt_kind,
    )
    matrix_bytes = json.dumps(matrix).encode("utf-8")
    (root / "matrix.json").write_bytes(matrix_bytes)

    cycle_dir = root / "camp-ops" / CYCLE
    cycle_dir.mkdir(parents=True, exist_ok=True)
    acc_file = cycle_dir / "acceptance.json"
    acc_file.write_text(
        json.dumps(
            {
                "cycle": CYCLE,
                "linked_receipt_ids": [receipt_id],
                "matrix_generated": generated,
            }
        )
    )
    matrix_summary_file = cycle_dir / "matrix.json"
    matrix_summary_file.write_text(
        json.dumps(
            {
                "cycle": CYCLE,
                "generated": generated,
                "matrix_cells": 696,
                "counts": sup.matrix_summary_counts(matrix),
                "matrix_sha256": sup.digest(matrix_bytes),
                "original_ten_certified": False,
                "programme_release_authority": "NONE_MATRIX_ONLY",
            }
        )
    )
    state = {
        "cycle": CYCLE,
        "stages": {
            "acceptance": {
                "status": "COMPLETE",
                "output": acc_file.name,
                "sha256": sup.digest(acc_file.read_bytes()),
            },
            "matrix": {
                "status": "COMPLETE",
                "output": matrix_summary_file.name,
                "sha256": sup.digest(matrix_summary_file.read_bytes()),
            },
        },
    }
    (cycle_dir / "state.json").write_text(json.dumps(state))
    return ev_sha, ev_rel


def test_acceptance_linkage_verifies_valid_evidence(tmp_path: Path) -> None:
    ev_sha, ev_rel = _make_matrix_and_acceptance(tmp_path)
    result = obs.verify_acceptance_linkage(
        tmp_path,
        CYCLE,
        linkage_records=[
            {
                "column_id": "WHALE-0",
                "control": "acceptance",
                "receipt_id": "REC-001",
                "kind": "acceptance",
                "evidence_sha256": ev_sha,
                "evidence_path": ev_rel,
            }
        ],
    )
    assert result["verified_count"] == 1
    assert result["by_kind"] == {"operational_resolution": 0, "acceptance": 1}
    assert result["matrix_generated"] == "2026-12-12T02:00:00Z"
    assert result["original_ten_certified"] is False
    assert result["programme_release_authority"] == "NONE_MATRIX_ONLY"
    assert result["programme_certified"] is False
    assert result["test_02_status"] == "NOT_READY"


def test_acceptance_linkage_rejects_kind_relabelling_and_cross_cycle_matrix(
    tmp_path: Path,
) -> None:
    ev_sha, ev_rel = _make_matrix_and_acceptance(
        tmp_path, receipt_kind="operational_resolution"
    )
    # A1a: Caller claims 'acceptance' for a row signed as 'operational_resolution'.
    with pytest.raises(sup.Blocked, match="linkage kind mismatch"):
        obs.verify_acceptance_linkage(
            tmp_path,
            CYCLE,
            linkage_records=[
                {
                    "column_id": "WHALE-0",
                    "control": "acceptance",
                    "receipt_id": "REC-001",
                    "kind": "acceptance",
                    "evidence_sha256": ev_sha,
                    "evidence_path": ev_rel,
                }
            ],
        )

    # A1b: Substitute an internally consistent signed matrix from another cycle/generation.
    other_matrix = _build_matrix(
        generated="2026-12-11T23:00:00Z",
        receipt_id="REC-001",
        ev_sha=ev_sha,
        receipt_kind="operational_resolution",
    )
    (tmp_path / "matrix.json").write_text(json.dumps(other_matrix))
    with pytest.raises(sup.Blocked, match="cross-artifact binding mismatch"):
        obs.verify_acceptance_linkage(
            tmp_path,
            CYCLE,
            linkage_records=[
                {
                    "column_id": "WHALE-0",
                    "control": "acceptance",
                    "receipt_id": "REC-001",
                    "kind": "operational_resolution",
                    "evidence_sha256": ev_sha,
                    "evidence_path": ev_rel,
                }
            ],
        )


def test_acceptance_linkage_rejects_tampered_evidence_symlink_ancestor_and_unlinked(
    tmp_path: Path,
) -> None:
    ev_sha, ev_rel = _make_matrix_and_acceptance(tmp_path)
    (tmp_path / ev_rel).write_bytes(b"tampered-bytes\n")
    with pytest.raises(sup.Blocked, match="evidence file bytes mismatch"):
        obs.verify_acceptance_linkage(
            tmp_path,
            CYCLE,
            linkage_records=[
                {
                    "column_id": "WHALE-0",
                    "control": "acceptance",
                    "receipt_id": "REC-001",
                    "kind": "acceptance",
                    "evidence_sha256": ev_sha,
                    "evidence_path": ev_rel,
                }
            ],
        )

    # Restore bytes; test symlinked ancestor inside evidence_path (A3).
    (tmp_path / ev_rel).write_bytes(b"acceptance-evidence-payload\n")
    sym_dir = tmp_path / "ev_link"
    sym_dir.symlink_to(tmp_path / "evidence")
    with pytest.raises(sup.Blocked, match="symlinked or unreadable directory"):
        obs.verify_acceptance_linkage(
            tmp_path,
            CYCLE,
            linkage_records=[
                {
                    "column_id": "WHALE-0",
                    "control": "acceptance",
                    "receipt_id": "REC-001",
                    "kind": "acceptance",
                    "evidence_sha256": ev_sha,
                    "evidence_path": "ev_link/rec-001.txt",
                }
            ],
        )

    # Unlinked receipt id fails closed.
    with pytest.raises(sup.Blocked, match="absent from verified acceptance stage"):
        obs.verify_acceptance_linkage(
            tmp_path,
            CYCLE,
            linkage_records=[
                {
                    "column_id": "WHALE-0",
                    "control": "acceptance",
                    "receipt_id": "REC-999",
                    "kind": "operational_resolution",
                    "evidence_sha256": ev_sha,
                }
            ],
        )


def test_acceptance_linkage_rejects_duplicate_and_matrix_signature_tamper(
    tmp_path: Path,
) -> None:
    ev_sha, ev_rel = _make_matrix_and_acceptance(tmp_path)
    rec = {
        "column_id": "WHALE-0",
        "control": "acceptance",
        "receipt_id": "REC-001",
        "kind": "acceptance",
        "evidence_sha256": ev_sha,
        "evidence_path": ev_rel,
    }
    with pytest.raises(sup.Blocked, match="duplicate linkage record"):
        obs.verify_acceptance_linkage(tmp_path, CYCLE, linkage_records=[rec, rec])

    matrix_path = tmp_path / "matrix.json"
    matrix = json.loads(matrix_path.read_text())
    matrix["columns"][0]["cells"]["acceptance"]["state"] = "V"
    matrix_path.write_text(json.dumps(matrix))
    with pytest.raises(sup.Blocked, match="signatures mismatch"):
        obs.verify_acceptance_linkage(tmp_path, CYCLE, linkage_records=[rec])


def _make_reg02_db(
    path: Path, rows: list[tuple[str, str]], *, fts5: bool = True
) -> None:
    conn = sqlite3.connect(path)
    try:
        if fts5:
            conn.execute(
                "CREATE VIRTUAL TABLE reg02_shadow USING fts5(record_id, content)"
            )
        else:
            conn.execute("CREATE TABLE reg02_shadow (record_id TEXT, content TEXT)")
        conn.executemany(
            "INSERT INTO reg02_shadow (record_id, content) VALUES (?, ?)", rows
        )
        conn.commit()
    finally:
        conn.close()


def test_reg02_shadow_verifies_exact_fts5_index_readonly(tmp_path: Path) -> None:
    db = tmp_path / "reg02.sqlite"
    rows = [
        ("REG-02-A", "BESS auxiliary loss reconciliation"),
        ("REG-02-B", "DSCR covenant floor verification"),
    ]
    _make_reg02_db(db, rows, fts5=True)
    expected = {k: sup.digest(v.encode("utf-8")) for k, v in rows}
    result = obs.verify_reg02_shadow(
        db, expected_records=expected, sample_query="covenant"
    )
    assert result["verified_count"] == 2
    assert result["fts5_verified"] is True
    assert result["fts5_integrity_checked"] is True
    assert result["sample_query_hits"] == 1
    assert result["programme_certified"] is False
    assert result["test_02_status"] == "NOT_READY"


def test_reg02_shadow_rejects_check_spoof_unpopulated_external_fts5_and_sidecars(
    tmp_path: Path,
) -> None:
    # A2a: Ordinary table with 'USING FTS5' hidden inside a CHECK constraint must fail.
    spoof_db = tmp_path / "spoof.sqlite"
    conn = sqlite3.connect(spoof_db)
    try:
        conn.execute(
            "CREATE TABLE reg02_shadow ("
            "record_id TEXT, "
            "content TEXT CHECK (content != 'USING FTS5')"
            ")"
        )
        conn.execute(
            "INSERT INTO reg02_shadow (record_id, content) VALUES (?, ?)",
            ("REG-02-A", "ordinary table spoof"),
        )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(sup.Blocked, match="not a virtual FTS5 table"):
        obs.verify_reg02_shadow(
            spoof_db,
            expected_records={"REG-02-A": sup.digest(b"ordinary table spoof")},
        )

    # A2b: Unpopulated external-content FTS5 table returns rows on SELECT but fails integrity-check.
    ext_db = tmp_path / "ext_unpopulated.sqlite"
    conn = sqlite3.connect(ext_db)
    try:
        conn.execute(
            "CREATE TABLE backing (id INTEGER PRIMARY KEY, record_id TEXT, content TEXT)"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE reg02_shadow USING fts5("
            "record_id, content, content='backing', content_rowid='id')"
        )
        conn.execute(
            "INSERT INTO backing (id, record_id, content) VALUES (1, 'REG-02-A', 'unindexed row')"
        )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(sup.Blocked, match="FTS5 integrity-check failed"):
        obs.verify_reg02_shadow(
            ext_db,
            expected_records={"REG-02-A": sup.digest(b"unindexed row")},
        )

    # A3: Present -wal sidecar or symlinked ancestor directory fails closed.
    valid_db = tmp_path / "valid.sqlite"
    _make_reg02_db(valid_db, [("REG-02-A", "clean indexed row")], fts5=True)
    wal_sidecar = tmp_path / "valid.sqlite-wal"
    wal_sidecar.write_bytes(b"stale-wal-bytes")
    with pytest.raises(sup.Blocked, match="SQLite sidecar file present"):
        obs.verify_reg02_shadow(
            valid_db,
            expected_records={"REG-02-A": sup.digest(b"clean indexed row")},
        )
    wal_sidecar.unlink()

    sym_parent = tmp_path / "sym_db_dir"
    sym_parent.symlink_to(tmp_path)
    with pytest.raises(sup.Blocked, match="symlinked ancestor directory"):
        obs.verify_reg02_shadow(
            sym_parent / "valid.sqlite",
            expected_records={"REG-02-A": sup.digest(b"clean indexed row")},
        )


def test_reg02_shadow_fails_closed_on_drift_or_non_fts5(tmp_path: Path) -> None:
    db = tmp_path / "reg02.sqlite"
    _make_reg02_db(db, [("REG-02-A", "original")], fts5=True)
    with pytest.raises(sup.Blocked, match="drift detected"):
        obs.verify_reg02_shadow(
            db, expected_records={"REG-02-A": sup.digest(b"different")}
        )
    with pytest.raises(sup.Blocked, match="drift detected"):
        obs.verify_reg02_shadow(
            db,
            expected_records={
                "REG-02-A": sup.digest(b"original"),
                "REG-02-B": sup.digest(b"missing"),
            },
        )

    plain_db = tmp_path / "plain.sqlite"
    _make_reg02_db(plain_db, [("REG-02-A", "original")], fts5=False)
    with pytest.raises(sup.Blocked, match="not a virtual FTS5 table"):
        obs.verify_reg02_shadow(
            plain_db, expected_records={"REG-02-A": sup.digest(b"original")}
        )


def test_phase_metrics_and_adaptive_rate_hysteresis_and_missing_headroom(
    tmp_path: Path,
) -> None:
    jdir = tmp_path / "supervisor"
    journal = sup.Journal(jdir)
    for idx in range(5):
        attempt = f"att-{idx}"
        journal.write("intent", CYCLE, {"attempt": attempt, "command": "advance"})
        journal.write(
            "terminal",
            CYCLE,
            {"attempt": attempt, "exit": 0, "seconds": 1.0 + idx * 0.5},
        )

    metrics = obs.compute_phase_metrics(jdir, cycle=CYCLE, steward_age_seconds=20.0)
    assert metrics["total_attempts"] == 5
    assert metrics["busy_rate"] == 0.0
    assert metrics["steward_headroom_seconds"] == 70.0
    assert metrics["phases"]["advance"]["p50_seconds"] == 2.0

    up = obs.select_adaptive_rate(metrics, current_target=40, current_poll_seconds=60)
    assert up["direction"] == "scale_up"
    assert up["recommended_target"] == 50
    assert up["recommended_poll_seconds"] == 45
    assert up["read_only_recommendation"] is True

    # Domain A5: Missing STEWARD headroom (None) must forbid scale_up and hold.
    no_headroom = obs.compute_phase_metrics(jdir, cycle=CYCLE, steward_age_seconds=None)
    assert no_headroom["steward_headroom_seconds"] is None
    held_missing = obs.select_adaptive_rate(
        no_headroom, current_target=40, current_poll_seconds=60
    )
    assert held_missing["direction"] == "hold"
    assert held_missing["recommended_target"] == 40
    assert held_missing["recommended_poll_seconds"] == 60
    assert any("scale_up forbidden" in r for r in held_missing["reasons"])

    # Low STEWARD headroom forces scale_down and clamps bounds.
    tight = obs.compute_phase_metrics(jdir, cycle=CYCLE, steward_age_seconds=80.0)
    down = obs.select_adaptive_rate(tight, current_target=10, current_poll_seconds=290)
    assert down["direction"] == "scale_down"
    assert down["recommended_target"] == 10
    assert down["recommended_poll_seconds"] == 300

    # Hysteresis deadband holds when headroom is moderate (30s) and zero errors.
    mid = obs.compute_phase_metrics(jdir, cycle=CYCLE, steward_age_seconds=60.0)
    hold = obs.select_adaptive_rate(mid, current_target=40, current_poll_seconds=60)
    assert hold["direction"] == "hold"
    assert hold["recommended_target"] == 40
    assert hold["recommended_poll_seconds"] == 60


def test_phase_metrics_and_rate_reject_bools_and_contradictory_terminal_states(
    tmp_path: Path,
) -> None:
    # A5: bool exit code (False == 0 in Python) must be rejected.
    jdir_bool = tmp_path / "sup_bool"
    journal_bool = sup.Journal(jdir_bool)
    journal_bool.write("intent", CYCLE, {"attempt": "a1", "command": "advance"})
    journal_bool.write(
        "terminal", CYCLE, {"attempt": "a1", "exit": False, "seconds": 1.0}
    )
    with pytest.raises(sup.Blocked, match="non-int"):
        obs.compute_phase_metrics(jdir_bool, cycle=CYCLE)

    # A5: contradictory INTERRUPTED status with exit=0 must be rejected.
    jdir_contra = tmp_path / "sup_contra"
    journal_contra = sup.Journal(jdir_contra)
    journal_contra.write("intent", CYCLE, {"attempt": "a1", "command": "advance"})
    journal_contra.write(
        "terminal",
        CYCLE,
        {"attempt": "a1", "exit": 0, "status": "INTERRUPTED", "seconds": 1.0},
    )
    with pytest.raises(sup.Blocked, match="contradictory terminal receipt"):
        obs.compute_phase_metrics(jdir_contra, cycle=CYCLE)

    # A5: bool inputs inside select_adaptive_rate metrics must be rejected.
    bad_metrics = {
        "schema": "camp.ops.phase-metrics.v1",
        "cycle": CYCLE,
        "total_attempts": True,
        "orphan_intents": 0,
        "busy_rate": 0.0,
        "interruption_rate": 0.0,
        "failure_rate": 0.0,
        "max_stage_seconds": 1.0,
        "steward_headroom_seconds": 60.0,
    }
    with pytest.raises(sup.Blocked, match="non-negative integer"):
        obs.select_adaptive_rate(
            bad_metrics, current_target=40, current_poll_seconds=60
        )


def test_phase_metrics_detects_busy_and_orphan_intents(tmp_path: Path) -> None:
    jdir = tmp_path / "supervisor"
    journal = sup.Journal(jdir)
    journal.write("intent", CYCLE, {"attempt": "a1", "command": "batch"})
    journal.write("terminal", CYCLE, {"attempt": "a1", "exit": 75, "seconds": 2.0})
    journal.write("intent", CYCLE, {"attempt": "a2", "command": "batch"})

    metrics = obs.compute_phase_metrics(jdir, cycle=CYCLE)
    assert metrics["busy_rate"] == 1.0
    assert metrics["orphan_intents"] == 1

    rec = obs.select_adaptive_rate(metrics, current_target=40, current_poll_seconds=60)
    assert rec["direction"] == "scale_down"
    assert rec["recommended_target"] == 30
    assert rec["recommended_poll_seconds"] == 90


def test_preflight_cutover_enforces_canonical_entry_sha_and_no_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    supervisor_file = tmp_path / "camp_ops_supervisor.py"
    supervisor_file.write_text("# pinned supervisor\n")
    entry_file = root / "camp_ops_entry.py"
    entry_file.write_text("# pinned entry\n")
    entry_sha = sup.digest(entry_file.read_bytes())

    cutover_doc = {
        "schema": "camp.supervisor.cutover.v1",
        "status": "ADOPTED",
        "supervisor_sha256": sup.digest(supervisor_file.read_bytes()),
        "entrypoint_sha256": sup.ENTRY_SHA,
        "exclusive_writer_verified": True,
        "owner_receipt": "owner-approval-2026-12-12",
        "review_receipts": ["reviewer-domain", "reviewer-assurance"],
    }
    cutover_path = root / "supervisor-cutover.json"
    cutover_path.write_text(json.dumps(cutover_doc))
    cutover_sha = sup.digest(cutover_path.read_bytes())

    # A4: Divergent caller override (expected_entry_sha256 != canonical ENTRY_SHA) MUST fail.
    divergent = obs.preflight_cutover(
        root,
        expected_cutover_sha256=cutover_sha,
        supervisor_path=supervisor_file,
        expected_entry_sha256=entry_sha,
        strict=False,
    )
    assert divergent["ready_for_human_cutover"] is False
    assert any("canonical ENTRY_SHA" in msg for msg in divergent["failures"])
    with pytest.raises(sup.NotAdopted, match="canonical ENTRY_SHA"):
        obs.preflight_cutover(
            root,
            expected_cutover_sha256=cutover_sha,
            supervisor_path=supervisor_file,
            expected_entry_sha256=entry_sha,
            strict=True,
        )

    # Positive path when canonical ENTRY_SHA matches both camp_ops_entry.py and cutover record.
    monkeypatch.setattr(sup, "ENTRY_SHA", entry_sha)
    monkeypatch.setattr(obs, "ENTRY_SHA", entry_sha)
    cutover_doc["entrypoint_sha256"] = entry_sha
    cutover_path.write_text(json.dumps(cutover_doc))
    cutover_sha = sup.digest(cutover_path.read_bytes())

    report = obs.preflight_cutover(
        root,
        expected_cutover_sha256=cutover_sha,
        supervisor_path=supervisor_file,
        expected_entry_sha256=entry_sha,
        strict=True,
    )
    assert report["ready_for_human_cutover"] is True
    assert report["launchd_installed"] is False
    assert report["mutation_performed"] is False
    assert report["test_02_status"] == "NOT_READY"
    assert not (root / "supervisor").exists()

    # Non-strict mode reports failures without raising when root perms are too broad.
    root.chmod(0o755)
    bad = obs.preflight_cutover(
        root,
        expected_cutover_sha256=cutover_sha,
        supervisor_path=supervisor_file,
        expected_entry_sha256=entry_sha,
        strict=False,
    )
    assert bad["ready_for_human_cutover"] is False
    assert any("unsafe private directory" in msg for msg in bad["failures"])
    with pytest.raises(sup.NotAdopted):
        obs.preflight_cutover(
            root,
            expected_cutover_sha256=cutover_sha,
            supervisor_path=supervisor_file,
            expected_entry_sha256=entry_sha,
            strict=True,
        )
