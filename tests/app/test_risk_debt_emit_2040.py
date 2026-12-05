"""End-to-end tests for isolated risk-debt emitter and Hydra CLI wiring (#2019)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from omegaconf import OmegaConf

from analytics.cli.cli_capital_structure_optimize_hydra import main as cli_main
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.risk_debt_emit import emit_risk_debt_from_pipeline

SCENARIO = Path("scenarios/dutchbay_lendercase_2025Q4.yaml")


def _write_model_risk_request(path: Path) -> Path:
    request = {
        "cohort": {
            "columns": [
                {
                    "name": "project.capacity_factor",
                    "unit": "fraction",
                    "transformation": "realized",
                }
            ],
            "rows": [
                {"identity": "s0", "drivers": [0.40]},
                {"identity": "s1", "drivers": [0.42]},
            ],
            "distribution_digest": "d" * 64,
            "stream_identity": "selection-2040",
            "sampling_design": "iid",
        },
        "alternatives": [
            {"key": "g65", "maximum_gearing": 0.65},
        ],
        "dscr_floor": 1.25,
        "risk_cap": {"numerator": 1, "denominator": 2},
        "holdout": {
            "columns": [
                {
                    "name": "project.capacity_factor",
                    "unit": "fraction",
                    "transformation": "realized",
                }
            ],
            "rows": [
                {"identity": "h0", "drivers": [0.41]},
            ],
            "distribution_digest": "d" * 64,
            "stream_identity": "holdout-2040",
            "sampling_design": "iid",
        },
        "confidence": 0.95,
    }
    path.write_text(json.dumps(request, indent=2), encoding="utf-8")
    return path


def test_emit_risk_debt_from_pipeline_end_to_end_and_refuses_overwrite(
    tmp_path: Path,
) -> None:
    request_path = _write_model_risk_request(tmp_path / "risk-request.json")
    annexure_dir = tmp_path / "private-risk-debt"
    manifest_sha = config_sha256(
        evaluated_scenario_config(load_scenario_config(str(SCENARIO)))
    )
    result: dict[str, object] = {"run_manifest": {"config_sha256": manifest_sha}}
    cfg = {
        "risk_debt_request": str(request_path),
        "risk_debt_annexure_dir": str(annexure_dir),
        "risk_debt_constraints": [],
    }

    summary = emit_risk_debt_from_pipeline(cfg, SCENARIO, result)

    assert result["internal_risk_debt_annexure"] == summary
    for fname in (
        "risk-debt.xlsx",
        "risk-debt-casper.json",
        "risk-debt.html",
        "risk-debt.pdf",
        "manifest.json",
    ):
        assert (annexure_dir / fname).exists(), f"missing {fname}"

    manifest = json.loads((annexure_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["receipt_sha256"] == summary["receipt_sha256"]
    for fname, recorded_sha in manifest["files"].items():
        actual_sha = hashlib.sha256((annexure_dir / fname).read_bytes()).hexdigest()
        assert actual_sha == recorded_sha

    with pytest.raises(FileExistsError, match="already exists"):
        emit_risk_debt_from_pipeline(cfg, SCENARIO, result)


def test_hydra_cli_model_risk_debt_mode_runs_via_emitter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request_path = _write_model_risk_request(tmp_path / "cli-risk-request.json")
    annexure_dir = tmp_path / "cli-private-risk-debt"
    cfg = OmegaConf.create(
        {
            "config": str(SCENARIO),
            "mode": "model_risk_debt",
            "risk_request": str(request_path),
            "risk_annexure_dir": str(annexure_dir),
            "constraints": [],
            "write_artifacts": False,
        }
    )

    cli_main.__wrapped__(cfg)
    stdout = capsys.readouterr().out
    payload = json.loads(stdout[stdout.index("{") :])
    assert payload["status"] == "success"
    assert payload["mode"] == "model_risk_debt"
    assert (annexure_dir / "risk-debt.html").exists()
    assert (annexure_dir / "risk-debt.pdf").exists()
