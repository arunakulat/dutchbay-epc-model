"""Tests for the V17-E3b opt-in BESS SPV CFADS & CAPEX integration toggle (#3057).

Verifies:
1. Bit-identical default-off parity when ``bess_economics.fold_into_spv_cfads`` is
   omitted vs ``False`` across canonical standalone BESS and hybrid scenarios.
2. Independent ``TEST-01`` closed-form CAPEX and CFADS delta oracles (both ``tax_rate=0``
   and ``tax_rate=0.30`` unlevered OPEX shield + straight-line depreciation shield),
   proving zero double-counting of ``bess_revenue_lkr``, ``bess_augmentation_capex_lkr``,
   or project-level ``opex_lkr``.
3. Monotonic driver responsiveness when doubling ``charging.tariff_lkr_per_kwh`` on
   both DSCR-sculpted sizing (``max_debt_usd``) and fixed-debt coverage (``min_dscr``),
   as well as ``project_npv`` and ``project_irr``.
4. Full three-statement (P&L / Cash Flow / Balance Sheet) and equity-waterfall tie-out,
   monthly cascade / sub-annual allocation parity, and CAPEX Monte Carlo non-duplication.
5. Strict fail-closed validation on hostile types, disabled parent block, missing required
   inputs, negative tariffs, missing capacity-charge BESS, and out-of-horizon warranty years.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, cast

import numpy as np
import pytest

from analytics.core.metrics import _derive_capex_usd
from analytics.cost.mc_capex import run_capex_mc
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from analytics.three_statement import (
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from finance.bess_project_economics import (
    bess_folded_landed_capex_usd,
    bess_spv_cfads_fold_requested,
    has_folded_bess_capex,
    resolve_bess_spv_cfads_fold_series,
    resolve_bess_spv_cfads_fold_spec,
)
from finance.cashflow_v14 import (
    build_annual_cfads,
    build_annual_rows,
    build_annual_rows_efficient,
)
from finance.debt_v14 import _extract_capex_usd
from finance.monthly_cascade_v14 import build_monthly_cascade
from finance.period_grid_v14 import PeriodGrid
from finance.subannual_rows_v14 import build_subannual_rows

REPO_ROOT = Path(__file__).resolve().parents[2]


def _analytical_hybrid_bess_config(
    *,
    fold_into_spv_cfads: Any = False,
    tax_rate: float = 0.0,
    depreciation_method: str = "none",
    depreciation_years: int = 5,
    charging_tariff_lkr_per_kwh: float = 12.0,
    tariff_lkr_per_kwh: float = 30.0,
    debt_sizing: str = "dscr",
    debt_ratio: float = 0.65,
    project_life_years: int = 5,
    contract_years: int = 5,
    include_landed_capex: Any = True,
    include_charging_cost: Any = True,
    include_warranty_draws: Any = True,
) -> Dict[str, Any]:
    """Build a fully deterministic, hand-computable wind + capacity-charge BESS SPV case."""
    bess_econ: Dict[str, Any] = {
        "enabled": True,
        "capex": {
            "equipment_usd": 4_000_000.0,
            "freight_usd": 200_000.0,
            "optional_warranty_usd": 300_000.0,
            "warranty_is_dutiable": False,
            "customs_duty_pct": 0.10,
        },
        "discharge_cycles_per_year": 300.0,
        "charging": {
            "tariff_lkr_per_kwh": charging_tariff_lkr_per_kwh,
            "round_trip_efficiency": 0.80,
        },
        "opex_lkr_per_year": 30_000_000.0,
        "warranty_schedule": [
            {"year": 2, "lkr": 15_000_000.0},
            {"year": 4, "lkr": 25_000_000.0},
        ],
        "sources": ["Synthetic analytical oracle fixture (#3057)"],
        "notes": "Analytical closed-form hybrid SPV test case.",
    }
    if fold_into_spv_cfads is not Ellipsis:
        bess_econ["fold_into_spv_cfads"] = fold_into_spv_cfads
    if include_landed_capex is not Ellipsis:
        bess_econ["include_landed_capex_in_spv_capex"] = include_landed_capex
    if include_charging_cost is not Ellipsis:
        bess_econ["include_charging_cost_in_spv_opex"] = include_charging_cost
    if include_warranty_draws is not Ellipsis:
        bess_econ["include_warranty_draws_in_spv_opex"] = include_warranty_draws

    return {
        "scenario_name": "analytical_hybrid_bess_v17_3057",
        "project": {
            "name": "Analytical Wind + BESS SPV (#3057)",
            "capacity_mw": 50.0,
            "capacity_factor": 0.40,
            "degradation": 0.0,
            "grid_loss_pct": 0.0,
            "curtailment_pct": 0.0,
            "life_years": project_life_years,
            "cod_year": 2028,
        },
        "generation": {
            "technologies": {
                "wind": {
                    "type": "wind",
                    "capacity_mw": 50.0,
                    "capacity_factor": 0.40,
                    "degradation_pct": 0.0,
                    "aep_gwh": 175.2,
                    "capex_usd": 25_000_000.0,
                },
                "bess_1": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "energy_mwh": 40.0,
                    "duration_h": 4.0,
                    "capex_usd": 4_000_000.0,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 2_000_000.0,
                        "contract_years": contract_years,
                        "availability_factor": 1.0,
                        "dispatchable_ratio": 1.0,
                        "mdsc_fade_pct_annual": 0.02,
                        "augmentation_schedule": [
                            {
                                "year": 3,
                                "capex_usd": 200_000.0,
                                "restore_to_soh": 1.0,
                            }
                        ],
                    },
                },
            }
        },
        "tariff": {
            "lkr_per_kwh": tariff_lkr_per_kwh,
            "tariff_type": "fixed",
            "ppa_term_years": project_life_years,
        },
        "capex": {
            "cost_basis_year": 2027,
            "estimate_class": 3,
            "usd_total": 25_000_000.0,
            "uncertainty_pct": 10.0,
        },
        "opex": {
            "usd_per_year": 500_000.0,
            "escalation_pct": 0.0,
        },
        "tax": {
            "corporate_tax_rate": tax_rate,
            "tax_holiday_route": "none",
            "tax_holiday_years": 0,
            "tax_holiday_start_year": 1,
            "depreciation_method": depreciation_method,
            "depreciation_years": depreciation_years,
            "depreciation_start_year": 1,
            "enhanced_capital_allowance_multiple": 1.5,
            "enhanced_allowance_applies": False,
            "loss_carryforward_years": 6,
            "wht_on_interest_to_nonresidents": 0.0,
            "wht_on_interest_enabled": False,
            "wht_gross_up": False,
            "wht_on_dividends": 0.0,
            "wht_on_dividends_enabled": False,
            "interest_deductibility": False,
            "capitalize_idc_in_depreciable_base": False,
        },
        "statutory": {
            "success_fee_pct": 0.0,
            "env_surcharge_pct": 0.0,
            "social_services_levy_pct": 0.0,
        },
        "risk_adjustment": {
            "cfads_haircut_pct": 0.0,
        },
        "fx": {
            "start_lkr_per_usd": 300.0,
            "annual_depr": 0.0,
        },
        "Financing_Terms": {
            "debt_ratio": debt_ratio,
            "debt_sizing": debt_sizing,
            "dscr_p99_downside_factor": 0.90,
            "balloon_treatment": "cash_sweep",
            "tenor_years": min(4, project_life_years),
            "interest_only_years": 0,
            "interest_rate_nominal": 0.06,
            "amortization_style": "sculpted",
            "target_dscr": 1.30,
            "min_dscr": 1.20,
            "mix": {
                "lkr_max": 0.0,
                "dfi_max": 0.0,
                "usd_commercial_min": 1.0,
            },
            "rates": {
                "usd_nominal": 0.06,
                "usd_commercial_min": 0.06,
            },
            "reserves": {
                "dsra_months": 6,
            },
            "fees": {
                "upfront_pct": 0.0,
            },
        },
        "returns": {
            "project_life_years": project_life_years,
            "project_discount_rate": 0.10,
            "equity_discount_rate": 0.12,
        },
        "constraints": {
            "max_balloon_pct": 0.10,
            "min_dscr_covenant": 1.30,
        },
        "timeline": {
            "construction_years": 1,
            "ops_years": project_life_years,
        },
        "bess_economics": bess_econ,
    }


def _hand_soh_series() -> List[float]:
    """Exact 5-year SoH curve for 2%/yr fade with Year-3 augmentation restoring SoH to 1.0."""
    # t=0 (Year 1): 1.0
    # t=1 (Year 2): 0.98
    # t=2 (Year 3): augmented at Year 3 to restore_to_soh=1.0 -> 1.0
    # t=3 (Year 4): 1.0 * 0.98 = 0.98
    # t=4 (Year 5): 1.0 * 0.98^2 = 0.9604
    return [1.0, 0.98, 1.0, 0.98, 0.98**2]


# ─────────────────────────────────────────────────────────────────────────────
# 1. Bit-identical default-off parity oracles
# ─────────────────────────────────────────────────────────────────────────────


def test_default_off_absent_vs_false_is_bit_identical_on_committed_scenarios() -> None:
    """``fold_into_spv_cfads`` omitted vs ``False`` produces 100% bit-identical outputs."""
    wind_bess_path = REPO_ROOT / "scenarios" / "dutchbay_wind_bess_2026.yaml"
    cfg_omitted = copy.deepcopy(dict(load_scenario_config(wind_bess_path)))
    assert cfg_omitted["bess_economics"]["enabled"] is True
    assert "fold_into_spv_cfads" not in cfg_omitted["bess_economics"]

    cfg_false = copy.deepcopy(cfg_omitted)
    cfg_false["bess_economics"]["fold_into_spv_cfads"] = False

    res_omitted = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_omitted, return_full_result=True),
    )
    res_false = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_false, return_full_result=True),
    )

    assert "bess_spv_cfads_fold" not in res_omitted
    assert "bess_spv_cfads_fold" not in res_false

    for kpi_key in (
        "project_irr",
        "equity_irr",
        "project_npv",
        "equity_npv",
        "min_dscr",
        "max_debt_usd",
        "total_cfads_usd",
    ):
        assert res_omitted["kpis"][kpi_key] == res_false["kpis"][kpi_key], kpi_key

    assert res_omitted["kpis"] == res_false["kpis"]
    assert res_omitted["annual_rows"] == res_false["annual_rows"]
    assert res_omitted["debt_result"] == res_false["debt_result"]
    assert res_omitted["equity_distribution"] == res_false["equity_distribution"]

    for row in res_false["annual_rows"]:
        assert row["bess_charging_cost_lkr"] == 0.0
        assert row["bess_warranty_draw_lkr"] == 0.0


def test_standalone_bess_scenario_absent_block_vs_fold_false_is_bit_identical() -> None:
    """Adding ``bess_economics`` with ``fold_into_spv_cfads: False`` changes zero SPV KPIs."""
    ceb_path = REPO_ROOT / "scenarios" / "ceb_bess_10mw_capacity_charge.yaml"
    cfg_no_block = copy.deepcopy(dict(load_scenario_config(ceb_path)))
    cfg_fold_false = copy.deepcopy(cfg_no_block)
    cfg_fold_false["bess_economics"] = {
        "enabled": True,
        "fold_into_spv_cfads": False,
        "capex": {"equipment_usd": 5_000_000.0, "customs_duty_pct": 0.10},
        "discharge_cycles_per_year": 300.0,
        "charging": {"tariff_lkr_per_kwh": 15.0, "round_trip_efficiency": 0.85},
        "warranty_schedule": [{"year": 5, "lkr": 20_000_000.0}],
    }

    res_base = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_no_block, return_full_result=True),
    )
    res_false = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_fold_false, return_full_result=True),
    )

    assert res_base["kpis"] == res_false["kpis"]
    assert res_base["annual_rows"] == res_false["annual_rows"]
    assert res_base["debt_result"] == res_false["debt_result"]
    assert res_base["equity_distribution"] == res_false["equity_distribution"]


# ─────────────────────────────────────────────────────────────────────────────
# 2. Closed-form TEST-01 CAPEX & CFADS delta oracles + zero double-counting
# ─────────────────────────────────────────────────────────────────────────────


def test_closed_form_zero_tax_cfads_and_capex_delta_oracle() -> None:
    """Independent closed-form ``tax_rate=0`` oracle for CAPEX, CFADS, and zero double-counting."""
    cfg_base = _analytical_hybrid_bess_config(fold_into_spv_cfads=False, tax_rate=0.0)
    cfg_folded = _analytical_hybrid_bess_config(fold_into_spv_cfads=True, tax_rate=0.0)

    # Hand-computed landed CIF + freight + duty + non-dutiable warranty CAPEX:
    # dutiable_base = 4,000,000 + 200,000 = 4,200,000 USD
    # duty = 10% * 4,200,000 = 420,000 USD
    # landed_capex_usd = 4,200,000 + 420,000 + 300,000 = 4,920,000 USD
    hand_landed_capex_usd = 4_920_000.0
    hand_landed_capex_lkr = hand_landed_capex_usd * 300.0

    total_capex_base = _extract_capex_usd(copy.deepcopy(cfg_base))
    total_capex_folded = _extract_capex_usd(copy.deepcopy(cfg_folded))
    assert total_capex_base == pytest.approx(25_000_000.0, rel=0.0, abs=1e-9)
    assert total_capex_folded - total_capex_base == pytest.approx(
        hand_landed_capex_usd, rel=0.0, abs=1e-9
    )
    assert _derive_capex_usd(cfg_folded) - _derive_capex_usd(cfg_base) == pytest.approx(
        hand_landed_capex_usd, rel=0.0, abs=1e-9
    )

    res_base = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_base, return_full_result=True),
    )
    res_folded = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_folded, return_full_result=True),
    )

    # Verify both annual row builders and build_annual_cfads agree identically when folded.
    rows_std = build_annual_rows(copy.deepcopy(cfg_folded))
    rows_eff = build_annual_rows_efficient(copy.deepcopy(cfg_folded))
    cfads_vec = build_annual_cfads(copy.deepcopy(cfg_folded))
    assert rows_std == rows_eff
    assert cfads_vec == [r["cfads_final_lkr"] for r in rows_std]

    soh_series = _hand_soh_series()
    hand_warranty_by_year = {1: 0.0, 2: 15_000_000.0, 3: 0.0, 4: 25_000_000.0, 5: 0.0}
    hand_charging_series: List[float] = []

    for idx, (r_base, r_fold) in enumerate(
        zip(res_base["annual_rows"], res_folded["annual_rows"], strict=True)
    ):
        year = idx + 1
        hand_discharge_mwh = 40.0 * 300.0 * soh_series[idx]
        hand_charging_lkr = (hand_discharge_mwh / 0.80) * 1000.0 * 12.0
        hand_warranty_lkr = hand_warranty_by_year[year]
        hand_charging_series.append(hand_charging_lkr)

        # CRITICAL R3 zero-double-counting assertions:
        assert r_fold["bess_revenue_lkr"] == r_base["bess_revenue_lkr"]
        assert r_fold["generation_revenue_lkr"] == r_base["generation_revenue_lkr"]
        assert r_fold["revenue_lkr"] == r_base["revenue_lkr"]
        assert (
            r_fold["bess_augmentation_capex_lkr"]
            == r_base["bess_augmentation_capex_lkr"]
        )
        if year == 3:
            assert r_fold["bess_augmentation_capex_lkr"] == pytest.approx(
                200_000.0 * 300.0, rel=1e-12
            )
        assert r_fold["opex_lkr"] == r_base["opex_lkr"]

        # Transparent folded columns:
        assert r_base["bess_charging_cost_lkr"] == 0.0
        assert r_base["bess_warranty_draw_lkr"] == 0.0
        assert r_fold["bess_charging_cost_lkr"] == pytest.approx(
            hand_charging_lkr, rel=1e-12
        )
        assert r_fold["bess_warranty_draw_lkr"] == pytest.approx(
            hand_warranty_lkr, rel=1e-12
        )

        # Exact closed-form CFADS delta:
        expected_delta_lkr = -(hand_charging_lkr + hand_warranty_lkr)
        assert (r_fold["cfads_final_lkr"] - r_base["cfads_final_lkr"]) == pytest.approx(
            expected_delta_lkr, rel=1e-12
        )
        assert (r_fold["cfads_usd"] - r_base["cfads_usd"]) == pytest.approx(
            expected_delta_lkr / 300.0, rel=1e-12
        )

    # Verify result metadata summary block and active HOLD preservation:
    fold_meta = res_folded["bess_spv_cfads_fold"]
    assert res_folded["scenario_result"]["metadata"]["bess_spv_cfads_fold"] == fold_meta
    assert fold_meta["folded"] is True
    assert fold_meta["technology"] == "bess_1"
    assert fold_meta["incremental_landed_capex_usd"] == pytest.approx(
        hand_landed_capex_usd
    )
    assert fold_meta["incremental_landed_capex_lkr"] == pytest.approx(
        hand_landed_capex_lkr
    )
    assert fold_meta["total_charging_cost_lkr"] == pytest.approx(
        sum(hand_charging_series), rel=1e-12
    )
    assert fold_meta["total_warranty_draws_lkr"] == pytest.approx(40_000_000.0)
    assert fold_meta["double_counting_excluded"] == [
        "bess_revenue_lkr",
        "bess_augmentation_capex_lkr",
    ]
    assert fold_meta["hold_union"] == list(HOLD_UNION)
    assert fold_meta["bankable"] is False


def test_closed_form_positive_tax_shield_and_depreciation_oracle() -> None:
    """Independent closed-form ``tax_rate=0.30`` oracle verifying exact ``(1 - t)`` tax shield."""
    tax_rate = 0.30

    # Part A: Pure OPEX tax shield (depreciation_method="none")
    cfg_base = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=False, tax_rate=tax_rate, depreciation_method="none"
    )
    cfg_fold = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True, tax_rate=tax_rate, depreciation_method="none"
    )
    res_base = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_base, return_full_result=True),
    )
    res_fold = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_fold, return_full_result=True),
    )

    soh_series = _hand_soh_series()
    hand_warranty_by_year = {1: 0.0, 2: 15_000_000.0, 3: 0.0, 4: 25_000_000.0, 5: 0.0}
    for idx, (r_base, r_fold) in enumerate(
        zip(res_base["annual_rows"], res_fold["annual_rows"], strict=True)
    ):
        assert r_base["taxable_income_lkr"] > 0.0
        assert r_fold["taxable_income_lkr"] > 0.0
        hand_charging_lkr = (40.0 * 300.0 * soh_series[idx] / 0.80) * 1000.0 * 12.0
        hand_warranty_lkr = hand_warranty_by_year[idx + 1]
        gross_cost_delta_lkr = hand_charging_lkr + hand_warranty_lkr

        # Tax decreases by tax_rate * gross_cost_delta_lkr, so after-tax CFADS moves by -(1 - tax_rate) * cost.
        assert (r_fold["tax_lkr"] - r_base["tax_lkr"]) == pytest.approx(
            -tax_rate * gross_cost_delta_lkr, rel=1e-12
        )
        assert (r_fold["cfads_final_lkr"] - r_base["cfads_final_lkr"]) == pytest.approx(
            -(1.0 - tax_rate) * gross_cost_delta_lkr, rel=1e-12
        )

    # Part B: Combined OPEX tax shield + straight-line depreciation shield on folded landed CAPEX
    cfg_dep_base = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=False,
        tax_rate=tax_rate,
        depreciation_method="straight_line",
        depreciation_years=5,
    )
    cfg_dep_fold = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        tax_rate=tax_rate,
        depreciation_method="straight_line",
        depreciation_years=5,
    )
    rows_dep_base = build_annual_rows(cfg_dep_base)
    rows_dep_fold = build_annual_rows(cfg_dep_fold)
    hand_annual_bess_dep_lkr = (4_920_000.0 * 300.0) / 5.0
    hand_dep_tax_shield_lkr = tax_rate * hand_annual_bess_dep_lkr

    for idx, (r_base, r_fold) in enumerate(
        zip(rows_dep_base, rows_dep_fold, strict=True)
    ):
        assert r_fold["taxable_income_lkr"] > 0.0
        assert (
            r_fold["total_depreciation_lkr"] - r_base["total_depreciation_lkr"]
        ) == pytest.approx(hand_annual_bess_dep_lkr, rel=1e-12)
        hand_charging_lkr = (40.0 * 300.0 * soh_series[idx] / 0.80) * 1000.0 * 12.0
        hand_warranty_lkr = hand_warranty_by_year[idx + 1]
        expected_after_tax_delta = (
            -(1.0 - tax_rate) * (hand_charging_lkr + hand_warranty_lkr)
            + hand_dep_tax_shield_lkr
        )
        assert (r_fold["cfads_final_lkr"] - r_base["cfads_final_lkr"]) == pytest.approx(
            expected_after_tax_delta, rel=1e-12
        )


# ─────────────────────────────────────────────────────────────────────────────
# 3. Monotonic driver responsiveness & sub-flag / horizon isolation
# ─────────────────────────────────────────────────────────────────────────────


def test_doubling_charging_tariff_strictly_decreases_npv_irr_debt_and_dscr() -> None:
    """Responsiveness guard: doubling charging tariff strictly reduces NPV, IRR, max_debt, and DSCR."""
    # 1) DSCR-constrained debt sizing (dual_dscr binds -> max_debt_usd drops strictly)
    cfg_low = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        tariff_lkr_per_kwh=6.0,
        charging_tariff_lkr_per_kwh=10.0,
        debt_sizing="dual_dscr",
        debt_ratio=0.85,
    )
    cfg_high = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        tariff_lkr_per_kwh=6.0,
        charging_tariff_lkr_per_kwh=20.0,
        debt_sizing="dual_dscr",
        debt_ratio=0.85,
    )
    kpis_low = cast(Dict[str, float], evaluate_with_overrides(raw_config=cfg_low))
    kpis_high = cast(Dict[str, float], evaluate_with_overrides(raw_config=cfg_high))

    assert kpis_high["project_npv"] < kpis_low["project_npv"]
    assert kpis_high["project_irr"] < kpis_low["project_irr"]
    assert kpis_high["max_debt_usd"] < kpis_low["max_debt_usd"]

    # 2) Fixed low gearing (gearing cap binds -> same debt, min_dscr drops strictly)
    cfg_fixed_low = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        charging_tariff_lkr_per_kwh=10.0,
        debt_sizing="dscr",
        debt_ratio=0.20,
    )
    cfg_fixed_high = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        charging_tariff_lkr_per_kwh=20.0,
        debt_sizing="dscr",
        debt_ratio=0.20,
    )
    kpis_fixed_low = cast(
        Dict[str, float], evaluate_with_overrides(raw_config=cfg_fixed_low)
    )
    kpis_fixed_high = cast(
        Dict[str, float], evaluate_with_overrides(raw_config=cfg_fixed_high)
    )
    assert math.isclose(
        kpis_fixed_low["max_debt_usd"], kpis_fixed_high["max_debt_usd"], rel_tol=1e-12
    )
    assert kpis_fixed_high["min_dscr"] < kpis_fixed_low["min_dscr"]


def test_sub_flags_and_contract_horizon_cutoff_behave_independently() -> None:
    """Sub-flags isolate CAPEX, charging, and warranty folds; post-contract years carry 0 fold."""
    # Disable landed CAPEX fold while keeping charging & warranty active
    cfg_no_capex_fold = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        include_landed_capex=False,
        include_charging_cost=True,
        include_warranty_draws=False,
        project_life_years=6,
        contract_years=4,
    )
    assert has_folded_bess_capex(cfg_no_capex_fold) is False
    assert bess_folded_landed_capex_usd(cfg_no_capex_fold) == 0.0
    assert _extract_capex_usd(copy.deepcopy(cfg_no_capex_fold)) == pytest.approx(
        25_000_000.0
    )

    res = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_no_capex_fold, return_full_result=True),
    )
    assert res["bess_spv_cfads_fold"]["incremental_landed_capex_usd"] == 0.0
    assert res["bess_spv_cfads_fold"]["total_warranty_draws_lkr"] == 0.0
    # Years 1..4 carry charging cost; years 5..6 (past contract_years=4) carry 0.0
    for idx, row in enumerate(res["annual_rows"]):
        assert row["bess_warranty_draw_lkr"] == 0.0
        if idx < 4:
            assert row["bess_charging_cost_lkr"] > 0.0
        else:
            assert row["bess_charging_cost_lkr"] == 0.0

    # Also verify a BESS technology omitting per-tech capex_usd passes BESS-3 when landed CAPEX is folded
    cfg_tech_capex_via_fold = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    del cfg_tech_capex_via_fold["generation"]["technologies"]["bess_1"]["capex_usd"]
    res_via_fold = cast(
        Dict[str, Any],
        evaluate_with_overrides(
            raw_config=cfg_tech_capex_via_fold, return_full_result=True
        ),
    )
    assert res_via_fold["status"] == "success"


# ─────────────────────────────────────────────────────────────────────────────
# 4. Three-statement accounting tie-out, monthly/sub-annual, & CAPEX MC parity
# ─────────────────────────────────────────────────────────────────────────────


def test_three_statement_monthly_subannual_and_capex_mc_tie_out_when_folded() -> None:
    """Three-statement BS/CF/waterfall, monthly cascade, subannual rows, and MC tie out cleanly."""
    cfg_folded = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True,
        tax_rate=0.30,
        depreciation_method="straight_line",
        depreciation_years=5,
    )
    res_folded = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_folded, return_full_result=True),
    )

    ts = build_three_statement_from_run(res_folded, cfg_folded)
    assert ts is not None
    assert ts.tie_outs is not None
    assert ts.tie_outs.all_pass is True
    assert ts.tie_outs.balance_sheet_balances is True
    assert ts.tie_outs.cashflow_reconciles is True
    assert ts.tie_outs.retained_earnings_rolls is True
    assert ts.tie_outs.debt_retires_to_residual is True
    assert ts.tie_outs.waterfall_reconciles is True
    verify_three_statement_waterfall_tieout(ts, res_folded["equity_distribution"])

    # Paid-in equity on Balance Sheet matches equity waterfall's initial equity investment
    eq_inv = float(
        res_folded["equity_distribution"]["equity_summary"]["equity_investment_usd"]
    )
    assert ts.balance_sheet[0].paid_in_equity == pytest.approx(eq_inv, abs=1e-6)

    # Monthly cascade and sub-annual allocation reconcile to folded annual rows
    cfg_monthly = copy.deepcopy(cfg_folded)
    cfg_monthly["cashflow"] = {"monthly": {"cod_month": 7}}
    cascade = build_monthly_cascade(cfg_monthly)
    assert len(cascade.rows) == 5 * 12
    year2_months = [m for m in cascade.rows if int(m["year"]) == 2]
    assert math.fsum(
        m["bess_warranty_draw_lkr"] for m in year2_months
    ) == pytest.approx(15_000_000.0, rel=1e-12)

    sub_rows = build_subannual_rows(
        build_annual_rows(copy.deepcopy(cfg_folded)),
        PeriodGrid(resolution="quarterly", periods_per_year=4),
    )
    assert len(sub_rows) == 5 * 4

    # CAPEX Monte Carlo perturbs plant base without double-adding folded landed BESS CAPEX
    mc_res = run_capex_mc(cfg_folded, n_samples=5, sigma_pct=5.0, seed=42)
    assert mc_res.base_capex_usd == pytest.approx(29_920_000.0)
    # At ~9.25% class-3 sigma around 25M + 4.92M folded BESS, p50 CAPEX sits near ~29.92M (never ~34.84M!)
    assert 27_000_000.0 < mc_res.capex_usd["p50"] < 33_000_000.0


# ─────────────────────────────────────────────────────────────────────────────
# 5. Fail-closed & hostile-input guards
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad_bool",
    ["true", "false", 1, 0, 1.0, None, np.bool_(True)],
)
def test_non_bool_fold_toggle_and_subflags_fail_closed(bad_bool: Any) -> None:
    """Strict ``type(val) is bool`` rejects strings, ints, floats, None, and ``np.bool_``."""
    cfg = _analytical_hybrid_bess_config(fold_into_spv_cfads=bad_bool)
    with pytest.raises(ConfigValidationError, match="fold_into_spv_cfads"):
        validate_config_for_v14(cfg, "inline", ["cashflow", "debt"])
    with pytest.raises(ValueError, match="fold_into_spv_cfads"):
        bess_spv_cfads_fold_requested(cfg)

    for sub_key in (
        "include_landed_capex_in_spv_capex",
        "include_charging_cost_in_spv_opex",
        "include_warranty_draws_in_spv_opex",
    ):
        cfg_sub = _analytical_hybrid_bess_config(fold_into_spv_cfads=False)
        cfg_sub["bess_economics"][sub_key] = bad_bool
        with pytest.raises(ConfigValidationError, match=sub_key):
            validate_config_for_v14(cfg_sub, "inline", ["cashflow", "debt"])
        with pytest.raises(ValueError, match=sub_key):
            resolve_bess_spv_cfads_fold_spec(cfg_sub)


@pytest.mark.parametrize("enabled_state", [False, Ellipsis])
def test_fold_true_requires_enabled_true(enabled_state: Any) -> None:
    """``fold_into_spv_cfads: true`` fails closed when ``bess_economics.enabled`` is false/absent."""
    cfg = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    if enabled_state is Ellipsis:
        del cfg["bess_economics"]["enabled"]
    else:
        cfg["bess_economics"]["enabled"] = enabled_state

    with pytest.raises(ConfigValidationError, match="fold_into_spv_cfads"):
        validate_config_for_v14(cfg, "inline", ["cashflow", "debt"])
    with pytest.raises(ValueError, match="requires bess_economics.enabled: true"):
        resolve_bess_spv_cfads_fold_spec(cfg)


def test_hostile_economics_inputs_and_missing_bess_fail_closed() -> None:
    """Reject negative charging tariff, missing equipment_usd, missing BESS, and bad warranty year."""
    # 1) Negative charging tariff
    cfg_neg_tariff = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True, charging_tariff_lkr_per_kwh=-5.0
    )
    with pytest.raises(ConfigValidationError, match="tariff_lkr_per_kwh"):
        validate_config_for_v14(cfg_neg_tariff, "inline", ["cashflow", "debt"])
    with pytest.raises(ValueError, match="tariff_lkr_per_kwh"):
        build_annual_rows(cfg_neg_tariff)

    # 2) Missing required capex.equipment_usd
    cfg_no_equip = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    del cfg_no_equip["bess_economics"]["capex"]["equipment_usd"]
    with pytest.raises(ConfigValidationError, match="equipment_usd"):
        validate_config_for_v14(cfg_no_equip, "inline", ["cashflow", "debt"])
    with pytest.raises(ValueError, match="equipment_usd"):
        _extract_capex_usd(cfg_no_equip)

    # 3) No capacity-charge BESS in generation.technologies
    cfg_no_bess = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    del cfg_no_bess["generation"]["technologies"]["bess_1"]
    with pytest.raises(ConfigValidationError, match="capacity_charge"):
        validate_config_for_v14(cfg_no_bess, "inline", ["cashflow", "debt"])
    with pytest.raises(ValueError, match="capacity_charge"):
        resolve_bess_spv_cfads_fold_spec(cfg_no_bess)

    # 4) Multiple capacity-charge batteries rejected
    cfg_two_bess = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    cfg_two_bess["generation"]["technologies"]["bess_2"] = copy.deepcopy(
        cfg_two_bess["generation"]["technologies"]["bess_1"]
    )
    with pytest.raises(ValueError, match="2 capacity-charge batteries"):
        resolve_bess_spv_cfads_fold_spec(cfg_two_bess)

    # 5) Warranty draw scheduled beyond active battery horizon rejected
    cfg_late_warranty = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True, project_life_years=5, contract_years=5
    )
    cfg_late_warranty["bess_economics"]["warranty_schedule"] = [
        {"year": 7, "lkr": 10_000_000.0}
    ]
    with pytest.raises(ValueError, match="beyond active battery horizon"):
        resolve_bess_spv_cfads_fold_series(cfg_late_warranty, project_years=5)

    # 6) Non-mapping bess_economics or invalid project_years rejected cleanly
    with pytest.raises(ValueError, match="must be a mapping"):
        resolve_bess_spv_cfads_fold_spec({"bess_economics": "invalid"})
    with pytest.raises(ValueError, match="must be a mapping"):
        resolve_bess_spv_cfads_fold_spec({"bess_economics": None})
    cfg_valid = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    with pytest.raises(ValueError, match="project_years"):
        resolve_bess_spv_cfads_fold_series(cfg_valid, project_years=0)

    # 7) Zero energy / duration rejected cleanly, and power_mw * duration_h + explicit fx.curve work
    cfg_zero_energy = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    del cfg_zero_energy["generation"]["technologies"]["bess_1"]["energy_mwh"]
    s_from_duration = resolve_bess_spv_cfads_fold_series(
        cfg_zero_energy, project_years=5
    )
    assert s_from_duration is not None
    assert s_from_duration.discharge_mwh[0] == pytest.approx(40.0 * 300.0)

    del cfg_zero_energy["generation"]["technologies"]["bess_1"]["duration_h"]
    with pytest.raises(ConfigValidationError, match="duration_h|energy_mwh"):
        validate_config_for_v14(cfg_zero_energy, "inline", ["cashflow", "debt"])
    with pytest.raises(ValueError, match="duration_h|energy_mwh"):
        resolve_bess_spv_cfads_fold_series(cfg_zero_energy, project_years=5)

    cfg_curve_fx = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    cfg_curve_fx["fx"] = {"curve": [300.0, 310.0, 320.0, 330.0, 340.0, 350.0]}
    s_curve = resolve_bess_spv_cfads_fold_series(cfg_curve_fx, project_years=5)
    assert s_curve is not None
    assert s_curve.incremental_landed_capex_usd == pytest.approx(4_920_000.0)


def test_cost_storage_section_base_point_reproduces_committed_kpis_when_folded() -> (
    None
):
    """``cost_storage_section._capex_mc`` / ``_base_point`` must not double-count folded BESS CAPEX."""
    from types import SimpleNamespace

    from app.reports.cost_storage_section import (
        LENDER_GRADE_MIN_TRIALS,
        CapexMcBlock,
        CostStorageSettings,
        EstimateClassBand,
        _capex_mc,
    )

    cfg_folded = _analytical_hybrid_bess_config(fold_into_spv_cfads=True)
    cfg_folded["capex"]["uncertainty_pct"] = 10.0
    committed_run = cast(
        Dict[str, Any],
        evaluate_with_overrides(raw_config=cfg_folded, return_full_result=True),
    )
    committed_kpis = committed_run["kpis"]
    assert isinstance(committed_kpis, Mapping)

    def _stub_capex_mc(
        mc_cfg: Mapping[str, Any],
        *,
        n_samples: int,
        sigma_pct: float | None,
        seed: int,
    ) -> Any:
        pct = {"p10": 1.0, "p50": 1.0, "p90": 1.0}
        return SimpleNamespace(
            n_samples=n_samples,
            seed=seed,
            sigma_pct=float(sigma_pct if sigma_pct is not None else 10.0),
            base_capex_usd=29_920_000.0,
            capex_usd=pct,
            project_irr=pct,
            equity_irr=pct,
            project_npv_usd=pct,
            min_dscr=pct,
        )

    def _live_pipeline(*, config: Mapping[str, Any]) -> Mapping[str, Any]:
        return cast(
            Dict[str, Any],
            evaluate_with_overrides(
                raw_config=copy.deepcopy(dict(config)), return_full_result=True
            ),
        )

    band = EstimateClassBand(
        declared=False,
        estimate_class=3,
        low_pct=-15.0,
        high_pct=20.0,
        implied_sigma_pct=9.25,
    )
    settings = CostStorageSettings(
        enabled=True,
        capex_mc_trials=LENDER_GRADE_MIN_TRIALS,
        capex_mc_seed=42,
    )
    block = _capex_mc(
        cfg_folded,
        committed_kpis,
        band,
        settings,
        _stub_capex_mc,
        _live_pipeline,
    )
    assert isinstance(block, CapexMcBlock)
    assert block.base_point == (
        "A factor-1.0 trial reproduces the committed project IRR, project NPV and minimum "
        "DSCR, so the percentiles are a spread around the committed case."
    )


def test_schema_guard_preflight_rejects_out_of_horizon_warranty_schedule_when_folded() -> (
    None
):
    """``validate_config_for_v14`` rejects ``warranty_schedule`` years beyond active battery horizon."""
    # 1) Exceeds project_life_years (year 7 > 5-year project)
    cfg_late_w = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True, project_life_years=5, contract_years=5
    )
    cfg_late_w["bess_economics"]["warranty_schedule"] = [
        {"year": 7, "lkr": 10_000_000.0}
    ]
    with pytest.raises(
        ConfigValidationError,
        match=r"warranty_schedule\[0\]\.year: operating year 7 exceeds active battery horizon \(5 years\)",
    ):
        validate_config_for_v14(cfg_late_w, "inline", ["cashflow", "debt"])

    # 2) Exceeds min(contract_years, project_life_years) (year 7 > 6-year contract on 10-year project)
    cfg_contract_cap = _analytical_hybrid_bess_config(
        fold_into_spv_cfads=True, project_life_years=10, contract_years=6
    )
    cfg_contract_cap["bess_economics"]["warranty_schedule"] = [
        {"year": 7, "lkr": 10_000_000.0}
    ]
    with pytest.raises(
        ConfigValidationError,
        match=r"warranty_schedule\[0\]\.year: operating year 7 exceeds active battery horizon \(6 years\)",
    ):
        validate_config_for_v14(cfg_contract_cap, "inline", ["cashflow", "debt"])

    # 3) Passes cleanly when warranty folding is disabled or fold_into_spv_cfads is False
    cfg_warranty_off = copy.deepcopy(cfg_late_w)
    cfg_warranty_off["bess_economics"]["include_warranty_draws_in_spv_opex"] = False
    validate_config_for_v14(cfg_warranty_off, "inline", ["cashflow", "debt"])

    cfg_fold_off = copy.deepcopy(cfg_late_w)
    cfg_fold_off["bess_economics"]["fold_into_spv_cfads"] = False
    validate_config_for_v14(cfg_fold_off, "inline", ["cashflow", "debt"])

    # 4) Passes cleanly when warranty year is on the boundary (year == horizon == 5)
    cfg_boundary = copy.deepcopy(cfg_late_w)
    cfg_boundary["bess_economics"]["warranty_schedule"] = [
        {"year": 5, "lkr": 10_000_000.0}
    ]
    validate_config_for_v14(cfg_boundary, "inline", ["cashflow", "debt"])

    # 5) Direct validate_bess_economics_block falls back to contract_years when project life is absent
    from finance.bess_project_economics import validate_bess_economics_block

    cfg_no_life = copy.deepcopy(cfg_late_w)
    cfg_no_life["project"].pop("life_years", None)
    cfg_no_life["returns"].pop("project_life_years", None)
    cfg_no_life["timeline"].pop("ops_years", None)
    errs: List[str] = []
    validate_bess_economics_block(cfg_no_life, errs)
    assert any(
        "warranty_schedule[0].year: operating year 7 exceeds active battery horizon (5 years)"
        in e
        for e in errs
    )
