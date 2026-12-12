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


def _make_matrix_and_acceptance(
    root: Path,
    *,
    receipt_id: str = "REC-001",
    evidence_bytes: bytes = b"acceptance-evidence-payload\n",
) -> tuple[str, str]:
    ev_rel = "evidence/rec-001.txt"
    ev_path = root / ev_rel
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    ev_path.write_bytes(evidence_bytes)
    ev_sha = sup.digest(evidence_bytes)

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
                    {"id": receipt_id, "sha256": ev_sha, "kind": "acceptance"}
                ]
            columns.append({"id": f"{group}-{idx}", "programme": group, "cells": cells})

    matrix: dict[str, Any] = {
        "generated": "2026-12-12T02:00:00Z",
        "counts": groups,
        "columns": columns,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
    }
    matrix["signatures"] = sup.matrix_signatures(matrix)
    (root / "matrix.json").write_text(json.dumps(matrix))

    cycle_dir = root / "camp-ops" / CYCLE
    cycle_dir.mkdir(parents=True, exist_ok=True)
    acc_file = cycle_dir / "acceptance.json"
    acc_file.write_text(json.dumps({"linked_receipt_ids": [receipt_id]}))
    state = {
        "cycle": CYCLE,
        "stages": {
            "acceptance": {
                "status": "COMPLETE",
                "output": acc_file.name,
                "sha256": sup.digest(acc_file.read_bytes()),
            }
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
    assert result["original_ten_certified"] is False
    assert result["programme_release_authority"] == "NONE_MATRIX_ONLY"
    assert result["programme_certified"] is False
    assert result["test_02_status"] == "NOT_READY"


def test_acceptance_linkage_rejects_tampered_evidence_or_missing_stage_link(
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

    # Restore file, test unlinked receipt id
    (tmp_path / ev_rel).write_bytes(b"acceptance-evidence-payload\n")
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


def _make_reg02_db(path: Path, rows: list[tuple[str, str]], *, fts5: bool = True) -> None:
    conn = sqlite3.connect(path)
    try:
        if fts5:
            conn.execute("CREATE VIRTUAL TABLE reg02_shadow USING fts5(record_id, content)")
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
    assert result["sample_query_hits"] == 1
    assert result["programme_certified"] is False
    assert result["test_02_status"] == "NOT_READY"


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
    with pytest.raises(sup.Blocked, match="not an FTS5"):
        obs.verify_reg02_shadow(
            plain_db, expected_records={"REG-02-A": sup.digest(b"original")}
        )


def test_phase_metrics_and_adaptive_rate_hysteresis(tmp_path: Path) -> None:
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

    up = obs.select_adaptive_rate(
        metrics, current_target=40, current_poll_seconds=60
    )
    assert up["direction"] == "scale_up"
    assert up["recommended_target"] == 50
    assert up["recommended_poll_seconds"] == 45
    assert up["read_only_recommendation"] is True

    # Low STEWARD headroom forces scale_down and clamps bounds.
    tight = obs.compute_phase_metrics(jdir, cycle=CYCLE, steward_age_seconds=80.0)
    down = obs.select_adaptive_rate(
        tight, current_target=10, current_poll_seconds=290
    )
    assert down["direction"] == "scale_down"
    assert down["recommended_target"] == 10
    assert down["recommended_poll_seconds"] == 300

    # Hysteresis deadband holds when headroom is moderate (30s) and zero errors.
    mid = obs.compute_phase_metrics(jdir, cycle=CYCLE, steward_age_seconds=60.0)
    hold = obs.select_adaptive_rate(
        mid, current_target=40, current_poll_seconds=60
    )
    assert hold["direction"] == "hold"
    assert hold["recommended_target"] == 40
    assert hold["recommended_poll_seconds"] == 60


def test_phase_metrics_detects_busy_and_orphan_intents(tmp_path: Path) -> None:
    jdir = tmp_path / "supervisor"
    journal = sup.Journal(jdir)
    journal.write("intent", CYCLE, {"attempt": "a1", "command": "batch"})
    journal.write("terminal", CYCLE, {"attempt": "a1", "exit": 75, "seconds": 2.0})
    journal.write("intent", CYCLE, {"attempt": "a2", "command": "batch"})

    metrics = obs.compute_phase_metrics(jdir, cycle=CYCLE)
    assert metrics["busy_rate"] == 1.0
    assert metrics["orphan_intents"] == 1

    rec = obs.select_adaptive_rate(
        metrics, current_target=40, current_poll_seconds=60
    )
    assert rec["direction"] == "scale_down"
    assert rec["recommended_target"] == 30
    assert rec["recommended_poll_seconds"] == 90


def test_preflight_cutover_verifies_without_mutation(tmp_path: Path) -> None:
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

    # Entrypoint hash matches custom expected_entry_sha256 while verify_cutover checks sup.ENTRY_SHA.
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
