"""Synthetic historical inventory recovery; no production report execution."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from openpyxl import Workbook

from analytics.emit_selection import EMIT_FLAGS
from app.reports.assembly_provenance import ASSEMBLY_PROVENANCE_ATTACHMENT
from scripts.report_writer_recovery_audit import RecoveryAuditError, audit_recovery
from scripts.verify_native_artifact_receipt import (
    CohortPairExpectation,
    capture_cohort_pair,
)
from tests.app import test_native_artifact_receipt_2170 as native_fixture

pair_example = native_fixture.pair_example

_BASE = ("Summary", "Cashflow", "DebtService", "Ratios", "ScenarioSummary", "Manifest")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _summary() -> dict[str, Any]:
    selected = {
        "emit_executive_workbook",
        "emit_capital_risk_report",
        "emit_lender_report",
    }
    omitted = {key: "not_run" for key in EMIT_FLAGS}
    omitted["emit_grid_screen"] = "off"
    return {
        "status": "success",
        "emitter_receipt": {
            "cli_exit_code": 0,
            "n_planned_run": 3,
            "n_succeeded": 3,
            "n_failed": 0,
            "n_not_run": len(EMIT_FLAGS) - 4,
            "n_off": 1,
            "all_planned_succeeded": True,
            "full_output_coverage": False,
            "outcomes": {
                key: {
                    "planned_status": "run" if key in selected else omitted[key],
                    "actual_status": "succeeded" if key in selected else omitted[key],
                    "artifact_paths": ["/private/do-not-follow"],
                }
                for key in EMIT_FLAGS
            },
        },
        "lender_report": {},
    }


def _write_summary(root: Path, summary: dict[str, Any]) -> Path:
    p = root / "summary.json"
    p.write_text(json.dumps(summary))
    return p


def _workbook(root: Path, sheets: tuple[str, ...] = _BASE) -> None:
    wb = Workbook()
    assert wb.active is not None
    wb.active.title = sheets[0]
    for sheet in sheets[1:]:
        wb.create_sheet(sheet)
    wb.save(root / "executive_workbook.xlsx")
    wb.close()


def _pdf(root: Path, *, attached: bool = False) -> None:
    with pymupdf.open() as doc:
        doc.new_page()
        if attached:
            doc.embfile_add(ASSEMBLY_PROVENANCE_ATTACHMENT, b"synthetic presence only")
        doc.save(root / "lender_report.pdf")


def test_deterministic_scope_and_held_markers(tmp_path: Path) -> None:
    summary = _summary()
    path = _write_summary(tmp_path, summary)
    _workbook(tmp_path)
    _pdf(tmp_path)
    result = audit_recovery(tmp_path, expected_summary_sha256=_sha(path))
    assert result["summary_pin_matched"] is True
    assert result["workbook_pair_state"] == "deterministic_workbook_unpaired"
    assert result["workbook_sheet_count"] == 6
    assert result["mc_sheet_count"] == 0
    assert result["all_planned_succeeded"] is True
    assert result["full_output_coverage"] is False
    assert result["pdf_page_count"] == 1
    assert not result["assembly_provenance_attachment_present"]
    assert not result["evidence_readiness_receipt_present"]
    assert result["qualification"] == "not_evaluated"
    assert result["report_go"] is result["release_authorized"] is False
    assert "/private/" not in json.dumps(result)


def test_attachment_and_readiness_are_presence_only(tmp_path: Path) -> None:
    summary = _summary()
    summary["lender_report"]["evidence_readiness"] = {"private": "do not disclose"}
    _write_summary(tmp_path, summary)
    _workbook(tmp_path)
    _pdf(tmp_path, attached=True)
    result = audit_recovery(tmp_path)
    assert result["assembly_provenance_attachment_present"]
    assert result["evidence_readiness_receipt_present"]
    assert result["summary_pin_matched"] is None
    assert result["qualification"] == "not_evaluated"
    assert "do not disclose" not in json.dumps(result)


@pytest.mark.parametrize("mode", ["counter", "coverage", "plan", "flag", "pin"])
def test_refusal_for_inconsistent_summary(tmp_path: Path, mode: str) -> None:
    s = _summary()
    r = s["emitter_receipt"]
    if mode == "counter":
        r["n_succeeded"] = 4
    elif mode == "coverage":
        r["full_output_coverage"] = True
    elif mode == "plan":
        r["outcomes"]["emit_executive_workbook"]["planned_status"] = "off"
    elif mode == "flag":
        r["outcomes"].pop("emit_executive_workbook")
    _write_summary(tmp_path, s)
    with pytest.raises(RecoveryAuditError):
        audit_recovery(
            tmp_path, expected_summary_sha256="0" * 64 if mode == "pin" else None
        )


@pytest.mark.parametrize(
    "mode",
    [
        "missing_workbook",
        "partial_mc",
        "missing_sidecar",
        "claimed_pair",
        "truncated_base",
    ],
)
def test_incomplete_pair_never_invented(tmp_path: Path, mode: str) -> None:
    summary = _summary()
    if mode != "missing_workbook":
        sheets = {"partial_mc": (*_BASE, "MC_Risk"), "truncated_base": ("Summary",)}
        _workbook(tmp_path, sheets.get(mode, _BASE))
    if mode == "missing_sidecar":
        (tmp_path / "capital_risk_report.producer.json").write_text("{}")
    if mode == "claimed_pair":
        summary["mc_artifact_pair"] = {}
    _write_summary(tmp_path, summary)
    assert audit_recovery(tmp_path)["workbook_pair_state"] == "incomplete"


def test_symlink_refused(tmp_path: Path) -> None:
    actual = tmp_path / "actual.json"
    actual.write_text(json.dumps(_summary()))
    (tmp_path / "summary.json").symlink_to(actual)
    with pytest.raises(RecoveryAuditError, match="symlink"):
        audit_recovery(tmp_path)


@pytest.mark.parametrize("native_capex", [False, True])
def test_pair_canonical_capture_and_mutation(
    pair_example: tuple[Path, Any], native_capex: bool
) -> None:
    root, prior = pair_example
    # Adapt the existing synthetic canonical fixture to the native DBPL filenames.
    (root / prior.html_path).rename(root / "capital_risk_report.html")
    (root / prior.workbook_path).rename(root / "executive_workbook.xlsx")
    producer = json.loads((root / prior.producer_receipt_path).read_text())
    producer["artifact"]["path"] = "capital_risk_report.html"
    risk_path = root / "capital_risk_report.producer.json"
    risk_path.write_text(json.dumps(producer))
    expected = CohortPairExpectation.model_validate(
        {
            **prior.model_dump(),
            "html_path": "capital_risk_report.html",
            "workbook_path": "executive_workbook.xlsx",
            "producer_receipt_path": risk_path.name,
            "producer_receipt_sha256": _sha(risk_path),
        }
    )
    pair_path = root / "executive_workbook.pair.json"
    pair_path.write_bytes(capture_cohort_pair(root, expected).canonical_bytes())
    wb_receipt = root / "executive_workbook.producer.json"
    wb_receipt.write_text('{"fixture":"digest only, no closed-pair admission"}')
    summary = _summary()
    summary["run_manifest"] = expected.run_identity.model_dump()
    if native_capex:
        summary["run_manifest"]["native_capex"] = {"fixture": "additive provenance"}
    for name in (
        "emit_executive_workbook",
        "emit_capital_risk_report",
        "emit_lender_report",
    ):
        summary["emitter_receipt"]["outcomes"][name].update(
            cohort_content_id=expected.cohort_content_id, mc_object_id="fixture"
        )
    summary["emitter_receipt"]["shared_cohort_content_id"] = expected.cohort_content_id
    summary["mc_artifact_pair"] = {
        "cohort_content_id": expected.cohort_content_id,
        "pair_receipt_sha256": _sha(pair_path),
        "producer_receipt_sha256": _sha(risk_path),
        "workbook_receipt_sha256": _sha(wb_receipt),
        "workbook_sha256": expected.workbook_sha256,
    }
    _write_summary(root, summary)
    result = audit_recovery(root)
    assert result["workbook_pair_state"] == "paired_internal_match"
    assert result["summary_pin_matched"] is None
    assert result["qualification"] == "not_evaluated"
    manifest = summary["run_manifest"]
    manifest["config_sha256"] = "0" * 64
    _write_summary(root, summary)
    assert audit_recovery(root)["workbook_pair_state"] == "inconsistent"
    manifest["config_sha256"] = expected.run_identity.config_sha256
    del manifest["seed"]
    _write_summary(root, summary)
    assert audit_recovery(root)["workbook_pair_state"] == "inconsistent"
    manifest["seed"] = expected.run_identity.seed
    _write_summary(root, summary)
    (root / "capital_risk_report.html").write_bytes(b"mutated")
    assert audit_recovery(root)["workbook_pair_state"] == "inconsistent"


def test_missing_summary_and_non_emitted_workbook(tmp_path: Path) -> None:
    with pytest.raises(RecoveryAuditError, match="summary is absent"):
        audit_recovery(tmp_path)
    summary = _summary()
    receipt = summary["emitter_receipt"]
    receipt["outcomes"]["emit_executive_workbook"].update(
        planned_status="not_run", actual_status="not_run"
    )
    receipt["n_planned_run"] -= 1
    receipt["n_succeeded"] -= 1
    receipt["n_not_run"] += 1
    _write_summary(tmp_path, summary)
    assert audit_recovery(tmp_path)["workbook_pair_state"] == "not_emitted"
    _workbook(tmp_path)
    assert audit_recovery(tmp_path)["workbook_pair_state"] == "inconsistent"
