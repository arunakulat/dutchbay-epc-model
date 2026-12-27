"""REM-06 (#2961): Independent TEST-01 verification across all 39 Batch 2 findings.

Covers:
- B2a: FIND-B02A-01..12, 14..19 (18 findings)
- B2b: FIND-B02B-06..16 (11 findings)
- B2c: FIND-B02C-03..12 (10 findings)

Every quantitative assertion answers to an independent closed-form mathematical
oracle or conservation identity rather than re-running the implementation under test.
"""

from __future__ import annotations

import copy
import inspect
import json
import math
import unittest.mock as mock
from datetime import datetime
from decimal import Decimal
from fractions import Fraction as F
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest

from analytics import three_statement
from analytics.core import metrics as core_metrics
from analytics.core import parameter_solvers as param_solvers
from analytics.core.returns import (
    ReturnsConfig,
    calculate_equity_returns,
    calculate_mirr,
    calculate_project_returns,
    summarize_all_returns,
)
from analytics.core.risk_metrics import RiskConfig, TailRiskAnalyzer
from analytics.cost import mc_capex
from analytics.finance import fx_tenor_screening, p90_cover, p90_recomputed_downside
from analytics.fx.fx_builder import (
    compute_fx_curve,
    compute_fx_risk_profile,
    compute_fx_structured_block,
)
from analytics.fx.fx_calibration import (
    DEFAULT_EXCLUDED_REGIMES,
    DEFAULT_REGIMES,
    _usable_series_span_years,
    calibrate_fx,
)
from analytics.fx.fx_contracts import (
    FXCurveOutput,
    FXRiskProfile,
    FXStructuredBlock,
    FXVolumetry,
)
from analytics.fx.fx_fetch import FXRate, FXRequestConfig
from analytics.fx.fx_history import (
    FXHistorySeries,
    _annualization_factor,
    load_pinned_history,
    to_periodic,
)
from finance import (
    bess_monthly_reconciliation,
    bess_project_economics,
    bess_revenue,
    capex_price_basis,
    cashflow_v14,
    cashflow_v14_fx,
    cashflow_v14_production,
    cashflow_v14_tax,
    epc_helper_v14,
)
from finance import equity_distribution_v14_hydra as eqdist
from finance import (
    equity_v14,
)
from finance import irr as finance_irr
from finance import (
    native_cost_inputs,
    project_accounting_bridge,
    spv_land_lease_waterfall,
)
from finance import tax_regime_registry as tax_reg
from finance import (
    wacc_v14,
    wbs_lifecycle_cost_verify,
)
from finance.debt import balloon as debt_balloon
from finance.debt import capex as debt_capex
from finance.debt import dated_schedule as debt_dated
from finance.debt import helpers as debt_helpers
from finance.debt import plan as debt_plan
from finance.debt import schedules as debt_schedules
from finance.debt import sizing as debt_sizing
from finance.debt import terms as debt_terms
from scripts.ci.check_magic_constants import scan_file

REPO_ROOT = Path(__file__).resolve().parents[2]


def _minimal_cashflow_cfg(depreciation_method: str = "straight_line") -> Dict[str, Any]:
    return {
        "timeline": {"construction_years": 1},
        "project": {
            "name": "rem06-oracle",
            "capacity_mw": 10.0,
            "capacity_factor": 0.40,
            "degradation_pct": 0.0,
            "life_years": 5,
            "grid_loss_pct": 0.0,
        },
        "tariff": {"lkr_per_kwh": 30.0},
        "opex": {"usd_per_year": 100_000.0, "escalation_pct": 0.0},
        "capex": {"usd_total": 10_000_000.0},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.0, "allow_flat_fx": True},
        "statutory": {
            "success_fee_pct": 0.0,
            "environmental_surcharge_pct": 0.0,
            "social_services_levy_pct": 0.0,
        },
        "risk": {"haircut_pct": 0.0},
        "tax": {
            "corporate_tax_rate": 0.30,
            "depreciation_method": depreciation_method,
            "depreciation_start_year": 1,
            "depreciation_years": 5,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.0,
            "loss_carryforward_years": 6,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 0,
            "wht_on_interest_to_nonresidents": 0.10,
            "wht_on_interest_enabled": True,
            "wht_gross_up": False,
            "interest_deductibility": True,
        },
    }


# =============================================================================
# B2a: FIND-B02A-01..12, 14..19
# =============================================================================


def test_find_b02a_01_depreciation_method_none_and_accelerated_guard() -> None:
    """FIND-B02A-01: 'none' yields zero depreciation; 'accelerated' fails loud."""
    cfg_sl = _minimal_cashflow_cfg("straight_line")
    cfg_none = _minimal_cashflow_cfg("none")
    rows_sl = cashflow_v14.build_annual_rows(cfg_sl)
    rows_none = cashflow_v14.build_annual_rows(cfg_none)

    # Closed-form: 10M USD * 300 LKR/USD / 5 yrs = 600,000,000 LKR/yr depreciation.
    expected_annual_depr_lkr = 10_000_000.0 * 300.0 / 5.0
    expected_tax_shield_lkr = expected_annual_depr_lkr * 0.30
    assert rows_sl[0]["total_depreciation_lkr"] == pytest.approx(
        expected_annual_depr_lkr
    )
    assert all(r["total_depreciation_lkr"] == 0.0 for r in rows_none)
    assert (rows_none[0]["tax_lkr"] - rows_sl[0]["tax_lkr"]) == pytest.approx(
        expected_tax_shield_lkr
    )

    with pytest.raises(ValueError, match="accelerated"):
        cashflow_v14_tax.TaxConfig.from_yaml(_minimal_cashflow_cfg("accelerated"))
    with pytest.raises(ValueError, match="accelerated"):
        cashflow_v14_tax.TaxProfile(
            tax_rate=0.30,
            interest_deductibility=True,
            depreciation_method="accelerated",
            depreciation_schedule=[0.0],
            allowable_losses_carryforward=True,
            withholding_tax_rate=0.0,
            tax_holidays_by_year={1: False},
        )


def test_find_b02a_02_zero_debt_total_is_not_falsy_overwritten() -> None:
    """FIND-B02A-02: debt_total == 0.0 is preserved instead of falling back to max_debt_usd."""
    cfg = {
        "capex": {"usd_total": 100.0},
        "constraints": {"min_dscr_covenant": 1.30},
        "Financing_Terms": {"dsra": {"target_months": 6.0}},
        "wacc": {"cost_of_equity": 0.12, "prudential_spread_bps": 0},
    }
    dist_cfg = eqdist._build_distribution_config(cfg)
    debt_res = {"debt_total": 0.0, "max_debt_usd": 80.0, "final_debt_usd": 80.0}
    eq_usd, basis = eqdist._derive_equity_investment_usd(
        config=cfg, debt_result=debt_res, distribution_config=dist_cfg
    )
    assert eq_usd == pytest.approx(100.0)
    assert basis == "capex_less_debt"

    pipeline_res = {
        "annual_rows": [{"year": 1.0, "fx_rate": 300.0, "revenue_lkr": 1000.0}],
        "debt_result": debt_res,
    }
    assert three_statement.build_three_statement_from_run(pipeline_res, cfg) is None


def test_find_b02a_03_p90_cover_fails_loud_when_recompute_unavailable() -> None:
    """FIND-B02A-03: status != 'ok' mid-loop raises ValueError rather than passing cover."""
    cfg = {
        "Financing_Terms": {
            "debt_sizing": "dual_dscr",
            "target_dscr": 1.20,
            "p90_cover_min_dscr": 1.15,
        }
    }

    def fake_recompute_bracket(trial_cfg: Any) -> Dict[str, Any]:
        target = float(trial_cfg["Financing_Terms"]["target_dscr"])
        if target <= 1.21:
            return {"status": "ok", "cases": {"recomputed": {"min_dscr": 1.05}}}
        return {"status": "unavailable", "reason": "covenant parity mismatch"}

    with pytest.raises(ValueError, match="unavailable at trial target_dscr"):
        p90_cover.solve_p90_cover(cfg, 1.15, recompute=fake_recompute_bracket)

    def fake_recompute_bisect(trial_cfg: Any) -> Dict[str, Any]:
        target = float(trial_cfg["Financing_Terms"]["target_dscr"])
        if abs(target - 1.20) < 1e-9:
            return {"status": "ok", "cases": {"recomputed": {"min_dscr": 1.05}}}
        if abs(target - 1.50) < 1e-9:
            return {"status": "ok", "cases": {"recomputed": {"min_dscr": 1.25}}}
        return {"status": "unavailable", "reason": "mid-bisection failure"}

    with pytest.raises(ValueError, match="unavailable at trial target_dscr"):
        p90_cover.solve_p90_cover(cfg, 1.15, recompute=fake_recompute_bisect)


def test_find_b02a_04_resolve_fx_hedge_strict_validation() -> None:
    """FIND-B02A-04: _resolve_fx_hedge rejects bool, NaN/Inf, >1 hedge_ratio, <0 spread_bps."""
    spot_curve = [300.0, 309.0]
    for bad_fx in (
        {"hedge_ratio": float("nan")},
        {"hedge_ratio": float("inf")},
        {"hedge_ratio": True},
        {"hedge_ratio": 1.5},
        {"hedge_ratio": -0.1},
        {"hedge_ratio": 0.5, "spread_bps": -50.0},
        {"hedge_ratio": 0.5, "spread_bps": True},
        {"hedge_ratio": 0.0, "spread_bps": float("nan")},
    ):
        with pytest.raises(ValueError):
            cashflow_v14_fx._resolve_fx_hedge(
                {
                    "fx": bad_fx,
                    "debt": {"rates": {"lkr_nominal": 0.12, "usd_nominal": 0.06}},
                },
                spot_curve,
            )


def test_find_b02a_05_tail_risk_analyzer_var_cvar_and_semi_deviation() -> None:
    """FIND-B02A-05: exact k-th order statistic VaR, round() labels, target semi-deviation."""
    cfg90 = RiskConfig(
        confidence_level=0.90,
        target_return=0.10,
        min_dscr=1.2,
        min_llcr=1.1,
        min_plcr=1.1,
    )
    analyzer90 = TailRiskAnalyzer(cfg90)
    assert analyzer90.var_percentile == 10

    # Boundary confidence=0.0 and len=1 do not raise IndexError
    cfg0 = RiskConfig(
        confidence_level=0.0,
        target_return=0.10,
        min_dscr=1.2,
        min_llcr=1.1,
        min_plcr=1.1,
    )
    out0 = TailRiskAnalyzer(cfg0).calculate_var_cvar(np.arange(1.0, 11.0))
    assert out0.tail_count == 10 and out0.var == pytest.approx(10.0)

    out1 = analyzer90.calculate_var_cvar(np.array([0.07]))
    assert out1.var == pytest.approx(0.07) and out1.cvar == pytest.approx(0.07)

    # Constant downside array: target semi-deviation = sqrt((3*(-0.6)^2 + 0)/4)
    arr = np.array([-0.5, -0.5, -0.5, 0.2])
    ds = analyzer90.downside_risk(arr)
    expected_semi = math.sqrt((3.0 * (-0.6) ** 2) / 4.0)
    assert ds.downside_deviation == pytest.approx(expected_semi)
    assert ds.sortino_ratio == pytest.approx((float(arr.mean()) - 0.10) / expected_semi)

    for bad_arr in (
        np.array([]),
        np.array([0.1, float("nan")]),
        np.array([True, False]),
    ):
        with pytest.raises(ValueError):
            analyzer90.calculate_var_cvar(bad_arr)


def test_find_b02a_06_equity_v14_preserves_zero_and_negative_post_t0_years() -> None:
    """FIND-B02A-06: zero/negative operating years count in payback and annual_coc."""
    perf = equity_v14.calculate_equity_performance(
        [-100.0, 0.0, 0.0, 0.0, 50.0, 50.0], discount_rate=0.10
    )
    assert perf is not None
    assert perf.metadata["payback_period_years"] == pytest.approx(5.0)
    assert perf.metadata["annual_coc"] == pytest.approx([0.0, 0.0, 0.0, 0.5, 0.5])


def test_find_b02a_07_standalone_returns_six_defects_remediated() -> None:
    """FIND-B02A-07: zero MIRR rates, start-year lag, <=-1 guard, negative PI, Optional uplift."""
    rc = ReturnsConfig(
        capex_usd=1.0,
        capex_fx_rate=100.0,
        debt_ratio=0.5,
        project_discount_rate=0.10,
        equity_discount_rate=0.12,
        finance_rate=0.0,
        reinvest_rate=0.0,
        operation_start_year=3,
        equity_start_year=3,
    )
    proj = calculate_project_returns([60.0, 60.0], rc)
    # With operation_start_year=3 -> [-100, 0, 0, 60, 60]; n-1 = 4; MIRR(0,0) = (120/100)^(1/4)-1
    assert proj.cashflows_with_capex == [-100.0, 0.0, 0.0, 60.0, 60.0]
    assert proj.project_mirr == pytest.approx((120.0 / 100.0) ** 0.25 - 1.0)
    assert proj.payback_period == 4

    eq = calculate_equity_returns([60.0, 60.0], [10.0, 10.0], rc)
    assert eq.equity_cashflows_with_investment == [-50.0, 0.0, 0.0, 50.0, 50.0]
    assert eq.equity_payback_period == 3

    with pytest.raises(ValueError, match="finance_rate"):
        calculate_mirr([-100.0, -10.0, 200.0], -1.0, 0.10)

    # Negative-PV loss project does not crash Pydantic validation; irr_uplift is None
    loss_summary = summarize_all_returns([-10.0, -10.0], [5.0, 5.0], rc)
    assert loss_summary.project_returns.profitability_index < 0.0
    assert loss_summary.equity_returns.equity_pi < 0.0
    assert loss_summary.irr_uplift is None


def test_find_b02a_08_non_positive_fx_rate_fails_loud_in_opex_and_cfads() -> None:
    """FIND-B02A-08: zero or negative FX fails loud across OPEX and both row builders."""
    cfg = _minimal_cashflow_cfg()
    for bad_fx in (0.0, -300.0):
        with pytest.raises(ValueError, match="positive"):
            cashflow_v14_production._calculate_opex_lkr(100_000.0, bad_fx)
        with pytest.raises(ValueError, match="positive"):
            cashflow_v14.build_annual_rows(cfg, fx_curve=[bad_fx] * 5)
        with pytest.raises(ValueError, match="positive"):
            cashflow_v14.build_annual_rows_efficient(cfg, fx_curve=[bad_fx] * 5)


def test_find_b02a_09_three_statement_fee_in_project_basis_loss_year_sign() -> None:
    """FIND-B02A-09: negative posttax CFADS year scales senior fee by (1 + h), not (1 - h)."""
    loss_row = {
        "cf_pre_debt": -100.0,
        "senior_fee_lkr": 3000.0,
        "fx_rate": 300.0,
        "risk_haircut_pct": 0.10,
    }
    profit_row = {
        "posttax_cfads_lkr": 50_000.0,
        "senior_fee_lkr": 3000.0,
        "fx_rate": 300.0,
        "risk_haircut_pct": 0.10,
    }
    assert three_statement._fee_in_project_basis(loss_row) == pytest.approx(11.0)
    assert three_statement._fee_in_project_basis(profit_row) == pytest.approx(9.0)


def test_find_b02a_10_wacc_fisher_zero_and_deflation_tax_bounds_and_bps_guard() -> None:
    """FIND-B02A-10: Fisher real WACC at 0/negative inflation, tax [0,1], strict integer bps."""
    comp_zero = wacc_v14.build_wacc(
        0.04, 0.8, 0.05, 0.60, 0.07, 0.30, inflation_rate=0.0, prudential_spread_bps=50
    )
    assert comp_zero.wacc_real == pytest.approx(comp_zero.wacc_nominal)

    comp_defl = wacc_v14.build_wacc_build_up(
        debt_to_value=0.60,
        cost_of_debt_pretax=0.07,
        cost_of_equity=0.12,
        tax_rate=0.30,
        inflation_rate=-0.02,
        prudential_spread_bps=50,
    )
    assert comp_defl.wacc_real == pytest.approx(
        (1.0 + comp_defl.wacc_nominal) / 0.98 - 1.0
    )

    with pytest.raises(ValueError, match="inflation_rate"):
        wacc_v14.build_wacc(
            0.04,
            0.8,
            0.05,
            0.60,
            0.07,
            0.30,
            inflation_rate=-1.0,
            prudential_spread_bps=0,
        )
    with pytest.raises(ValueError, match="tax_rate"):
        wacc_v14.build_wacc(0.04, 0.8, 0.05, 0.60, 0.07, 1.5, prudential_spread_bps=0)
    for bad_bps in (True, False, 12.9, "12.9bps", float("nan")):
        with pytest.raises(ValueError, match="prudential_spread_bps"):
            wacc_v14._parse_prudential_spread_bps(bad_bps)


def test_find_b02a_11_tech_degradation_pct_contract_and_storage_capex_bool() -> None:
    """FIND-B02A-11: per-tech 'degradation' rejected; storage capex_usd rejects bool/NaN."""
    for bad_cap in (True, float("nan"), float("inf"), 0.0, -10.0):
        with pytest.raises(ValueError, match="capex_usd"):
            cashflow_v14_production.validate_storage_capex_declared(
                {
                    "generation": {
                        "technologies": {
                            "b1": {
                                "type": "bess",
                                "capex_usd": bad_cap,
                                "revenue": {"model": "capacity_charge"},
                            }
                        }
                    }
                }
            )

    ambiguous_cfg = {
        "generation": {
            "technologies": {
                "wind": {
                    "type": "wind",
                    "capacity_mw": 10.0,
                    "capacity_factor": 0.40,
                    "degradation": 0.005,
                }
            }
        }
    }
    with pytest.raises(ValueError, match="degradation_pct"):
        cashflow_v14_production.resolve_tech_generation_specs(
            ambiguous_cfg, {"capacity_mw": 10.0, "capacity_factor": 0.40}
        )


def test_find_b02a_12_metrics_empty_dscr_series_preserves_engine_min() -> None:
    """FIND-B02A-12: empty dscr_series sentinel does not clobber engine min_dscr."""
    kpis = core_metrics.calculate_scenario_kpis(
        config={
            "capex": {"usd_total": 1000.0},
            "Financing_Terms": {"construction_periods": 2},
        },
        annual_rows=[{"cfads_usd": 300.0}, {"cfads_usd": 300.0}],
        debt_result={"min_dscr": 1.30, "dscr_series": []},
        discount_rate=0.10,
        prudential_rate=float("nan"),
    )
    assert kpis["min_dscr"] == pytest.approx(1.30)
    assert kpis["dscr_min"] == pytest.approx(1.30)
    assert "project_npv_prudential" not in kpis
    # Construction lag = 2 from Financing_Terms.construction_periods:
    expected_npv = -1000.0 + 300.0 / (1.10**3) + 300.0 / (1.10**4)
    assert kpis["project_npv"] == pytest.approx(expected_npv)
    assert core_metrics._clean_dscr_series([True, False, 1.25]) == [1.25]


def test_find_b02a_14_irr_direct_caller_edge_guards() -> None:
    """FIND-B02A-14: bool cashflows, inverted bounds, and same-sign near-zero cashflows."""
    with pytest.raises(ValueError, match="bool"):
        finance_irr.npv(0.10, [True, 1.1])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="strictly less than"):
        finance_irr.irr([-100.0, 110.0], lower_bound=0.5, upper_bound=0.1)
    with pytest.raises(ValueError, match="greater than -1.0"):
        finance_irr.irr([-100.0, 110.0], lower_bound=-1.0, upper_bound=0.5)

    assert finance_irr.irr([1e-13, 1e-13]) is None
    assert finance_irr.irr([0.0, 0.0, 0.0]) == 0.0
    assert finance_irr.irr([-1e-13, 1e-13]) == 0.0

    dates = [datetime(2026, 1, 1, 0, 0), datetime(2026, 1, 1, 12, 0)]
    # Sub-day delta (12h -> 0 whole days) documented under ACT/365.25 .days convention
    assert finance_irr.xnpv(0.10, [-100.0, 100.0], dates) == pytest.approx(0.0)


def test_find_b02a_15_parameter_solvers_deepcopy_and_narrow_exceptions() -> None:
    """FIND-B02A-15: nested base_overrides preserved; RuntimeError propagates; None NPV fails loud."""
    caller_overrides: Dict[str, Any] = {
        "tariff": {"lkr_per_kwh": 25.0, "escalable_om_lkr_per_kwh": 3.0}
    }
    cloned = param_solvers._clone_overrides(caller_overrides)
    param_solvers._set_tariff_override(cloned, 42.0)
    assert caller_overrides["tariff"]["lkr_per_kwh"] == 25.0
    assert cloned["tariff"]["escalable_om_lkr_per_kwh"] == 3.0

    def fake_eval(base_config_path: str, overrides: Dict[str, Any]) -> Dict[str, Any]:
        del base_config_path
        t = overrides["tariff"]["lkr_per_kwh"]
        # Ensure sibling key survived through verification too
        assert overrides["tariff"]["escalable_om_lkr_per_kwh"] == 3.0
        return {"project_npv": (t - 50.0) * 1_000_000.0}

    with mock.patch.object(
        param_solvers, "evaluate_with_overrides", side_effect=fake_eval
    ):
        res = param_solvers.solve_tariff_breakeven(
            "dummy.yaml",
            caller_overrides,
            metric="project_npv",
            target_value=0.0,
            bounds=(40.0, 60.0),
        )
    assert res.status == "converged"
    assert res.breakeven_value == pytest.approx(50.0, abs=0.1)
    assert caller_overrides["tariff"] == {
        "lkr_per_kwh": 25.0,
        "escalable_om_lkr_per_kwh": 3.0,
    }

    # Programming bug (RuntimeError) mid-bisection is not swallowed
    calls = {"n": 0}

    def buggy_eval(base_config_path: str, overrides: Dict[str, Any]) -> Dict[str, Any]:
        del base_config_path
        calls["n"] += 1
        t = overrides["tariff"]["lkr_per_kwh"]
        if calls["n"] <= 4:
            return {"project_irr": 0.05 + (t - 40.0) * 0.005}
        raise RuntimeError("unexpected programming bug")

    with (
        mock.patch.object(
            param_solvers, "evaluate_with_overrides", side_effect=buggy_eval
        ),
        pytest.raises(RuntimeError, match="unexpected programming bug"),
    ):
        param_solvers.solve_for_tariff_given_irr(
            "dummy.yaml", None, 0.12, bounds=(40.0, 80.0)
        )


def test_find_b02a_16_cliff_heuristics_retired_in_eqdist_epc_and_wacc() -> None:
    """FIND-B02A-16: no 1.0->100% cliff jump; explicit *_pct supported cleanly."""
    assert eqdist._normalise_percent(1.0, 0.0) == pytest.approx(1.0)
    with pytest.raises(ValueError, match="cliff"):
        epc_helper_v14._pct_or_zero(1.0)
    with pytest.raises(ValueError, match="cliff"):
        wacc_v14.compute_wacc_from_config(
            {
                "wacc": {
                    "mode": "fixed",
                    "discount_rate": 1.0,
                    "prudential_spread_bps": 0,
                }
            }
        )
    explicit_pct = wacc_v14.compute_wacc_from_config(
        {
            "wacc": {
                "mode": "fixed",
                "discount_rate_pct": 1.0,
                "prudential_spread_bps": 0,
            }
        }
    )
    assert explicit_pct["wacc_nominal"] == pytest.approx(0.01)


def test_find_b02a_17_conservative_augmentation_and_mmra_documented_920() -> None:
    """FIND-B02A-17: #920 conservative non-depreciated basis explicitly documented."""
    assert "#920" in inspect.getsource(cashflow_v14.calculate_single_year_cfads)
    assert "#920" in inspect.getsource(three_statement)


def test_find_b02a_18_strict_bool_whole_int_and_build_tax_series_interest_paid() -> (
    None
):
    """FIND-B02A-18: 'false' string and 5.5 years rejected; build_tax_series threads interest_paid."""
    bad_bool_cfg = _minimal_cashflow_cfg()
    bad_bool_cfg["tax"]["wht_gross_up"] = "false"
    with pytest.raises(ValueError, match="strict boolean"):
        cashflow_v14_tax.TaxConfig.from_yaml(bad_bool_cfg)

    bad_int_cfg = _minimal_cashflow_cfg()
    bad_int_cfg["tax"]["depreciation_years"] = 5.5
    with pytest.raises(ValueError, match="whole integer"):
        cashflow_v14_tax.TaxConfig.from_yaml(bad_int_cfg)

    with pytest.raises(ValueError, match="strict boolean"):
        eqdist._build_distribution_config(
            {
                "equity_distribution": {"enabled": "false"},
                "wacc": {"cost_of_equity": 0.12, "prudential_spread_bps": 0},
            }
        )

    cfg = _minimal_cashflow_cfg()
    rows_std = cashflow_v14.build_annual_rows(
        cfg,
        interest_expense_series=[1000.0] * 5,
        interest_paid_series=[400.0] * 5,
    )
    rows_eff = cashflow_v14.build_annual_rows_efficient(
        cfg,
        interest_expense_series=[1000.0] * 5,
        interest_paid_series=[400.0] * 5,
    )
    assert rows_eff[0]["wht_on_interest"] == pytest.approx(40.0)
    assert rows_eff[0]["wht_on_interest"] == pytest.approx(
        rows_std[0]["wht_on_interest"]
    )


def test_find_b02a_19_p90_ratio_gt_one_optional_llcr_and_empty_local_tenor() -> None:
    """FIND-B02A-19: P90 > P50 rejected; missing llcr stays None; empty local slice safe."""
    with pytest.raises(ValueError, match="cannot exceed"):
        p90_recomputed_downside.p90_energy_ratio(
            {"expected_results": {"net_aep_p50_gwh": 100.0, "net_aep_p90_gwh": 105.0}}
        )
    base_debt = {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "year": 1.0, "debt_period": 1, "cfads_usd": 200.0}
        ],
        "debt_service_total": [0.0, 100.0],
        "senior_fee_usd": [0.0, 0.0],
    }
    assert (
        p90_recomputed_downside._llcr(base_debt, base_debt, None, tenor=1, rate=0.08)
        is None
    )

    cov = fx_tenor_screening.compute_coverage_metrics(
        [{"year": 5, "dscr": 1.40}], local_years=3
    )
    assert math.isinf(cov["first_local_average_dscr"])
    assert cov["min_dscr"] == pytest.approx(1.40)


# =============================================================================
# B2b: FIND-B02B-06..16
# =============================================================================


def test_find_b02b_06_bess_project_economics_lcos_aligned_with_charging_and_capex() -> (
    None
):
    """FIND-B02B-06: attached LCOS reconciles landed capex, charging PV, and discharge MWh."""
    cfg = {
        "timeline": {"construction_years": 1},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.0, "allow_flat_fx": True},
        "generation": {
            "technologies": {
                "bess_unit": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "duration_h": 4.0,
                    "energy_mwh": 40.0,
                    "capex_usd": 10_000_000.0,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 5_000_000.0,
                    },
                }
            }
        },
        "bess_economics": {
            "enabled": True,
            "discharge_cycles_per_year": 365.0,
            "opex_lkr_per_year": 30_000_000.0,
            "capex": {
                "equipment_usd": 10_000_000.0,
                "freight_usd": 200_000.0,
                "customs_duty_pct": 0.10,
            },
            "charging": {
                "tariff_lkr_per_kwh": 20.0,
                "round_trip_efficiency": 0.85,
            },
        },
    }
    res_list = bess_project_economics.compute_bess_project_economics(
        cfg, discount_rate=0.10, project_years=10
    )
    assert res_list is not None and len(res_list) == 1
    pe = res_list[0]
    assert pe.lcos is not None
    assert pe.lcos.pv_capex_usd == pytest.approx(pe.landed_capex.landed_capex_usd)
    assert pe.lcos.pv_charging_usd > 0.0
    # Yr 1 discharge = 40 MWh * 365 = 14,600 MWh (not 0.68x = 9,928 MWh)
    annuity_10y = sum(1.0 / (1.10**t) for t in range(1, 11))
    assert pe.lcos.pv_discharged_mwh == pytest.approx(14_600.0 * annuity_10y)
    # Exact PV conservation: NPV_USD == PV(revenue_USD) - LCOS * PV(discharged_MWh)
    pv_rev_usd = sum(
        (rev / fx) / (1.10**t)
        for t, (rev, fx) in enumerate(
            zip(pe.revenue_lkr, pe.fx_lkr_per_usd, strict=True), start=1
        )
    )
    assert pe.lcos.lcos_usd_per_mwh is not None
    assert pe.npv_usd == pytest.approx(
        pv_rev_usd - pe.lcos.lcos_usd_per_mwh * pe.lcos.pv_discharged_mwh, rel=1e-12
    )


def test_find_b02b_07_unified_bess_availability_ld_formula() -> None:
    """FIND-B02B-07: 94% vs 97% guarantee yields identical 6.0% deduction in both modules."""
    frac = bess_revenue.availability_ld_deduction_fraction(94.0)
    assert frac == pytest.approx(0.06)
    assert bess_revenue._ld_availability_derate(94.0, tech="b") == pytest.approx(0.94)

    cfg = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "duration_h": 4.0,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 3_000_000.0,
                    },
                }
            }
        }
    }
    specs = bess_revenue.resolve_bess_specs(cfg)
    pack = bess_monthly_reconciliation.reconcile_bess_year_monthly(
        specs, 0, 300.0, monthly_availability_pct=[94.0] * 12
    )
    assert pack.annual_availability_ld_lkr == pytest.approx(
        0.06 * pack.annual_bess_revenue_lkr, rel=1e-12
    )


def test_find_b02b_08_terminal_balloon_maturity_cash_sweep_and_refinance() -> None:
    """FIND-B02B-08: maturity >= n retains unpaid cash_sweep residual and checks refinance."""
    sweep_out = debt_balloon._balloon_resolution_path(
        treatment="cash_sweep",
        balloon=5_000_000.0,
        cfads_ext=[100_000.0, 100_000.0, 150_000.0],
        debt_service_total=[0.0, 50_000.0, 50_000.0],
        construction_periods=1,
        timeline_periods=3,
        avg_rate=0.08,
        refi_tenor_years=0,
        refi_rate_premium=0.0,
    )
    assert sweep_out["resolution"] == pytest.approx([0.0, 0.0, 100_000.0])
    assert sweep_out["residual"] == pytest.approx(4_900_000.0)

    with pytest.raises(ValueError, match="refinance tenor"):
        debt_balloon._balloon_resolution_path(
            treatment="refinance",
            balloon=5_000_000.0,
            cfads_ext=[100_000.0, 100_000.0, 150_000.0],
            debt_service_total=[0.0, 50_000.0, 50_000.0],
            construction_periods=1,
            timeline_periods=3,
            avg_rate=0.08,
            refi_tenor_years=2,
            refi_rate_premium=0.01,
        )


def test_find_b02b_09_non_breakdown_capex_extractor_rejects_bool_neg_nan() -> None:
    """FIND-B02B-09: non-breakdown CAPEX extractor rejects bool, <=0, and NaN/Inf."""
    for bad in (True, False, -500.0, 0.0, float("nan"), float("inf"), "bad"):
        with pytest.raises(ValueError, match="finite positive"):
            debt_capex._extract_capex_base_usd({"capex": {"usd_total": bad}})


def test_find_b02b_10_debt_ratio_above_one_fails_loud() -> None:
    """FIND-B02B-10: debt_ratio > 1.0 raises instead of emitting balanced=False."""
    cfg = {
        "capex": {"usd_total": 100_000_000.0},
        "Financing_Terms": {
            "debt_ratio": 1.20,
            "tenor_years": 10,
            "target_dscr": 1.30,
            "construction_periods": 1,
            "construction_schedule": [1.0],
            "debt_drawdown_pct": [1.0],
            "rates": {"usd_nominal": 0.07},
        },
    }
    rows = [
        {"year": float(y), "cfads_usd": 20_000_000.0, "fx_rate": 300.0}
        for y in range(1, 11)
    ]
    with pytest.raises(ValueError, match="debt_ratio"):
        debt_plan.plan_debt(config=cfg, annual_rows=rows)


def test_find_b02b_11_dual_dscr_solved_gearing_refreshed_after_amortize_resize() -> (
    None
):
    """FIND-B02B-11: dual_dscr.solved_gearing matches actual resized gearing under amortize."""
    cfg = {
        "capex": {"usd_total": 100_000_000.0},
        "constraints": {"max_balloon_pct": 0.05},
        "Financing_Terms": {
            "debt_sizing": "dual_dscr",
            "debt_ratio": 0.85,
            "tenor_years": 5,
            "interest_only_years": 0,
            "amortization_style": "sculpted",
            "balloon_treatment": "amortize",
            "target_dscr": 1.20,
            "interest_rate_nominal": 0.08,
            "dscr_p99_downside_factor": 0.90,
            "construction_periods": 1,
            "construction_schedule": [1.0],
            "debt_drawdown_pct": [1.0],
            "mix": {"usd_commercial_min": 1.0},
            "rates": {"usd_nominal": 0.08},
            "reserves": {"dsra_months": 6.0},
        },
    }
    rows = [
        {"year": float(y), "cfads_usd": 12_000_000.0, "fx_rate": 300.0}
        for y in range(1, 11)
    ]
    res = debt_plan.plan_debt(config=cfg, annual_rows=rows)
    actual_gearing = res["debt_total"] / 100_000_000.0
    assert res["dual_dscr"]["amortization_resized"] is True
    assert res["dual_dscr"]["solved_gearing"] == pytest.approx(actual_gearing, rel=1e-9)
    assert res["dual_dscr"]["pre_amortization_solved_gearing"] > actual_gearing


def test_find_b02b_12_spv_waterfall_disabled_ltsa_does_not_leak_opex() -> None:
    """FIND-B02B-12: deduct_wind_ltsa=False does not drop carved OPEX."""
    wl, bl, lom, carved = spv_land_lease_waterfall._allocate_opex_lines(
        opex_total=500_000.0,
        base_lease_target=0.0,
        wind_ltsa_target=150_000.0,
        bess_ltsa_target=50_000.0,
        reconciliation_mode="scenario_opex_inclusive_no_double_count",
        deduct_wind_ltsa=False,
        deduct_bess_ltsa=True,
    )
    assert wl == 0.0
    assert bl == pytest.approx(50_000.0)
    assert lom == pytest.approx(450_000.0)
    assert (wl + bl + lom + carved) == pytest.approx(500_000.0)


def test_find_b02b_13_debt_rate_and_gearing_cliff_remediated() -> None:
    """FIND-B02B-13: 1.0 cliff rejected on dual-scale fields; explicit *_pct: 1.0 -> 0.01."""
    with pytest.raises(ValueError, match="cliff"):
        debt_helpers._rate_decimal(1.0)
    assert debt_helpers._rate_decimal(1.0, explicit_pct=True) == pytest.approx(0.01)
    assert debt_schedules._resolve_tranche_rate(
        {"usd_nominal_pct": 1.0}, "usd_nominal", "usd_commercial_min"
    ) == pytest.approx(0.01)
    with pytest.raises(ValueError, match="cliff"):
        debt_terms._extract_financing_terms(
            {"Financing_Terms": {"debt_pct": 1.0, "construction_periods": 1}}
        )
    with pytest.raises(ValueError, match="cliff"):
        debt_sizing.resolve_debt_sizing_terms(
            {
                "Financing_Terms": {
                    "debt_pct": 1.0,
                    "target_dscr": 1.3,
                    "tenor_years": 10,
                    "construction_periods": 1,
                }
            }
        )


def test_find_b02b_14_bess_project_economics_strict_booleans() -> None:
    """FIND-B02B-14: string 'false' rejected on enabled and warranty_is_dutiable."""
    with pytest.raises(ValueError, match="strict boolean"):
        bess_project_economics.bess_economics_requested(
            {"bess_economics": {"enabled": "false"}}
        )
    with pytest.raises(ValueError, match="strict boolean"):
        bess_project_economics.resolve_landed_capex(
            {
                "bess_economics": {
                    "capex": {
                        "equipment_usd": 100.0,
                        "optional_warranty_usd": 20.0,
                        "warranty_is_dutiable": "false",
                    }
                }
            },
            fx_rate_lkr_per_usd=300.0,
        )


def test_find_b02b_15_bess_revenue_conflicting_availability_and_tabular_guard() -> None:
    """FIND-B02B-15: simultaneous availability_factor + monthly_availability_pct fails loud."""
    cfg = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "duration_h": 4.0,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 3_000_000.0,
                        "availability_factor": 0.5,
                        "monthly_availability_pct": 98.0,
                    },
                }
            }
        }
    }
    with pytest.raises(ValueError, match="cannot combine"):
        bess_revenue.resolve_bess_specs(cfg)

    with pytest.raises(ValueError, match="cannot exceed BOL anchor"):
        bess_revenue.mdsc_soh_for_year(
            {"soh_model": "tabular_curve", "soh_curve": (0.90, 0.95)}, 1
        )


def test_find_b02b_16_dated_schedule_lkr_opening_balance_not_inflated() -> None:
    """FIND-B02B-16: within-tolerance overpayment records true opening balance 30000.00."""
    dated = debt_dated.TrancheDatedSchedule(
        tranche="LKR",
        currency="LKR",
        source="test",
        source_reference="test-ref",
        native_schedule=mock.MagicMock(),
        period_tuples_native=((1500.0, 30000.02, 31500.02),),
        total_interest_native=1500.0,
        total_principal_native=30000.02,
        total_service_native=31500.02,
    )
    _, _, _, detail = debt_dated.apply_dated_schedule_lkr(
        dated,
        principal_after_idc_usd=100.0,
        construction_periods=0,
        timeline_periods=1,
        fx_rates=[300.0],
    )
    assert detail["balance_lkr_opening"][0] == pytest.approx(30000.00, abs=1e-9)
    assert detail["balance_lkr_remaining"] == 0.0


# =============================================================================
# B2c: FIND-B02C-03..12
# =============================================================================


def test_find_b02c_03_fx_history_missing_sha256_and_unknown_frequency(
    tmp_path: Path,
) -> None:
    """FIND-B02C-03: verify_sha256=True requires valid 64-hex sha256; unknown freq raises."""
    csv_p = tmp_path / "fx.csv"
    csv_p.write_text("date,lkr_per_usd\n2025-01-01,300.0\n2025-01-08,303.0\n")
    prov_p = tmp_path / "fx.json"
    prov_p.write_text(json.dumps({"provider": "BIS"}))

    with pytest.raises(ValueError, match="64-hex 'sha256'"):
        load_pinned_history(csv_p, prov_p, verify_sha256=True)

    series = load_pinned_history(csv_p, prov_p, verify_sha256=False)
    with pytest.raises(ValueError, match="Unsupported FX frequency"):
        _annualization_factor("quarterly")
    with pytest.raises(ValueError, match="Unsupported FX frequency"):
        to_periodic(series, frequency="quarterly")
    with pytest.raises(ValueError, match="Unsupported FX frequency"):
        calibrate_fx(series, pinned_spot=300.0, frequency="quarterly")


def test_find_b02c_04_native_capex_rejects_conflicting_spot_on_first_normalize() -> (
    None
):
    """FIND-B02C-04: spot != authored conversion rate raises instead of overwriting."""
    cfg = {
        "fx": {"start_lkr_per_usd": 350.0},
        "capex": {
            "input": {
                "amount": 300_000_000.0,
                "currency": "LKR",
                "price_date": "2026-01-01",
                "financial_close_date": "2026-01-01",
                "conversion": {
                    "rate_lkr_per_usd": 300.0,
                    "date": "2026-01-01",
                    "source": "CBSL quote at 300",
                    "basis": "financial_close",
                },
            }
        },
    }
    with pytest.raises(ValueError, match="disagrees with fx.start_lkr_per_usd"):
        native_cost_inputs.normalize_native_capex(cfg)


def test_find_b02c_05_fx_exposure_currency_mismatch_and_interest_usd_separation() -> (
    None
):
    """FIND-B02C-05: USD revenue + LKR debt has positive VaR; USD interest stays in interest_usd."""
    block_usd_debt = compute_fx_structured_block(
        config={"fx": {"revenue_currencies": ["LKR"]}},
        debt_result={"principal_by_tranche": {"usd": 10_000_000.0}},
        annual_rows=[
            {"year": 1, "revenue_lkr": 500_000_000.0, "interest_usd": 750_000.0}
        ],
    )
    v0 = block_usd_debt.volumetry[0]
    assert v0.interest_lkr == pytest.approx(0.0)
    assert v0.interest_usd == pytest.approx(750_000.0)
    assert v0.total_usd_exposure_equivalent == pytest.approx(10_000_000.0)

    block_usd_rev_lkr_debt = compute_fx_structured_block(
        config={"fx": {"revenue_currencies": ["USD"]}},
        debt_result={"principal_by_tranche": {"lkr": 10_000_000.0}},
        annual_rows=[{"year": 1, "revenue_usd": 2_000_000.0}],
    )
    curve = FXCurveOutput(years=[1], lkr_usd=[300.0])
    risk = compute_fx_risk_profile(
        fx_block=block_usd_rev_lkr_debt, fx_curve=curve, var_shock_pct=0.05
    )
    assert risk.var_95_usd_million == pytest.approx(0.50)
    assert risk.revenues_lkr_pct == pytest.approx(0.0)


def test_find_b02c_06_fx_contracts_risk_profile_and_fetch_reject_nan_inf_neg() -> None:
    """FIND-B02C-06: NaN/Inf/bool and non-positive rates rejected across FX contracts/fetch."""
    with pytest.raises(ValueError):
        FXCurveOutput(years=[0], lkr_usd=[float("nan")])
    with pytest.raises(ValueError):
        FXCurveOutput(years=[0], lkr_usd=[300.0], lkr_cny=[float("nan")])
    with pytest.raises(ValueError):
        FXVolumetry(period=0, total_debt_lkr=float("nan"), total_debt_usd=0.0)
    with pytest.raises(ValueError):
        FXRiskProfile(
            var_95_usd_million=float("nan"),
            cvar_95_usd_million=1.0,
            debt_lkr_pct=0.0,
            debt_usd_pct=100.0,
        )
    block = FXStructuredBlock()
    curve = FXCurveOutput(years=[0], lkr_usd=[300.0])
    with pytest.raises(ValueError, match="var_shock_pct"):
        compute_fx_risk_profile(
            fx_block=block, fx_curve=curve, var_shock_pct=float("inf")
        )
    with pytest.raises(ValueError, match="pinned_rate"):
        FXRequestConfig(
            base_currency="USD",
            quote_currency="LKR",
            reference_mode="latest",
            provider="p",
            endpoint="https://example.com",
            reference_url="https://example.com",
            pinned_rate=-10.0,
            pinned_as_of="2026-01-01",
            drift_tolerance_pct=5.0,
        )
    with pytest.raises(ValueError, match="lkr_per_usd"):
        FXRate(
            lkr_per_usd=float("nan"),
            as_of_utc="2026-01-01",
            provider="p",
            source_url="https://example.com",
        )


def test_find_b02c_07_compute_fx_curve_rejects_conflicting_spot_lkr_usd() -> None:
    """FIND-B02C-07: conflicting fx.start_lkr_per_usd vs fx.curve.spot_lkr_usd fails loud."""
    with pytest.raises(ValueError, match="Conflicting FX spot"):
        compute_fx_curve(
            config={
                "fx": {
                    "start_lkr_per_usd": 300.0,
                    "annual_depr": 0.03,
                    "curve": {"spot_lkr_usd": 350.0},
                }
            },
            annual_rows=[{"year": 1}, {"year": 2}],
        )
    aligned = compute_fx_curve(
        config={"fx": {"annual_depr": 0.03, "curve": {"spot_lkr_usd": 350.0}}},
        annual_rows=[{"year": 1}, {"year": 2}],
    )
    assert aligned.lkr_usd == pytest.approx([350.0, 360.5])


def test_find_b02c_08_tax_verifier_ebitda_cap_levy_basis_and_expiry_fields() -> None:
    """FIND-B02C-08: EBITDA cap verified on re-hashed payload; levy capitalized; expiry recorded."""
    atad = tax_reg.get_tax_regime("uk_eu_atad_reference_v1")
    res = atad.assess_tax_schedule(
        tax_reg.TaxRegimeInput(
            project_id="rem06-atad",
            taxpayer_entity="SPV",
            currency="EUR",
            periods=(
                tax_reg.AnnualBookAndTaxPeriodInput(
                    year=2026,
                    ebitda=F(1_000),
                    interest_expense=F(500),
                    debt_instrument_value=F(0),
                    issued_capital_and_reserves=F(1_000),
                    evidence_ref="EV-ATAD-2026",
                    book_depreciation=F(0),
                ),
            ),
        )
    )
    tampered = res.to_canonical_dict()
    # Bypass 30% EBITDA cap (300 -> 500 deductible, 0 disallowed, TI 700 -> 500) and re-sign
    row0 = dict(tampered["annual_rows"][0])
    row0["deductible_interest"] = "500"
    row0["disallowed_interest"] = "0"
    row0["closing_disallowed_interest_pool"] = "0"
    row0["taxable_income"] = "500"
    row0["gross_cit"] = "125"
    row0["cash_tax_payable"] = "125"
    row0["total_tax_and_levy_cash_outflow"] = "125"
    tampered["annual_rows"] = [row0]
    tampered["total_gross_cit"] = "125"
    tampered["total_cash_tax_payable"] = "125"
    tampered["total_tax_and_levy_cash_outflow"] = "125"
    unsigned = {k: v for k, v in tampered.items() if k != "schedule_sha256"}
    tampered["schedule_sha256"] = tax_reg._compute_schedule_sha256(unsigned)
    with pytest.raises(tax_reg.TaxRegimeError, match="EBITDA-cap"):
        tax_reg.verify_tax_schedule_result(tampered)

    # LATAM 5% non-recoverable capex levy capitalized into 10-yr SL depreciation:
    latam = tax_reg.get_tax_regime("latam_wht_reference_v1")
    latam_res = latam.assess_tax_schedule(
        tax_reg.TaxRegimeInput(
            project_id="rem06-latam",
            taxpayer_entity="SPV",
            currency="USD",
            periods=(
                tax_reg.AnnualBookAndTaxPeriodInput(
                    year=2026,
                    ebitda=F(5_000),
                    interest_expense=F(0),
                    debt_instrument_value=F(0),
                    issued_capital_and_reserves=F(10_000),
                    evidence_ref="EV-LATAM-2026",
                    book_depreciation=F(1_000),
                    capex_addition=F(10_000),
                ),
            ),
        )
    )
    assert latam_res.annual_rows[0].indirect_tax_non_recoverable == F(500)
    assert latam_res.annual_rows[0].tax_depreciation == F(1_050)


def test_find_b02c_09_capex_price_basis_nan_guard_and_nested_breakdown() -> None:
    """FIND-B02C-09: NaN rejected; nested breakdown dicts escalated recursively."""
    base_cfg = {
        "project": {"cod_year": 2027},
        "Financing_Terms": {"construction_periods": 1, "construction_schedule": [1.0]},
        "capex": {
            "price_basis": {
                "price_year": 2025,
                "escalation_pct": 10.0,
                "source": "test",
            }
        },
    }
    nan_total = copy.deepcopy(base_cfg)
    nan_total["capex"]["usd_total"] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        capex_price_basis.apply_capex_price_basis(nan_total)

    nan_bd = copy.deepcopy(base_cfg)
    nan_bd["capex"]["breakdown"] = {"nested": {"turbines_usd": float("nan")}}
    with pytest.raises(ValueError, match="non-finite"):
        capex_price_basis.apply_capex_price_basis(nan_bd)

    nested_ok = copy.deepcopy(base_cfg)
    nested_ok["capex"]["usd_total"] = 100.0
    nested_ok["capex"]["breakdown"] = {"bop": {"civil_usd": 40.0}, "turbines_usd": 60.0}
    out = capex_price_basis.apply_capex_price_basis(nested_ok)
    factor = out["capex"]["price_basis_applied"]["factor"]
    assert out["capex"]["breakdown"]["bop"]["civil_usd"] == pytest.approx(40.0 * factor)
    assert out["capex"]["breakdown"]["turbines_usd"] == pytest.approx(60.0 * factor)


def test_find_b02c_10_wbs_lifecycle_cost_verify_accepts_decimal_payload() -> None:
    """FIND-B02C-10: programmatic Decimal dict hashes deterministically without TypeError."""
    payload_dec = {
        "schema_version": "ann-c-wbs-lifecycle-v1",
        "price_basis_id": "PB-2026",
        "price_vintage_date": "2026-01-15",
        "fx_date": "2026-01-15",
        "fx_source": "CBSL spot reference",
        "fx_lkr_per_usd": Decimal("300.00"),
        "lines": [
            {
                "wbs_code": "1.1",
                "asset_id": "WTG-01",
                "component_id": "NAC-01",
                "cost_category": "capex",
                "currency": "USD",
                "native_amount": Decimal("1000000.50"),
                "evidence_id": "EV-OEM-001",
            }
        ],
        "summary": {
            "capex_usd": 1_000_000.50,
            "opex_annual_usd": 0.0,
            "replacement_usd": 0.0,
            "decommissioning_usd": 0.0,
            "lifecycle_total_usd": 1_000_000.50,
        },
    }
    payload_str = json.loads(
        json.dumps(wbs_lifecycle_cost_verify._canonicalize_for_json(payload_dec))
    )
    r_dec = wbs_lifecycle_cost_verify.verify_wbs_lifecycle_cost_ledger(payload_dec)
    r_str = wbs_lifecycle_cost_verify.verify_wbs_lifecycle_cost_ledger(payload_str)
    assert r_dec.ledger_sha256 == r_str.ledger_sha256
    assert r_dec.capex_usd == pytest.approx(1_000_000.50)


def test_find_b02c_11_arch01_tax_rate_and_ann_c_zero_magic_constants() -> None:
    """FIND-B02C-11: bridge loads default_terms().cit_standard_rate; ANN-C passes scan_file."""
    bridge_src = inspect.getsource(project_accounting_bridge)
    assert "Fraction(3, 10)" not in bridge_src
    assert "default_terms().cit_standard_rate" in bridge_src
    assert scan_file(REPO_ROOT / "finance/ann_c_tax_finance_feedback.py") == []
    assert scan_file(REPO_ROOT / "finance/ann_c_lifecycle_books.py") == []


def test_find_b02c_12_fx_calibration_span_duplicate_dates_and_mc_capex_dscr() -> None:
    """FIND-B02C-12: duplicate dates rejected; excluded peg years removed from span; min_dscr guarded."""
    with pytest.raises(ValueError, match="duplicate"):
        FXHistorySeries(
            provider="BIS",
            frequency="daily",
            unit="LKR per 1 USD",
            dates=("2025-01-01", "2025-01-01"),
            rates=(300.0, 301.0),
            fetched_as_of="2025-01-02",
            source_endpoint="https://example.com",
        )

    s = FXHistorySeries(
        provider="BIS",
        frequency="daily",
        unit="LKR per 1 USD",
        dates=("2019-01-01", "2021-01-01", "2023-01-01"),
        rates=(180.0, 200.0, 360.0),
        fetched_as_of="2023-01-02",
        source_endpoint="https://example.com",
    )
    span_excl = _usable_series_span_years(
        s, regimes=DEFAULT_REGIMES, excluded_regimes=DEFAULT_EXCLUDED_REGIMES
    )
    span_all = _usable_series_span_years(
        s, regimes=DEFAULT_REGIMES, excluded_regimes=frozenset()
    )
    assert span_excl < span_all

    # mc_capex fails loud when min_dscr is None or NaN
    cfg = {"capex": {"usd_total": 10_000_000.0}}
    for bad_dscr in (None, float("nan"), True):
        fake_out = {
            "kpis": {
                "project_irr": 0.10,
                "equity_irr": 0.12,
                "project_npv": 1_000_000.0,
                "min_dscr": bad_dscr,
            }
        }
        with (
            mock.patch(
                "analytics.evaluation_v14.evaluate_with_overrides",
                return_value=fake_out,
            ),
            mock.patch(
                "analytics.evaluation_v14.evaluated_scenario_config",
                side_effect=lambda c: c,
            ),
            pytest.raises(ValueError, match="min_dscr"),
        ):
            mc_capex.run_capex_mc(cfg, n_samples=2, sigma_pct=5.0, seed=42)
