from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from analytics.emit_selection import EMIT_FLAGS
from analytics.executive_workbook import emit_executive_workbook_from_pipeline
from scripts.ann_b_report_disclosure_parity import (
    ReportDisclosureParity,
    main,
    verify_report_disclosure_parity,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    capture_closed_native,
)


def make_bundle(root: Path, *, caveat: bool = True) -> ArtifactExpectation:
    root.mkdir()
    identity = ReceiptRunIdentity(
        config_sha256="a" * 64,
        engine_version="synthetic-test",
        git_sha="b" * 40,
        generated_at="2026-01-01T00:00:00+00:00",
        manifest_schema_version="1.0",
        validation_mode="strict",
        seed=17,
    )
    expected = ArtifactExpectation(
        run_identity=identity,
        invocation_config_sha256="c" * 64,
        artifact_paths=(
            "summary.json",
            "executive_workbook.xlsx",
            "kpis.json",
            "debt_result.json",
            "equity_distribution.json",
            "annual_rows.csv",
        ),
        emitters=tuple(
            ExpectedEmitter(
                flag=flag,
                source="explicit",
                planned_status="run" if flag == "emit_executive_workbook" else "off",
                artifact_paths=(
                    ("executive_workbook.xlsx",)
                    if flag == "emit_executive_workbook"
                    else ()
                ),
            )
            for flag in sorted(EMIT_FLAGS)
        ),
    )
    kpis = {
        "scenario_name": "fictional",
        "project_irr": 0.1,
        "equity_irr": 0.12,
        "project_npv": 15.0,
        "min_dscr": 1.4,
    }
    debt = {
        "timeline_periods": 3,
        "debt_outstanding": [100.0, 50.0, 0.0],
        "interest_total": [0.0, 5.0, 2.5],
        "raw_dscr_series": [None, 1.4, 1.5],
        "total_service": [1.0],
    }
    covenants = {
        "dscr_threshold": 1.25,
        "years_below_threshold": 0,
        "first_breach_year": None,
        "balloon_flag": False,
        "notes": "fictional",
    }
    equity = {
        "equity_summary": {
            "equity_irr_ranks_reliably": not caveat,
            "equity_cashflow_sign_changes": 2 if caveat else 1,
        }
    }
    plans = {
        e.flag: {"status": e.planned_status, "source": e.source}
        for e in expected.emitters
    }
    outcomes = {
        e.flag: {
            "planned_status": e.planned_status,
            "actual_status": (
                "succeeded" if e.planned_status == "run" else e.planned_status
            ),
            "source": e.source,
            "artifact_paths": [str(root / p) for p in e.artifact_paths],
        }
        for e in expected.emitters
    }
    summary = {
        "status": "success",
        "run_manifest": identity.model_dump(),
        "kpis": kpis,
        "annual_rows": [{"year": 1, "cfads_usd": 15.0}],
        "debt_result": debt,
        "scenario_result": {"debt_covenants": covenants},
        "equity_distribution": equity,
        "emitters": plans,
        "emitter_receipt": {
            "config_sha256": expected.invocation_config_sha256,
            "cli_exit_code": 0,
            "all_planned_succeeded": True,
            "full_output_coverage": False,
            "n_planned_run": 1,
            "n_succeeded": 1,
            "n_failed": 0,
            "n_not_run": 0,
            "n_off": len(EMIT_FLAGS) - 1,
            "shared_mc_object_id": None,
            "outcomes": outcomes,
        },
    }
    (root / "summary.json").write_text(json.dumps(summary))
    for key in ("kpis", "debt_result", "equity_distribution"):
        (root / (key + ".json")).write_text(json.dumps(summary[key]))
    (root / "annual_rows.csv").write_text("year,cfads_usd\n1,15.0\n")
    emit_executive_workbook_from_pipeline(summary, root / "executive_workbook.xlsx")
    return expected


def verify(root: Path, expected: ArtifactExpectation) -> ReportDisclosureParity:
    receipt = capture_closed_native(root, expected)
    return verify_report_disclosure_parity(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expected,
        receipt_origin="retrospective",
    )


@pytest.mark.parametrize("caveat", [True, False])
def test_actual_producer_disclosure_parity(tmp_path: Path, caveat: bool) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root, caveat=caveat)
    result = verify(root, expected)
    assert result.debt_periods == 3 and result.debt_cells == 12
    assert result.scenario_cells == 12 and result.covenant_cells == 5
    assert result.caveat_present is caveat
    assert result.excluded_unaligned_debt_series == ("total_service",)
    assert result.finance_eligible is False


@pytest.mark.parametrize(
    ("sheet", "cell", "value", "message"),
    [
        ("DebtService", "A2", 1, "period identity"),
        ("DebtService", "B2", 101, "DebtService period"),
        ("DebtService", "D2", 0, "DebtService period"),
        ("DebtService", "B1", "bogus", "DebtService header"),
        ("DebtService", "B2", "=100", "formula"),
        ("ScenarioSummary", "D2", "wrong caveat", "ScenarioSummary"),
        ("ScenarioSummary", "B2", 0.5, "ScenarioSummary"),
        ("ScenarioSummary", "A2", "other", "ScenarioSummary"),
        ("Ratios", "B3", 1.5, "Ratios"),
        ("Ratios", "A3", "bogus", "population"),
        ("Summary", "B6", "wrong caveat", "Summary"),
        ("Summary", "A1", "no hold", "HOLD"),
    ],
)
def test_rehashed_disclosure_tamper(
    tmp_path: Path, sheet: str, cell: str, value: Any, message: str
) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    path = root / "executive_workbook.xlsx"
    book = load_workbook(path)
    if sheet == "Summary" and cell == "B6":
        for row in book[sheet].iter_rows():
            if row[0].value == "equity_irr_caveat":
                cell = row[1].coordinate
                break
    book[sheet][cell] = value
    book.save(path)
    book.close()
    with pytest.raises(ArtifactReceiptError, match=message):
        verify(root, expected)


def test_missing_debt_row(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    path = root / "executive_workbook.xlsx"
    book = load_workbook(path)
    book["DebtService"].delete_rows(4)
    book.save(path)
    book.close()
    with pytest.raises(ArtifactReceiptError, match="shape"):
        verify(root, expected)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("timeline_periods", True, "unsupported debt timeline"),
        ("timeline_periods", 0, "unsupported debt timeline"),
        ("debt_outstanding", "wrong", "invalid debt series"),
    ],
)
def test_invalid_native_timeline(
    tmp_path: Path, key: str, value: Any, message: str
) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    path = root / "summary.json"
    data = json.loads(path.read_bytes())
    data["debt_result"][key] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ArtifactReceiptError, match=message):
        verify(root, expected)


def test_wrong_receipt_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path.resolve() / "out"
    expected = make_bundle(root)
    receipt = capture_closed_native(root, expected)
    with pytest.raises(ArtifactReceiptError, match="digest mismatch"):
        verify_report_disclosure_parity(
            root,
            receipt.canonical_bytes(),
            trusted_sha256="0" * 64,
            expected=expected,
            receipt_origin="retained",
        )
    rp = tmp_path / "receipt.json"
    ep = tmp_path / "expectation.json"
    rp.write_bytes(receipt.canonical_bytes())
    ep.write_text(expected.model_dump_json())
    monkeypatch.setattr(
        "sys.argv",
        [
            "ann_b_report_disclosure_parity",
            "--root",
            str(root),
            "--receipt",
            str(rp),
            "--expectation",
            str(ep),
            "--trusted-sha256",
            receipt.digest(),
            "--receipt-origin",
            "retained",
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["finance_eligible"] is False
