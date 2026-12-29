"""End-to-end tests for internal risk-debt and joint-SPV emitters and CLI (#2019, #2020)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf
from openpyxl import load_workbook

from analytics.cli import cli_capital_structure_optimize_hydra as risk_cli
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.joint_spv_emit import emit_joint_spv_from_pipeline
from app.reports.risk_debt_emit import emit_risk_debt_from_pipeline

_SCENARIO = "scenarios/dutchbay_lendercase_2025Q4.yaml"


def _cohort_payload(tag: str, values: tuple[float, ...]) -> dict[str, Any]:
    return {
        "columns": [
            {
                "name": "fx.annual_depr",
                "unit": "fraction",
                "transformation": "realized",
            }
        ],
        "rows": [
            {"identity": f"{tag}-{idx}", "drivers": [val]}
            for idx, val in enumerate(values)
        ],
        "distribution_digest": "a" * 64,
        "stream_identity": f"stream-{tag}",
        "sampling_design": "iid",
    }


def _verify_manifest(annexure_dir: Path, expected_receipt_sha256: str) -> None:
    manifest = json.loads((annexure_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["receipt_sha256"] == expected_receipt_sha256
    assert "#1110" in manifest["non_reliance_notice"]
    assert "v15.6.1" in manifest["non_reliance_notice"]
    assert "F-5" not in manifest["non_reliance_notice"]
    for name, expected_hash in manifest["files"].items():
        actual_hash = hashlib.sha256((annexure_dir / name).read_bytes()).hexdigest()
        assert actual_hash == expected_hash


def _emit_risk(req_path: Path, out_dir: Path, manifest_sha: str) -> dict[str, Any]:
    """Invoke the #2040 pipeline-level risk-debt emitter with a minimal config/result."""
    return emit_risk_debt_from_pipeline(
        {"risk_debt_request": str(req_path), "risk_debt_annexure_dir": str(out_dir)},
        _SCENARIO,
        {"run_manifest": {"config_sha256": manifest_sha}},
    )


def test_emit_risk_debt_from_pipeline_and_hydra_cli_create_real_annexures(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise emit_risk_debt_from_pipeline, Hydra CLI mode=model_risk_debt, and DBPL/XLSX/CASPER."""
    cfg = load_scenario_config(_SCENARIO)
    manifest_sha = config_sha256(evaluated_scenario_config(cfg))

    req_path = tmp_path / "risk_request.json"
    req_path.write_text(
        json.dumps(
            {
                "cohort": _cohort_payload("in", (0.03, 0.05)),
                "alternatives": [
                    {"key": "gear_25", "maximum_gearing": 0.25},
                    {"key": "gear_35", "maximum_gearing": 0.35},
                ],
                "dscr_floor": 1.15,
                "risk_cap": {"numerator": 1, "denominator": 2},
                "holdout": _cohort_payload("hold", (0.04, 0.06)),
                "confidence": 0.90,
            }
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "risk_annexures"
    summary = _emit_risk(req_path, out_dir, manifest_sha)
    assert len(summary["receipt_sha256"]) == 64
    assert "#1110" in summary["non_reliance_notice"]
    assert "v15.6.1" in summary["non_reliance_notice"]
    assert "F-5" not in summary["non_reliance_notice"]
    assert summary["basis"] == "committed_model_usd_equivalent_not_authenticated_native"
    assert (out_dir / "risk-debt.xlsx").exists()
    assert (out_dir / "risk-debt-casper.json").exists()
    html_files = list(out_dir.glob("*.html"))
    assert html_files, "expected DBPL HTML output from emit_internal_risk_debt_dbpl"
    html_text = html_files[0].read_text(encoding="utf-8")
    assert "#1110" in html_text and "v15.6.1" in html_text
    assert "F-5" not in html_text
    pdf_files = list(out_dir.glob("*.pdf"))
    assert pdf_files, "expected DBPL PDF output from emit_internal_risk_debt_dbpl"
    assert pdf_files[0].read_bytes().startswith(b"%PDF-")
    assert {p.name for p in out_dir.iterdir()} == {
        "risk-debt.xlsx",
        "risk-debt-casper.json",
        "risk-debt.html",
        "risk-debt.pdf",
        "manifest.json",
    }
    _verify_manifest(out_dir, summary["receipt_sha256"])

    # Non-overwrite guard
    with pytest.raises(FileExistsError, match="already exists"):
        _emit_risk(req_path, out_dir, manifest_sha)

    # Manifest mismatch guard
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        _emit_risk(req_path, tmp_path / "risk_annexures_bad", "0" * 64)

    # Direct Hydra CLI entrypoint (mode=model_risk_debt)
    cli_dir = tmp_path / "cli_risk_annexures"
    risk_cli.main.__wrapped__(
        OmegaConf.create(
            {
                "config": _SCENARIO,
                "mode": "model_risk_debt",
                "risk_request": str(req_path),
                "risk_annexure_dir": str(cli_dir),
                "constraints": None,
            }
        )
    )
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["receipt_sha256"] == summary["receipt_sha256"]
    assert (cli_dir / "risk-debt.xlsx").exists()
    _verify_manifest(cli_dir, cli_out["receipt_sha256"])


def test_emit_joint_spv_from_pipeline_creates_real_workbook_casper_dbpl_and_guards(
    tmp_path: Path,
) -> None:
    """Exercise emit_joint_spv_from_pipeline, workbook, CASPER, DBPL, and non-overwrite/manifest guards."""
    cfg = load_scenario_config(_SCENARIO)
    manifest_sha = config_sha256(evaluated_scenario_config(cfg))
    digest = resolved_config_sha256(cfg)

    req_path = tmp_path / "joint_request.json"
    req_path.write_text(
        json.dumps(
            {
                "config_b": _SCENARIO,
                "columns": [
                    {
                        "name": "a",
                        "owner": "A",
                        "unit": "fraction",
                        "transformation": "realized",
                        "source": "test",
                    },
                    {
                        "name": "b",
                        "owner": "B",
                        "unit": "fraction",
                        "transformation": "realized",
                        "source": "test",
                    },
                ],
                "bindings": [
                    {
                        "entity": "A",
                        "scenario_digest": digest,
                        "fields": [["fx.annual_depr", "a"]],
                    },
                    {
                        "entity": "B",
                        "scenario_digest": digest,
                        "fields": [["fx.annual_depr", "b"]],
                    },
                ],
                "fields": [
                    {
                        "entity": "A",
                        "path": "fx.annual_depr",
                        "unit": "fraction",
                        "lower": 0.02,
                        "upper": 0.12,
                    },
                    {
                        "entity": "B",
                        "path": "fx.annual_depr",
                        "unit": "fraction",
                        "lower": 0.02,
                        "upper": 0.12,
                    },
                ],
                "rows": [[0.03, 0.04], [0.05, 0.06]],
                "source": "deterministic_joint_test",
                "floor_a": 1.15,
                "floor_b": 1.15,
                "dependence": None,
            }
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "joint_annexures"
    summary = emit_joint_spv_from_pipeline(
        _SCENARIO,
        str(req_path),
        out_dir,
        expected_manifest_config_sha256=manifest_sha,
    )
    assert len(summary["receipt_sha256"]) == 64
    assert "#1110" in summary["non_reliance_notice"]
    assert "v15.6.1" in summary["non_reliance_notice"]
    assert "F-5" not in summary["non_reliance_notice"]
    assert (out_dir / "joint-spv.xlsx").exists()
    assert (out_dir / "joint-spv.json").exists()
    assert (out_dir / "joint-spv-casper.json").exists()
    html_files = list(out_dir.glob("*.html"))
    assert html_files, "expected DBPL HTML output from emit_internal_joint_spv_dbpl"
    html_text = html_files[0].read_text(encoding="utf-8")
    assert "#1110" in html_text and "v15.6.1" in html_text
    assert "F-5" not in html_text
    pdf_files = list(out_dir.glob("*.pdf"))
    assert pdf_files, "expected DBPL PDF output from emit_internal_joint_spv_dbpl"
    assert pdf_files[0].read_bytes().startswith(b"%PDF-")
    assert {p.name for p in out_dir.iterdir()} == {
        "joint-spv.xlsx",
        "joint-spv-casper.json",
        "joint-spv.html",
        "joint-spv.pdf",
        "manifest.json",
        "joint-spv.json",
    }

    wb = load_workbook(out_dir / "joint-spv.xlsx")
    assert "JointSPV" in wb.sheetnames
    casper = json.loads((out_dir / "joint-spv-casper.json").read_text(encoding="utf-8"))
    assert "internal_joint_spv" in casper["metadata"]
    _verify_manifest(out_dir, summary["receipt_sha256"])

    # Non-overwrite guard
    with pytest.raises(FileExistsError, match="already exists"):
        emit_joint_spv_from_pipeline(
            _SCENARIO,
            str(req_path),
            out_dir,
            expected_manifest_config_sha256=manifest_sha,
        )

    # Manifest mismatch guard
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        emit_joint_spv_from_pipeline(
            _SCENARIO,
            str(req_path),
            tmp_path / "joint_annexures_bad",
            expected_manifest_config_sha256="0" * 64,
        )
