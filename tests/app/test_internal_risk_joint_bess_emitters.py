"""Real unstubbed integration tests for internal risk-debt, joint-SPV, and shared-BESS emitters."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from omegaconf import OmegaConf

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.joint_spv_emit import run_internal_joint_spv
from app.reports.risk_debt_emit import _parse_constraints, _run_model_risk_debt
from app.reports.shared_bess_emit import run_internal_shared_bess

SCENARIO = "scenarios/dutchbay_lendercase_2025Q4.yaml"


def _scenario_digest() -> str:
    return config_sha256(evaluated_scenario_config(load_scenario_config(SCENARIO)))


def _assert_manifest_parity(directory: Path, expected_files: set[str]) -> None:
    assert {p.name for p in directory.iterdir() if p.is_file()} == expected_files
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert set(manifest["files"]) == expected_files - {"manifest.json"}
    for fname, digest in manifest["files"].items():
        assert hashlib.sha256((directory / fname).read_bytes()).hexdigest() == digest


def test_run_model_risk_debt_and_replay_selected_holdout_real_annexures(
    tmp_path: Path,
) -> None:
    digest = _scenario_digest()
    req = {
        "cohort": {
            "columns": [
                {
                    "name": "fx.annual_depr",
                    "unit": "fraction",
                    "transformation": "realized",
                }
            ],
            "rows": [
                {"identity": "t1", "drivers": [0.03]},
                {"identity": "t2", "drivers": [0.035]},
            ],
            "distribution_digest": "a" * 64,
            "stream_identity": "synthetic-train",
            "sampling_design": "iid",
        },
        "alternatives": [
            {"key": "base", "maximum_gearing": 0.70},
        ],
        "dscr_floor": 1.0,
        "risk_cap": {"numerator": 1, "denominator": 2},
        "holdout": {
            "columns": [
                {
                    "name": "fx.annual_depr",
                    "unit": "fraction",
                    "transformation": "realized",
                }
            ],
            "rows": [
                {"identity": "h1", "drivers": [0.031]},
                {"identity": "h2", "drivers": [0.036]},
            ],
            "distribution_digest": "a" * 64,
            "stream_identity": "synthetic-holdout",
            "sampling_design": "iid",
        },
        "confidence": 0.95,
    }
    req_path = tmp_path / "risk_debt_request.json"
    req_path.write_text(json.dumps(req), encoding="utf-8")
    out_dir = tmp_path / "risk_out"
    constraints = _parse_constraints(
        OmegaConf.create([{"key": "min_dscr_period", "minimum": 1.0}])
    )

    payload = _run_model_risk_debt(
        SCENARIO,
        str(req_path),
        constraints,
        out_dir,
        expected_manifest_config_sha256=digest,
    )
    assert payload["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert payload["selected"]["key"] == "base"
    assert payload["holdout"] is not None
    assert payload["holdout"]["score"]["key"] == "base"
    assert payload["internal_annexures"] == str(out_dir)

    _assert_manifest_parity(
        out_dir,
        {
            "risk-debt.xlsx",
            "risk-debt-casper.json",
            "risk-debt.html",
            "risk-debt.pdf",
            "manifest.json",
        },
    )
    assert (out_dir / "risk-debt.pdf").read_bytes().startswith(b"%PDF-")

    with pytest.raises(FileExistsError):
        _run_model_risk_debt(
            SCENARIO,
            str(req_path),
            constraints,
            out_dir,
            expected_manifest_config_sha256=digest,
        )
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        _run_model_risk_debt(
            SCENARIO,
            str(req_path),
            constraints,
            tmp_path / "risk_bad",
            expected_manifest_config_sha256="0" * 64,
        )


def test_run_internal_joint_spv_real_annexures(tmp_path: Path) -> None:
    digest = _scenario_digest()
    req = {
        "config_b": SCENARIO,
        "columns": [
            {
                "name": "a",
                "owner": "A",
                "unit": "fraction",
                "transformation": "realized",
                "source": "synthetic",
            },
            {
                "name": "b",
                "owner": "B",
                "unit": "fraction",
                "transformation": "realized",
                "source": "synthetic",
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
        "rows": [[0.03, 0.035], [0.035, 0.03]],
        "source": "synthetic balanced realizations",
        "floor_a": 1.1,
        "floor_b": 1.1,
        "dependence": None,
    }
    req_path = tmp_path / "joint_spv_request.json"
    req_path.write_text(json.dumps(req), encoding="utf-8")
    out_dir = tmp_path / "joint_out"

    summary = run_internal_joint_spv(
        SCENARIO,
        str(req_path),
        out_dir,
        expected_manifest_config_sha256=digest,
    )
    assert summary["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert summary["directory"] == str(out_dir)

    _assert_manifest_parity(
        out_dir,
        {
            "joint-spv.xlsx",
            "joint-spv.json",
            "joint-spv-casper.json",
            "joint-spv.html",
            "joint-spv.pdf",
            "manifest.json",
        },
    )
    assert (out_dir / "joint-spv.pdf").read_bytes().startswith(b"%PDF-")
    casper = json.loads((out_dir / "joint-spv-casper.json").read_text(encoding="utf-8"))
    assert (
        casper["metadata"]["internal_joint_spv"]["receipt_sha256"]
        == summary["receipt_sha256"]
    )
    wb = openpyxl.load_workbook(out_dir / "joint-spv.xlsx", read_only=True)
    try:
        assert "JointSPV" in wb.sheetnames
    finally:
        wb.close()

    with pytest.raises(FileExistsError):
        run_internal_joint_spv(
            SCENARIO,
            str(req_path),
            out_dir,
            expected_manifest_config_sha256=digest,
        )
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        run_internal_joint_spv(
            SCENARIO,
            str(req_path),
            tmp_path / "joint_bad",
            expected_manifest_config_sha256="0" * 64,
        )


def _shared_bess_request_payload() -> dict[str, Any]:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    hour = timedelta(hours=1)
    n = 2
    return {
        "asset_identity": "bess_unit",
        "dispatch": {
            "sizing": {"power_mw": 10, "duration_h": 4},
            "timestamps_utc": [(start + i * hour).isoformat() for i in range(n)],
            "step_h": 1,
            "wind_generation_mwh": [6, 0],
            "solar_generation_mwh": [4, 0],
            "dispatch_instruction_mw": [-5, 2],
            "poc_limit_mw": [20, 20],
            "wind_outage": [False, False],
            "solar_outage": [False, False],
            "bess_outage": [False, False],
            "poc_outage": [False, False],
            "charge_source": ["renewable", "none"],
            "charge_efficiency": 0.8,
            "discharge_efficiency": 0.5,
            "soh_fraction": 1,
            "minimum_soc_fraction": 0,
            "maximum_soc_fraction": 1,
            "initial_soc_fraction": 0.5,
            "final_soc_fraction": 0.5,
            "poc_flow_basis": "gross_sum",
            "allocation_policy": "charge_then_generation_then_discharge",
            "tariff_terms": "synthetic",
            "ld_terms": "not admitted",
            "provenance": "synthetic periodic dispatch",
        },
        "reserves": [
            {
                "firming_dc_mwh": "1",
                "frequency_dc_mwh": "1",
                "absorption_dc_mwh": "1",
            },
            {
                "firming_dc_mwh": "1",
                "frequency_dc_mwh": "1",
                "absorption_dc_mwh": "1",
            },
        ],
        "terms": {
            "source": "declared",
            "currency": "LKR",
            "model": "energy_tariff",
            "export_rate": "45",
            "grid_charge_rate": "20",
            "renewable_charge_rate": "10",
            "revenue_a_bps": 3000,
            "charge_a_bps": 7000,
        },
        "external_costs": [
            {
                "asset_identity": "bess_unit",
                "source": "declared",
                "settlement_identity": "opex-1",
                "settlement_date": "2026-01-01",
                "currency": "LKR",
                "kind": "opex",
                "minor_units": 101,
                "a_bps": 5000,
                "b_bps": 5000,
            }
        ],
        "operating_year": None,
        "benchmark": None,
    }


def test_run_internal_shared_bess_real_annexures(tmp_path: Path) -> None:
    digest = _scenario_digest()
    req_path = tmp_path / "shared_bess_request.json"
    req_path.write_text(json.dumps(_shared_bess_request_payload()), encoding="utf-8")
    out_dir = tmp_path / "bess_out"

    summary = run_internal_shared_bess(
        SCENARIO,
        str(req_path),
        out_dir,
        expected_manifest_config_sha256=digest,
    )
    assert summary["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert summary["directory"] == str(out_dir)

    _assert_manifest_parity(
        out_dir,
        {
            "shared-bess.xlsx",
            "shared-bess.json",
            "shared-bess-casper.json",
            "shared-bess.html",
            "shared-bess.pdf",
            "manifest.json",
        },
    )
    assert (out_dir / "shared-bess.pdf").read_bytes().startswith(b"%PDF-")
    casper = json.loads(
        (out_dir / "shared-bess-casper.json").read_text(encoding="utf-8")
    )
    assert (
        casper["metadata"]["internal_shared_bess"]["receipt_sha256"]
        == summary["receipt_sha256"]
    )
    wb = openpyxl.load_workbook(out_dir / "shared-bess.xlsx", read_only=True)
    try:
        assert "SharedBESS" in wb.sheetnames
    finally:
        wb.close()

    with pytest.raises(FileExistsError):
        run_internal_shared_bess(
            SCENARIO,
            str(req_path),
            out_dir,
            expected_manifest_config_sha256=digest,
        )
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        run_internal_shared_bess(
            SCENARIO,
            str(req_path),
            tmp_path / "bess_bad",
            expected_manifest_config_sha256="0" * 64,
        )


def test_unstubbed_pipeline_emit_joint_spv_and_shared_bess_error_and_manifest_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import run_full_pipeline_v14 as rfp

    digest = _scenario_digest()

    def _fake_engine(
        *, config: Any, validation_mode: Any, validation_modules: Any
    ) -> dict[str, Any]:
        return {
            "status": "success",
            "kpis": {"project_irr": 0.1},
            "run_manifest": {"config_sha256": digest},
        }

    monkeypatch.setattr(rfp, "run_v14_pipeline", _fake_engine)

    # Error path: emit_shared_bess=True without shared_bess_request / annexure_dir
    base_err = OmegaConf.create(
        {
            "config": SCENARIO,
            "validation_mode": "off",
            "validation_modules": None,
            "export_dir": str(tmp_path / "run_err"),
            "write_artifacts": True,
            "emit_all": False,
            "emit_shared_bess": True,
            "wind_assessment_json": None,
            "wind_auto_orchestrate": False,
            "solar_assessment_json": None,
            "emit_executive_workbook": False,
        }
    )
    with pytest.raises(SystemExit) as exc:
        rfp.cli.__wrapped__(base_err)
    assert exc.value.code == 1
    err_out = json.loads(capsys.readouterr().out)
    assert (
        "explicit shared BESS request and private directory required"
        in err_out["error"]
    )

    # Real unstubbed manifest-bound emit_shared_bess execution via CLI
    req_path = tmp_path / "bess_req.json"
    req_path.write_text(json.dumps(_shared_bess_request_payload()), encoding="utf-8")
    annexure_dir = tmp_path / "bess_cli_out"
    export_dir = tmp_path / "run_ok"
    base_ok = OmegaConf.create(
        {
            "config": SCENARIO,
            "validation_mode": "off",
            "validation_modules": None,
            "export_dir": str(export_dir),
            "write_artifacts": True,
            "emit_all": False,
            "emit_shared_bess": True,
            "shared_bess_request": str(req_path),
            "shared_bess_annexure_dir": str(annexure_dir),
            "wind_assessment_json": None,
            "wind_auto_orchestrate": False,
            "solar_assessment_json": None,
            "emit_executive_workbook": False,
        }
    )
    rfp.cli.__wrapped__(base_ok)
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["internal_shared_bess_annexure"]["directory"] == str(annexure_dir)
    _assert_manifest_parity(
        annexure_dir,
        {
            "shared-bess.xlsx",
            "shared-bess.json",
            "shared-bess-casper.json",
            "shared-bess.html",
            "shared-bess.pdf",
            "manifest.json",
        },
    )

    # Error path: emit_joint_spv=True without joint_spv_request / annexure_dir
    base_joint_err = OmegaConf.create(
        {
            "config": SCENARIO,
            "validation_mode": "off",
            "validation_modules": None,
            "export_dir": str(tmp_path / "run_joint_err"),
            "write_artifacts": True,
            "emit_all": False,
            "emit_joint_spv": True,
            "wind_assessment_json": None,
            "wind_auto_orchestrate": False,
            "solar_assessment_json": None,
            "emit_executive_workbook": False,
        }
    )
    with pytest.raises(SystemExit) as exc2:
        rfp.cli.__wrapped__(base_joint_err)
    assert exc2.value.code == 1
    joint_err_out = json.loads(capsys.readouterr().out)
    assert (
        "explicit joint SPV request and private directory required"
        in joint_err_out["error"]
    )
