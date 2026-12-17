"""Read-only triage of historical DBPL native report outputs.

This is a recovery inventory, not a closed native receipt or acceptance gate.
It neither reconstructs missing producer receipts nor evaluates financial KPIs.
Use a quiescent, authorized artifact root; never pass a live writer's directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pymupdf
from openpyxl import load_workbook

from analytics.emit_selection import EMIT_FLAGS
from analytics.run_identity import RUN_IDENTITY_FIELDS
from app.reports.assembly_provenance import ASSEMBLY_PROVENANCE_ATTACHMENT

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        CohortPairReceipt,
        ReceiptRunIdentity,
        capture_cohort_pair,
    )
else:
    from verify_native_artifact_receipt import (
        CohortPairReceipt,
        ReceiptRunIdentity,
        capture_cohort_pair,
    )


_WB = "executive_workbook.xlsx"
_PDF = "lender_report.pdf"
_PAIR = "executive_workbook.pair.json"
_RISK = "capital_risk_report.producer.json"
_WB_PRODUCER = "executive_workbook.producer.json"
_BASE_SHEETS = {
    "Summary",
    "Cashflow",
    "DebtService",
    "Ratios",
    "ScenarioSummary",
    "Manifest",
}
_MC_SHEETS = {"MC_Risk", "MC_Population"}
_STATES = {"succeeded", "failed", "not_run", "off"}


class RecoveryAuditError(ValueError):
    """A historical inventory cannot safely be interpreted."""


def _file(root: Path, name: str) -> Path | None:
    # Never follow artifact paths declared in a historical summary.
    path = root / name
    if path.is_symlink():
        raise RecoveryAuditError("symlink in native inventory")
    if not path.exists():
        return None
    if not path.is_file():
        raise RecoveryAuditError("native artifact is not a regular file")
    return path


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RecoveryAuditError("expected JSON object")
    return value


def _outcomes(
    summary: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, int], bool, bool]:
    receipt = _object(summary.get("emitter_receipt"))
    outcomes = _object(receipt.get("outcomes"))
    if set(outcomes) != set(EMIT_FLAGS):
        raise RecoveryAuditError("emitter universe differs from canonical plan")
    states: Counter[str] = Counter()
    planned = 0
    for item in outcomes.values():
        row = _object(item)
        actual = row.get("actual_status")
        intent = row.get("planned_status")
        if (
            not isinstance(actual, str)
            or not isinstance(intent, str)
            or actual not in _STATES
            or intent not in {"run", "off", "not_run"}
        ):
            raise RecoveryAuditError("unsupported emitter disposition")
        if (intent == "run" and actual not in {"succeeded", "failed"}) or (
            intent != "run" and actual != intent
        ):
            raise RecoveryAuditError("emitter plan and outcome disagree")
        states[actual] += 1
        planned += int(intent == "run")
    counts = {key: states[key] for key in sorted(_STATES)}
    declared = {"n_planned_run": planned, **{("n_" + k): v for k, v in counts.items()}}
    if any(
        type(receipt.get(k)) is not int or receipt[k] != v for k, v in declared.items()
    ):
        raise RecoveryAuditError("emitter counters disagree")
    all_planned = counts["failed"] == 0 and counts["succeeded"] == planned
    if type(receipt.get("cli_exit_code")) is not int:
        raise RecoveryAuditError("invalid emitter exit code")
    full = receipt.get("cli_exit_code") == 0 and counts["succeeded"] == len(EMIT_FLAGS)
    if (
        receipt.get("all_planned_succeeded") is not all_planned
        or receipt.get("full_output_coverage") is not full
    ):
        raise RecoveryAuditError("emitter coverage declaration disagrees")
    return outcomes, counts, all_planned, full


def _pair_state(
    root: Path, summary: dict[str, Any], outcomes: dict[str, Any], sheets: set[str]
) -> str:
    wb = _object(outcomes["emit_executive_workbook"])
    risk = _object(outcomes["emit_capital_risk_report"])
    paths = {name: _file(root, name) for name in (_PAIR, _RISK, _WB_PRODUCER)}
    any_sidecar = any(paths.values())
    info = summary.get("mc_artifact_pair")
    has_binding = bool(wb.get("cohort_content_id") or wb.get("mc_object_id"))
    if wb["actual_status"] != "succeeded":
        return (
            "inconsistent"
            if sheets or any_sidecar or info is not None
            else "not_emitted"
        )
    if not sheets:
        return "incomplete"
    if (
        not any_sidecar
        and info is None
        and not has_binding
        and not (_MC_SHEETS & sheets)
    ):
        return (
            "deterministic_workbook_unpaired"
            if _BASE_SHEETS <= sheets
            else "incomplete"
        )
    if (
        not all(paths.values())
        or not isinstance(info, dict)
        or not _MC_SHEETS <= sheets
    ):
        return "incomplete"
    try:
        pair_path = paths[_PAIR]
        risk_path = paths[_RISK]
        wb_producer_path = paths[_WB_PRODUCER]
        assert (
            pair_path is not None
            and risk_path is not None
            and wb_producer_path is not None
        )
        raw = pair_path.read_bytes()
        pair = CohortPairReceipt.model_validate_json(raw)
        expected = pair.expectation
        manifest = _object(summary.get("run_manifest"))
        if not set(RUN_IDENTITY_FIELDS) <= manifest.keys():
            return "inconsistent"
        identity = ReceiptRunIdentity.model_validate(
            {key: manifest[key] for key in RUN_IDENTITY_FIELDS}
        )
        if (
            not has_binding
            or expected.run_identity != identity
            or _object(summary.get("emitter_receipt")).get("shared_cohort_content_id")
            != expected.cohort_content_id
            or wb.get("cohort_content_id") != expected.cohort_content_id
            or risk.get("actual_status") != "succeeded"
            or risk.get("cohort_content_id") != expected.cohort_content_id
            or not wb.get("mc_object_id")
            or wb.get("mc_object_id") != risk.get("mc_object_id")
            or expected.producer_receipt_path != _RISK
            or expected.html_path != "capital_risk_report.html"
            or expected.workbook_path != _WB
            or info.get("cohort_content_id") != expected.cohort_content_id
            or info.get("pair_receipt_sha256") != _digest(raw)
            or info.get("producer_receipt_sha256") != _digest(risk_path.read_bytes())
            or info.get("workbook_receipt_sha256")
            != _digest(wb_producer_path.read_bytes())
            or info.get("workbook_sha256") != expected.workbook_sha256
            or raw != pair.canonical_bytes()
        ):
            return "inconsistent"
        # Candidate-derived expectation deliberately establishes internal consistency only.
        # Do not call this independently trusted verification or closed-pair admission.
        actual = capture_cohort_pair(root, expected)
        return "paired_internal_match" if actual == pair else "inconsistent"
    except (ValueError, OSError, RuntimeError):
        return "inconsistent"


def audit_recovery(
    root: Path, *, expected_summary_sha256: str | None = None
) -> dict[str, Any]:
    """Inventory only fixed native files; no report/financial/release qualification."""
    if not root.is_dir() or root.is_symlink():
        raise RecoveryAuditError("artifact root must be a real directory")
    summary_path = _file(root, "summary.json")
    if summary_path is None:
        raise RecoveryAuditError("native summary is absent")
    raw = summary_path.read_bytes()
    summary_digest = _digest(raw)
    if (
        expected_summary_sha256 is not None
        and expected_summary_sha256 != summary_digest
    ):
        raise RecoveryAuditError("independently supplied summary digest mismatch")
    summary = _object(json.loads(raw))
    outcomes, counts, all_planned, full = _outcomes(summary)
    wb_path = _file(root, _WB)
    sheets: set[str] = set()
    if wb_path is not None:
        wb = load_workbook(wb_path, read_only=True, data_only=False)
        try:
            sheets = set(wb.sheetnames)
        finally:
            wb.close()
    pdf_path = _file(root, _PDF)
    pages: int | None = None
    provenance = False
    if pdf_path is not None:
        with pymupdf.open(pdf_path) as document:
            pages = document.page_count
            provenance = ASSEMBLY_PROVENANCE_ATTACHMENT in document.embfile_names()
    lender = summary.get("lender_report")
    readiness = isinstance(lender, dict) and isinstance(
        lender.get("evidence_readiness"), dict
    )
    return {
        "schema": "dutchbay.report-writer.recovery-inventory.v1",
        "summary_sha256": summary_digest,
        "summary_pin_matched": True if expected_summary_sha256 is not None else None,
        "emitter_counts": counts,
        "all_planned_succeeded": all_planned,
        "full_output_coverage": full,
        "workbook_sheet_count": len(sheets),
        "mc_sheet_count": len(sheets & _MC_SHEETS),
        "workbook_pair_state": _pair_state(root, summary, outcomes, sheets),
        "pdf_page_count": pages,
        "assembly_provenance_attachment_present": provenance,
        "evidence_readiness_receipt_present": readiness,
        "qualification": "not_evaluated",
        "report_go": False,
        "release_authorized": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--expected-summary-sha256")
    args = parser.parse_args()
    try:
        result = audit_recovery(
            args.root, expected_summary_sha256=args.expected_summary_sha256
        )
    except (RecoveryAuditError, OSError, ValueError) as exc:
        parser.exit(2, f"Recovery inventory refused: {type(exc).__name__}\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
