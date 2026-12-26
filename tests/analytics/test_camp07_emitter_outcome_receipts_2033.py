"""Tests for CAMP-07 unified emitter/annexure config and actual outcome receipts (#2033)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.emit_selection import (
    EMIT_FLAGS,
    RUN_LEVEL_ONLY_KEYS,
    STATUS_FAILED,
    STATUS_NOT_RUN,
    STATUS_SUCCEEDED,
    plan_emitters,
    reconcile_emitter_outcomes,
    validate_emitter_config_placement,
)

_CFG_SHA = "b" * 64


def test_incorrect_nesting_of_tech_comparison_or_emit_flags_rejected() -> None:
    """Placing tech_comparison or emit_* inside scenario YAML instead of run config fails closed."""
    run_cfg: Dict[str, Any] = {"emit_all": True}
    bad_scenario: Dict[str, Any] = {
        "tech_comparison": {"scenarios": [{"label": "a", "config": "x.yaml"}]}
    }
    with pytest.raises(ValueError, match="tech_comparison"):
        validate_emitter_config_placement(run_cfg, bad_scenario)

    bad_flag_scenario: Dict[str, Any] = {"emit_lender_report": True}
    with pytest.raises(ValueError, match="emit_lender_report"):
        validate_emitter_config_placement(run_cfg, bad_flag_scenario)


def test_opt_in_annexures_validated_strictly() -> None:
    """Opt-in annexure switches default to False and reject non-boolean values."""
    resolved = validate_emitter_config_placement(
        {
            "emit_all": True,
            "lender_report": {
                "capital_structure": {"enabled": True},
                "cost_storage": {"enabled": False},
            },
        },
        scenario={"project": {"capacity_mw": 50.0}},
    )
    assert resolved == {
        "capital_structure": True,
        "sensitivities": False,
        "cost_storage": False,
        "what_if_lender_risk": False,
    }

    with pytest.raises(ValueError, match="must be a boolean"):
        validate_emitter_config_placement(
            {"lender_report": {"cost_storage": {"enabled": "yes"}}},
            scenario={},
        )


def test_planner_vs_actual_reconciliation_captures_failures_and_skips(
    tmp_path: Path,
) -> None:
    """CLI exit 0 with partial failures/skips never reports full_output_coverage."""
    comp_cfg = tmp_path / "alt.yaml"
    comp_cfg.write_text("project: {}\n", encoding="utf-8")

    run_cfg: Dict[str, Any] = {
        "emit_all": True,
        "tech_comparison": {"scenarios": [{"label": "Alt", "config": str(comp_cfg)}]},
    }
    scenario: Dict[str, Any] = {}  # no MC, no interaction_grid, no grid study

    plan = plan_emitters(run_cfg, scenario, write_artifacts=True)
    receipt = reconcile_emitter_outcomes(
        plan,
        {
            "emit_executive_workbook": {
                "status": STATUS_SUCCEEDED,
                "artifact_paths": ["outputs/executive_workbook.xlsx"],
            },
            "emit_lender_report": {
                "status": STATUS_SUCCEEDED,
                "artifact_paths": [
                    "outputs/lender_report.html",
                    "outputs/lender_report.pdf",
                ],
            },
            "emit_tech_comparison": {
                "status": STATUS_FAILED,
                "error": "ValueError: comparison scenario failed schema guard",
            },
        },
        config_sha256=_CFG_SHA,
        cli_exit_code=0,
    )

    assert receipt.cli_exit_code == 0
    assert receipt.n_planned_run == 3
    assert receipt.n_succeeded == 2
    assert receipt.n_failed == 1
    # Not run: capital_risk, interaction_grid and grid_screen (their scenario blocks are
    # absent), the five internal emitters that need an explicit private request and
    # annexure directory (project_accounting, risk_debt, joint_spv, shared_bess,
    # ann_c_joint), and opt-in emit_yield_consistency / emit_feasibility_contract_projection
    # (#2631), none of which this run supplies.
    assert receipt.n_not_run == len(EMIT_FLAGS) - 3
    for flag in (
        "emit_project_accounting",
        "emit_risk_debt",
        "emit_joint_spv",
        "emit_shared_bess",
        "emit_ann_c_joint",
        "emit_yield_consistency",
        "emit_feasibility_contract_projection",
        "emit_fx_report",
        "emit_feasibility_annexures",
        "emit_bankability_pack",
        "emit_gis_visual_plates",
    ):
        assert receipt.outcomes[flag].actual_status == STATUS_NOT_RUN
    assert receipt.all_planned_succeeded is False
    assert receipt.full_output_coverage is False
    assert receipt.outcomes["emit_tech_comparison"].actual_status == STATUS_FAILED
    assert receipt.outcomes["emit_interaction_grid"].actual_status == STATUS_NOT_RUN


def test_shared_mc_object_enforced_and_second_mc_rejected() -> None:
    """Consumers sharing one MC object pass; distinct mc_object_id values fail closed."""
    run_cfg: Dict[str, Any] = {
        "emit_all": False,
        "emit_capital_risk_report": True,
        "emit_lender_report": True,
    }
    plan = plan_emitters(run_cfg, {}, write_artifacts=True)

    # Same MC object ID -> passes
    ok = reconcile_emitter_outcomes(
        plan,
        {
            "emit_capital_risk_report": {
                "status": STATUS_SUCCEEDED,
                "artifact_paths": ["outputs/capital_risk_report.html"],
                "mc_object_id": "mc-obj-140293",
            },
            "emit_lender_report": {
                "status": STATUS_SUCCEEDED,
                "artifact_paths": ["outputs/lender_report.html"],
                "mc_object_id": "mc-obj-140293",
            },
        },
        config_sha256=_CFG_SHA,
    )
    assert ok.shared_mc_object_id == "mc-obj-140293"
    assert ok.all_planned_succeeded is True

    # Different MC object ID -> fails closed (second MC detected)
    with pytest.raises(ValueError, match="second MC detected"):
        reconcile_emitter_outcomes(
            plan,
            {
                "emit_capital_risk_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["outputs/capital_risk_report.html"],
                    "mc_object_id": "mc-obj-1",
                },
                "emit_lender_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["outputs/lender_report.html"],
                    "mc_object_id": "mc-obj-2",
                },
            },
            config_sha256=_CFG_SHA,
        )


def test_missing_planned_outcome_fails_closed() -> None:
    """A planned emitter missing from actual_outcomes cannot silently pass on CLI exit 0."""
    plan = plan_emitters({"emit_all": False, "emit_lender_report": True}, {})
    with pytest.raises(ValueError, match="missing actual outcome receipt"):
        reconcile_emitter_outcomes(plan, {}, config_sha256=_CFG_SHA, cli_exit_code=0)


def test_run_level_only_keys_and_lender_report_strict_schema() -> None:
    """Rejects all run-level keys in scenario, bare bools, None enabled, and unknown keys."""
    for key in (
        "capital_risk_report",
        "interaction_grid_report",
        "grid_screen_report",
        "executive_workbook_path",
    ):
        assert key in RUN_LEVEL_ONLY_KEYS
        with pytest.raises(ValueError, match=key):
            validate_emitter_config_placement({}, {key: {}})

    with pytest.raises(ValueError, match="must be a mapping"):
        validate_emitter_config_placement(
            {"lender_report": {"capital_structure": True}}, {}
        )

    with pytest.raises(ValueError, match="must be a boolean"):
        validate_emitter_config_placement(
            {"lender_report": {"capital_structure": {"enabled": None}}}, {}
        )

    with pytest.raises(ValueError, match="Unknown lender_report key"):
        validate_emitter_config_placement(
            {"lender_report": {"capital_structre": {"enabled": True}}}, {}
        )


def test_reconcile_fail_closed_guards() -> None:
    """Rejects bool exit code, unknown/unplanned outcomes, empty artifacts, missing MC ID."""
    plan = plan_emitters({"emit_all": False, "emit_lender_report": True}, {})

    for bad_exit in (True, False):
        with pytest.raises(ValueError, match="non-boolean int"):
            reconcile_emitter_outcomes(
                plan,
                {
                    "emit_lender_report": {
                        "status": STATUS_SUCCEEDED,
                        "artifact_paths": ["out.html"],
                    }
                },
                config_sha256=_CFG_SHA,
                cli_exit_code=bad_exit,
            )

    with pytest.raises(ValueError, match="Unknown emitter outcome"):
        reconcile_emitter_outcomes(
            plan,
            {
                "emit_lender_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["out.html"],
                },
                "emit_nonexistent": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["x.html"],
                },
            },
            config_sha256=_CFG_SHA,
        )

    with pytest.raises(ValueError, match="Unplanned emitter"):
        reconcile_emitter_outcomes(
            plan,
            {
                "emit_lender_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["out.html"],
                },
                "emit_grid_screen": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["gs.html"],
                },
            },
            config_sha256=_CFG_SHA,
        )

    with pytest.raises(ValueError, match="non-empty artifact_paths"):
        reconcile_emitter_outcomes(
            plan,
            {"emit_lender_report": {"status": STATUS_SUCCEEDED, "artifact_paths": []}},
            config_sha256=_CFG_SHA,
        )

    with pytest.raises(ValueError, match="non-null error"):
        reconcile_emitter_outcomes(
            plan,
            {
                "emit_lender_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["out.html"],
                    "reason": "should not be set",
                }
            },
            config_sha256=_CFG_SHA,
        )

    with pytest.raises(ValueError, match="non-empty error/reason"):
        reconcile_emitter_outcomes(
            plan,
            {"emit_lender_report": {"status": STATUS_FAILED, "error": "   "}},
            config_sha256=_CFG_SHA,
        )

    # Accepts 'reason' fallback (matching run_full_pipeline_v14.py)
    failed_receipt = reconcile_emitter_outcomes(
        plan,
        {"emit_lender_report": {"status": STATUS_FAILED, "reason": "boom"}},
        config_sha256=_CFG_SHA,
    )
    assert failed_receipt.outcomes["emit_lender_report"].error == "boom"

    # Empty plan never claims full_output_coverage=True
    empty_receipt = reconcile_emitter_outcomes({}, {}, config_sha256=_CFG_SHA)
    assert empty_receipt.full_output_coverage is False

    # Multiple succeeded MC-consuming emitters with missing mc_object_id fail closed
    mc_plan = plan_emitters(
        {
            "emit_all": False,
            "emit_capital_risk_report": True,
            "emit_lender_report": True,
        },
        {},
    )
    with pytest.raises(ValueError, match="missing mc_object_id"):
        reconcile_emitter_outcomes(
            mc_plan,
            {
                "emit_capital_risk_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["cr.html"],
                },
                "emit_lender_report": {
                    "status": STATUS_SUCCEEDED,
                    "artifact_paths": ["lr.html"],
                    "mc_object_id": "mc-1",
                },
            },
            config_sha256=_CFG_SHA,
        )


def test_cli_wires_validation_and_emitter_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """run_full_pipeline_v14.cli validates config placement and writes emitter_receipt."""
    import app.reports.capital_risk_emit as cr
    import app.reports.lender_report_emit as lr

    mc_sentinel = {"shared_mc": True}

    def fake_engine(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {
            "status": "success",
            "kpis": {"project_irr": 0.1},
            "debt_result": {"dscr_min": 1.3},
            "equity_distribution": {},
            "annual_rows": [],
            "run_manifest": {"config_sha256": _CFG_SHA},
        }

    def fake_wb(result: Any, out: Path, **kwargs: Any) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("wb", encoding="utf-8")
        return out

    def fake_cr(result: Any, cfg_path: Any, out: Path, **kwargs: Any) -> Path:
        on_mc = kwargs.get("on_mc_result")
        if callable(on_mc):
            on_mc(mc_sentinel)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("cr", encoding="utf-8")
        return out

    def fake_lr(result: Any, cfg_path: Any, out: Path, **kwargs: Any) -> Any:
        assert kwargs.get("mc_result") is mc_sentinel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("lr", encoding="utf-8")
        return lr.LenderReportOutput(
            html_path=out, pdf_path=None, pdf_not_written="stub", sections_not_run=()
        )

    monkeypatch.setattr(rfp, "run_v14_pipeline", fake_engine)
    monkeypatch.setattr(rfp, "emit_executive_workbook_from_pipeline", fake_wb)
    monkeypatch.setattr(cr, "emit_capital_risk_report_from_pipeline", fake_cr)
    monkeypatch.setattr(lr, "emit_lender_report_from_pipeline", fake_lr)

    scenario_path = tmp_path / "scenario.yaml"
    scenario_path.write_text(
        "scenario_name: t\nmonte_carlo:\n  parameters:\n    - name: x\n      low: 0.0\n      high: 1.0\n",
        encoding="utf-8",
    )
    export_dir = tmp_path / "run"
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(scenario_path),
                "validation_mode": "off",
                "validation_modules": None,
                "export_dir": str(export_dir),
                "write_artifacts": True,
                "wind_assessment_json": None,
                "wind_auto_orchestrate": False,
                "solar_assessment_json": None,
            }
        )
    )
    out = json.loads(capsys.readouterr().out)
    receipt = out["emitter_receipt"]
    assert receipt["n_planned_run"] == 3
    assert receipt["n_succeeded"] == 3
    assert receipt["n_failed"] == 0
    assert receipt["all_planned_succeeded"] is True
    assert receipt["shared_mc_object_id"] == str(id(mc_sentinel))
    assert (export_dir / "summary.json").exists()
    summary = json.loads((export_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["emitter_receipt"] == receipt

    # Misplaced run-level key in scenario writes figures first, then fails closed
    bad_scenario = tmp_path / "bad_scenario.yaml"
    bad_scenario.write_text(
        "scenario_name: bad\ntech_comparison:\n  scenarios: []\n",
        encoding="utf-8",
    )
    bad_export = tmp_path / "bad_run"
    with pytest.raises(SystemExit):
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(bad_scenario),
                    "validation_mode": "off",
                    "validation_modules": None,
                    "export_dir": str(bad_export),
                    "write_artifacts": True,
                    "wind_assessment_json": None,
                    "wind_auto_orchestrate": False,
                    "solar_assessment_json": None,
                }
            )
        )
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "error"
    assert "tech_comparison" in err_out["error"]
    assert (bad_export / "debt_result.json").exists()


def test_cli_fails_closed_when_lender_report_uses_different_mc_object(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """run_full_pipeline_v14 fails closed when lender report observes a second MC object."""
    import app.reports.capital_risk_emit as cr
    import app.reports.lender_report_emit as lr

    mc_first = {"mc": 1}
    mc_second = {"mc": 2}

    def fake_engine(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {
            "status": "success",
            "kpis": {"project_irr": 0.1},
            "debt_result": {"dscr_min": 1.3},
            "equity_distribution": {},
            "annual_rows": [],
            "run_manifest": {"config_sha256": _CFG_SHA},
        }

    def fake_wb(result: Any, out: Path, **kwargs: Any) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("wb", encoding="utf-8")
        return out

    def fake_cr(result: Any, cfg_path: Any, out: Path, **kwargs: Any) -> Path:
        on_mc = kwargs.get("on_mc_result")
        if callable(on_mc):
            on_mc(mc_first)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("cr", encoding="utf-8")
        return out

    def fake_lr(result: Any, cfg_path: Any, out: Path, **kwargs: Any) -> Any:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("lr", encoding="utf-8")
        return lr.LenderReportOutput(
            html_path=out,
            pdf_path=None,
            pdf_not_written="stub",
            sections_not_run=(),
            mc_object_ids=(str(id(mc_second)),),
        )

    monkeypatch.setattr(rfp, "run_v14_pipeline", fake_engine)
    monkeypatch.setattr(rfp, "emit_executive_workbook_from_pipeline", fake_wb)
    monkeypatch.setattr(cr, "emit_capital_risk_report_from_pipeline", fake_cr)
    monkeypatch.setattr(lr, "emit_lender_report_from_pipeline", fake_lr)

    scenario_path = tmp_path / "scenario.yaml"
    scenario_path.write_text(
        "scenario_name: t\nmonte_carlo:\n  parameters:\n    - name: x\n      low: 0.0\n      high: 1.0\n",
        encoding="utf-8",
    )
    export_dir = tmp_path / "diverged_run"
    with pytest.raises(SystemExit):
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(scenario_path),
                    "validation_mode": "off",
                    "validation_modules": None,
                    "export_dir": str(export_dir),
                    "write_artifacts": True,
                    "wind_assessment_json": None,
                    "wind_auto_orchestrate": False,
                    "solar_assessment_json": None,
                }
            )
        )
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "error"
    assert "Shared Monte Carlo object violation" in err_out["error"]


def test_cli_records_standalone_lender_report_mc_object_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Standalone emit_lender_report records its observed mc_object_id when capital risk is off."""
    import app.reports.lender_report_emit as lr

    mc_standalone = {"mc": "standalone"}

    def fake_engine(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {
            "status": "success",
            "kpis": {"project_irr": 0.1},
            "debt_result": {"dscr_min": 1.3},
            "equity_distribution": {},
            "annual_rows": [],
            "run_manifest": {"config_sha256": _CFG_SHA},
        }

    def fake_lr(result: Any, cfg_path: Any, out: Path, **kwargs: Any) -> Any:
        assert kwargs.get("mc_result") is None
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("lr", encoding="utf-8")
        return lr.LenderReportOutput(
            html_path=out,
            pdf_path=None,
            pdf_not_written="stub",
            sections_not_run=(),
            mc_object_ids=(str(id(mc_standalone)),),
        )

    monkeypatch.setattr(rfp, "run_v14_pipeline", fake_engine)
    monkeypatch.setattr(lr, "emit_lender_report_from_pipeline", fake_lr)

    scenario_path = tmp_path / "scenario.yaml"
    scenario_path.write_text(
        "scenario_name: t\nmonte_carlo:\n  parameters:\n    - name: x\n      low: 0.0\n      high: 1.0\n",
        encoding="utf-8",
    )
    export_dir = tmp_path / "standalone_lr_run"
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(scenario_path),
                "validation_mode": "off",
                "validation_modules": None,
                "export_dir": str(export_dir),
                "write_artifacts": True,
                "emit_all": False,
                "emit_lender_report": True,
                "emit_capital_risk_report": False,
                "wind_assessment_json": None,
                "wind_auto_orchestrate": False,
                "solar_assessment_json": None,
            }
        )
    )
    out = json.loads(capsys.readouterr().out)
    receipt = out["emitter_receipt"]
    assert receipt["n_planned_run"] == 1
    assert receipt["n_succeeded"] == 1
    assert receipt["shared_mc_object_id"] == str(id(mc_standalone))
