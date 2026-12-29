"""Regression & TEST-01 verification tests for Dolphin P3 (#3034)."""

from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.grid.evaluate_grid import evaluate_grid
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from app.reports.grid_screening_emit import build_grid_screening_model

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_PATH = REPO_ROOT / "scenarios" / "dutchbay_wind_bess_2026.yaml"
WARIYAPOLA_CONF_PATH = REPO_ROOT / "conf" / "dutchbay_wariyapola_grid_screen.yaml"


def _load_yaml(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_f5_non_reliance_notice_drops_retired_f5_and_keeps_active_holds() -> None:
    """F-12(a): shared notice emits only active HOLDs with zero 'F-5' text."""
    assert "F-5" not in F5_NON_RELIANCE_NOTICE
    assert "f-5" not in F5_NON_RELIANCE_NOTICE.lower()
    for active_hold in HOLD_UNION:
        assert active_hold in F5_NON_RELIANCE_NOTICE
    assert "no lender reliance" in F5_NON_RELIANCE_NOTICE
    assert (
        "no quarterly CFADS or intra-year DSCR figure may be used for covenant purposes"
        in F5_NON_RELIANCE_NOTICE
    )
    check_no_hold_withdrawal(F5_NON_RELIANCE_NOTICE, "p3_3034_notice")


def test_dutchbay_wind_bess_2026_metadata_removes_phasing_warnings_and_preserves_kpis(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F-11: explicit COD date + phasing match runtime defaults with 0 fallback warnings."""
    cfg = _load_yaml(SCENARIO_PATH)
    assert cfg["project"]["cod_month"] == 4
    assert cfg["project"]["cod_day"] == 1
    assert cfg["Financing_Terms"]["debt_drawdown_pct"] == [0.5, 0.5]
    assert cfg["Financing_Terms"]["construction_schedule"] == [40.0, 60.0]

    with caplog.at_level(logging.WARNING, logger="finance.debt_v14"):
        res = run_v14_pipeline(config=SCENARIO_PATH, validation_mode="strict")

    debt_warnings = [
        rec.getMessage() for rec in caplog.records if rec.name == "finance.debt_v14"
    ]
    assert not any("debt_drawdown_pct" in msg for msg in debt_warnings)
    assert not any("construction_schedule" in msg for msg in debt_warnings)
    assert list(res["hold_union"]) == list(HOLD_UNION)

    # Independent TEST-01 invariance oracle: stripping the newly added metadata/phasing
    # fields must reproduce identical KPI values when defaults take over.
    stripped = copy.deepcopy(cfg)
    stripped["project"].pop("cod_month")
    stripped["project"].pop("cod_day")
    stripped["Financing_Terms"].pop("debt_drawdown_pct")
    stripped["Financing_Terms"].pop("construction_schedule")
    stripped_res = run_v14_pipeline(config=stripped, validation_mode="strict")
    assert res["kpis"] == stripped_res["kpis"]


def test_dutchbay_wind_bess_2026_wariyapola_220kv_grid_screen_reconciled() -> None:
    """F-02: 220 kV Wariyapola parameters align with conf and fix collapsed SCR=1.09."""
    cfg = _load_yaml(SCENARIO_PATH)
    wariyapola_conf = _load_yaml(WARIYAPOLA_CONF_PATH)["screening_assumptions"]

    grid = cfg["grid"]
    assert grid["study_enabled"] is False
    assert grid["poc_voltage_kv"] == pytest.approx(float(wariyapola_conf["poc_kv"]))
    assert grid["poc"]["nominal_kv"] == pytest.approx(float(wariyapola_conf["poc_kv"]))
    assert grid["connection_r_ohm"] == pytest.approx(
        float(wariyapola_conf["connection_r_ohm_both_circuits_25c"])
    )
    assert grid["connection_x_ohm"] == pytest.approx(
        float(wariyapola_conf["connection_x_ohm_both_circuits_assumed"])
    )

    enabled = copy.deepcopy(cfg)
    enabled["grid"]["study_enabled"] = True
    grid_result = evaluate_grid(enabled)
    assert grid_result.strength.scr > 7.0
    assert grid_result.strength.scr_band == "strong"
    assert grid_result.strength.emt_confirmation_required is False
    assert grid_result.strength.fault_level_poc_mva > 1000.0
    assert grid_result.strength.bankable is False

    screen_model = build_grid_screening_model(
        enabled,
        scenario_variant="dutchbay_wind_bess_2026",
        generated_at="2026-12-28T00:00:00Z",
    )
    assert screen_model.harmonics is not None
    assert screen_model.harmonics.flicker_pst is not None
    assert screen_model.harmonics.flicker_pst < 0.6

    # Responsiveness oracle: legacy 33 kV / 6-ohm unit mismatch collapses SCR < 2.0.
    legacy_mismatch = copy.deepcopy(enabled)
    legacy_mismatch["grid"]["poc_voltage_kv"] = 33.0
    legacy_mismatch["grid"]["poc"]["nominal_kv"] = 33.0
    legacy_mismatch["grid"]["connection_r_ohm"] = 0.6
    legacy_mismatch["grid"]["connection_x_ohm"] = 6.0
    legacy_result = evaluate_grid(legacy_mismatch)
    assert legacy_result.strength.scr < 2.0
    assert legacy_result.strength.scr_band == "weak"
