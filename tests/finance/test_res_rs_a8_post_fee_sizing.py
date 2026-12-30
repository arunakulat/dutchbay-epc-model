"""Independent TEST-01 oracles for default-off converged post-fee CFADS debt sizing (RES-RS-A8)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    _size_debt_on_post_fee_levered_cfads,
    run_v14_pipeline,
)
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.debt.terms import (
    PostFeeSizingDefaults,
    load_post_fee_sizing_defaults,
    resolve_size_on_post_fee_cfads,
    rows_carry_post_fee_cfads,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDERCASE_PATH = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")
EVIDENCE_1893_JSON_PATH = REPO_ROOT / "docs" / "finance" / "f5_exit_evidence_1893.json"


def _annuity_factor(rate: float, tenor_years: int) -> float:
    """Exact closed-form level-payment annuity constant A(r, N) = r / (1 - (1 + r)^(-N))."""
    return rate / (1.0 - (1.0 + rate) ** (-tenor_years))


def _analytical_level_cfads_config(
    *,
    fee_rate: float,
    tax_rate: float = 0.0,
    interest_deductible: bool = False,
    size_on_post_fee_cfads: bool = True,
    target_dscr: float = 1.30,
    debt_ratio_cap: float = 0.95,
    amortization_style: str = "annuity",
    tenor_years: int = 6,
    interest_only_years: int = 1,
    project_life_years: int = 5,
    interest_rate: float = 0.05,
    balloon_treatment: str = "bullet",
) -> dict[str, Any]:
    """Minimal self-contained single-tranche level-CFADS configuration with exact closed form.

    Uses zero construction periods, 1 interest-only bridge period followed by
    ``tenor_years - interest_only_years`` operating amortisation years, flat FX = 100.0,
    flat generation and tariff (USD 20,000,000/yr revenue, USD 5,000,000/yr opex ->
    USD 15,000,000/yr pre-tax pre-fee EBITDA), straight-line depreciation over
    ``project_life_years``, and a 100% USD senior tranche at ``interest_rate``.
    """
    annual_kwh = 50.0 * 1000.0 * 8760.0 * 0.40
    return {
        "scenario_name": "analytical_post_fee_oracle",
        "project_life_years": project_life_years,
        "project": {
            "capacity_mw": 50.0,
            "capacity_factor": 0.40,
            "degradation_per_year": 0.0,
            "degradation_pct": 0.0,
            "life_years": project_life_years,
        },
        "tariff": {
            # 50 MW * 1000 kW/MW * 8760 h * 0.40 = 175,200,000 kWh/yr.
            # At FX = 100 LKR/USD -> USD 20,000,000/yr exact pre-fee revenue.
            "lkr_per_kwh": 20_000_000.0 * 100.0 / annual_kwh,
            "escalation_pct": 0.0,
        },
        "fx": {
            "start_lkr_per_usd": 100.0,
            "annual_depr": 0.0,
        },
        "capex": {
            "usd_total": 50_000_000.0,
            "price_basis_date": "2026-01-01",
        },
        "opex": {
            "usd_per_year": 5_000_000.0,
            "Indexed_pct": 0.0,
            "price_basis_date": "2026-01-01",
        },
        "statutory": {
            "success_fee_pct": 0.0,
            "env_surcharge_pct": 0.0,
            "social_services_levy_pct": 0.0,
        },
        "risk": {
            "haircut_pct": 0.0,
        },
        "tax": {
            "corporate_tax_rate": tax_rate,
            "depreciation_method": "straight_line",
            "depreciation_start_year": 1,
            "depreciation_years": project_life_years,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.0,
            "loss_carryforward_years": 6,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 0,
            "wht_on_interest_to_nonresidents": 0.0,
            "wht_on_interest_enabled": False,
            "wht_gross_up": False,
            "interest_deductibility": interest_deductible,
        },
        "returns": {
            "project_discount_rate": 0.10,
        },
        "equity": {
            "discount_rate": 0.12,
            "lockup_dscr_threshold": 1.20,
            "reserve_months": 0.0,
        },
        "constraints": {
            "min_dscr_covenant": 1.15,
            "max_balloon_pct": 1.0,
            "refinancing": {
                "refinance_tenor_years": 3,
                "refinance_rate_premium": 0.01,
            },
        },
        "debt": {
            "size_on_post_fee_cfads": size_on_post_fee_cfads,
            "dsra_months": 6.0,
        },
        "Financing_Terms": {
            "debt_ratio": debt_ratio_cap,
            "tenor_years": tenor_years,
            "interest_only_years": interest_only_years,
            "interest_rate_nominal": interest_rate,
            "dscr_p99_downside_factor": 0.90,
            "construction_periods": 0,
            "construction_schedule": [],
            "debt_drawdown_pct": [],
            "amortization_style": amortization_style,
            "debt_sizing": "auto_dscr",
            "target_dscr": target_dscr,
            "balloon_treatment": balloon_treatment,
            "dsra_months": 6.0,
            "mix": {"lkr_max": 0.0, "dfi_max": 0.0, "usd_commercial_min": 1.0},
            "rates": {
                "usd_nominal": interest_rate,
                "lkr_nominal": 0.12,
                "dfi_nominal": 0.06,
            },
            "fees": {
                "guarantee_fee_pct_per_year": fee_rate,
                "pri_premium_pct_per_year": 0.0,
            },
        },
    }


def test_oracle_1_default_off_exact_43_kpi_invariance() -> None:
    """Oracle 1: Default-off execution is byte-for-byte invariant across all 43 canonical KPIs."""
    res_default = run_v14_pipeline(config=LENDERCASE_PATH, validation_mode="strict")
    assert res_default["status"] == "success"
    assert "post_fee_cfads_sizing" not in res_default["debt_result"]

    cfg_explicit_false = copy.deepcopy(dict(load_scenario_config(LENDERCASE_PATH)))
    cfg_explicit_false["debt"] = {
        **dict(cfg_explicit_false.get("debt") or {}),
        "size_on_post_fee_cfads": False,
    }
    res_false = run_v14_pipeline(config=cfg_explicit_false, validation_mode="strict")
    assert res_false["status"] == "success"
    assert "post_fee_cfads_sizing" not in res_false["debt_result"]

    kpis_default = res_default["kpis"]
    kpis_false = res_false["kpis"]
    assert len(kpis_default) == 43
    assert set(kpis_default.keys()) == set(kpis_false.keys())

    for key, val_def in kpis_default.items():
        val_false = kpis_false[key]
        if isinstance(val_def, float):
            assert (
                val_false - val_def == 0.0
            ), f"KPI {key} drifted: {val_false} vs {val_def}"
        else:
            assert (
                val_false == val_def
            ), f"KPI {key} drifted: {val_false!r} vs {val_def!r}"

    evidence_pack = json.loads(EVIDENCE_1893_JSON_PATH.read_text(encoding="utf-8"))
    primary_canon = evidence_pack["gate_1_baseline_canon_invariance"]["references"][
        "primary"
    ]
    for key in (
        "avg_dscr",
        "equity_irr",
        "llcr",
        "max_debt_usd",
        "min_dscr",
        "plcr",
        "project_irr",
        "project_npv",
    ):
        assert kpis_default[key] - float(primary_canon[key]) == 0.0, (
            f"Canonical KPI {key} drifted from committed #1893 baseline: "
            f"{kpis_default[key]} vs {primary_canon[key]}"
        )


def test_oracle_2_rs_a8_repro_case_converges_without_2_cycle_oscillation() -> None:
    """Oracle 2: Exact RS-A8 repro case converges cleanly with zero oscillation and exact tie-out."""
    base_cfg = copy.deepcopy(dict(load_scenario_config(LENDERCASE_PATH)))

    # Pre-fee zero-fee baseline (true fee-free debt capacity before senior credit-support fee).
    cfg_zero_fee = copy.deepcopy(base_cfg)
    cfg_zero_fee["tax"] = {
        **dict(cfg_zero_fee.get("tax") or {}),
        "interest_deductibility": False,
    }
    cfg_zero_fee["Financing_Terms"] = {
        **dict(cfg_zero_fee["Financing_Terms"]),
        "fees": {
            **dict(cfg_zero_fee["Financing_Terms"].get("fees") or {}),
            "guarantee_fee_pct_per_year": 0.0,
            "pri_premium_pct_per_year": 0.0,
        },
    }
    res_zero_fee = run_v14_pipeline(config=cfg_zero_fee, validation_mode="strict")
    assert res_zero_fee["status"] == "success"

    # Exact RS-A8 repro case: tax.interest_deductibility=False + debt.size_on_post_fee_cfads=True.
    cfg_repro = copy.deepcopy(base_cfg)
    cfg_repro["tax"] = {
        **dict(cfg_repro.get("tax") or {}),
        "interest_deductibility": False,
    }
    cfg_repro["debt"] = {
        **dict(cfg_repro.get("debt") or {}),
        "size_on_post_fee_cfads": True,
    }
    res_repro = run_v14_pipeline(config=cfg_repro, validation_mode="strict")
    assert res_repro["status"] == "success"

    pf_meta = res_repro["debt_result"]["post_fee_cfads_sizing"]
    assert pf_meta["schema"] == "dutchbay.post_fee_cfads_sizing.v1"
    assert pf_meta["size_on_post_fee_cfads"] is True
    assert pf_meta["fixed_point_iterations"] == 2

    target_dscr = float(cfg_repro["Financing_Terms"]["target_dscr"])
    assert res_repro["kpis"]["max_debt_usd"] < res_zero_fee["kpis"]["max_debt_usd"]
    assert res_repro["kpis"]["min_dscr"] >= target_dscr - 1e-7

    # Exact RS-A8 reconciliation: sizing basis and reported project basis coincide when
    # interest_deductibility is false, and every row's coverage CFADS / service == dscr_by_year.
    dscr_by_year = res_repro["debt_result"]["dscr_by_year"]
    for row in res_repro["annual_rows"]:
        assert row["cfads_coverage_usd"] == pytest.approx(row["cfads_usd"], abs=1e-12)
        yr = int(row["year"])
        svc = float(row["debt_service_total"])
        if yr in dscr_by_year and dscr_by_year[yr] is not None and svc > 0.0:
            assert (row["cfads_coverage_usd"] / svc) == pytest.approx(
                float(dscr_by_year[yr]), abs=1e-12
            )

    # Also verify convergence with tax.interest_deductibility=True (both canonical holiday
    # and active Year-1 corporate tax without holiday so levered interest iterates).
    cfg_ded = copy.deepcopy(base_cfg)
    cfg_ded["tax"] = {
        **dict(cfg_ded.get("tax") or {}),
        "interest_deductibility": True,
        "tax_holiday_years": 0,
    }
    cfg_ded["debt"] = {
        **dict(cfg_ded.get("debt") or {}),
        "size_on_post_fee_cfads": True,
    }
    res_ded = run_v14_pipeline(config=cfg_ded, validation_mode="strict")
    assert res_ded["status"] == "success"
    assert (
        res_ded["debt_result"]["post_fee_cfads_sizing"]["fixed_point_iterations"] >= 3
    )
    assert res_ded["kpis"]["min_dscr"] >= target_dscr - 1e-7
    for row in res_ded["annual_rows"]:
        yr = int(row["year"])
        svc = float(row["debt_service_total"])
        if (
            yr in res_ded["debt_result"]["dscr_by_year"]
            and res_ded["debt_result"]["dscr_by_year"][yr] is not None
            and svc > 0.0
        ):
            assert (row["cfads_coverage_usd"] / svc) == pytest.approx(
                float(res_ded["debt_result"]["dscr_by_year"][yr]), abs=1e-12
            )


def test_oracle_3_closed_form_mathematical_oracle_and_driver_responsiveness() -> None:
    """Oracle 3: Analytical single-tranche level-CFADS closed form + fee responsiveness guard."""
    rate = 0.05
    amort_years = 5
    tenor_years = 6  # 1 IO bridge period + 5 operating amortisation periods
    target_dscr = 1.30
    cfads_pre_usd = 15_000_000.0  # 20M revenue - 5M opex, zero tax, zero haircut
    capex_usd = 100_000_000.0
    annuity_const = _annuity_factor(rate, amort_years)

    # 3A: Exact closed form at tax_rate = 0.0 (annuity):
    # (CFADS_pre - f * D) / (A(r, N) * D) = target_dscr  =>  D* = CFADS_pre / (f + target_dscr * A)
    fee_rate = 0.015
    d_expected_zero_tax = cfads_pre_usd / (fee_rate + target_dscr * annuity_const)

    cfg_zero_tax = _analytical_level_cfads_config(
        fee_rate=fee_rate,
        tax_rate=0.0,
        interest_deductible=False,
        size_on_post_fee_cfads=True,
        target_dscr=target_dscr,
        tenor_years=tenor_years,
        interest_only_years=1,
        project_life_years=amort_years,
        interest_rate=rate,
    )
    cfg_zero_tax["capex"]["usd_total"] = capex_usd
    res_zero_tax = run_v14_pipeline(config=cfg_zero_tax, validation_mode="strict")
    assert res_zero_tax["status"] == "success"
    assert res_zero_tax["kpis"]["max_debt_usd"] == pytest.approx(
        d_expected_zero_tax, rel=1e-7
    )

    # 3A-bis: Exact closed form for sculpted schedule at tax_rate = 0.0:
    # Closing balance recursion B_{t+1} = (1 + r + f/delta) B_t - CFADS_pre/delta = 0 at t = N+1
    # => D*_sculpt = CFADS_pre / (delta * A(r + f / delta, N)).
    d_expected_sculpted = cfads_pre_usd / (
        target_dscr * _annuity_factor(rate + fee_rate / target_dscr, amort_years)
    )
    cfg_sculpt_zero_tax = _analytical_level_cfads_config(
        fee_rate=fee_rate,
        tax_rate=0.0,
        interest_deductible=False,
        size_on_post_fee_cfads=True,
        target_dscr=target_dscr,
        amortization_style="sculpted",
        balloon_treatment="amortize",
        tenor_years=tenor_years,
        interest_only_years=1,
        project_life_years=amort_years,
        interest_rate=rate,
    )
    cfg_sculpt_zero_tax["capex"]["usd_total"] = capex_usd
    res_sculpt_zero_tax = run_v14_pipeline(
        config=cfg_sculpt_zero_tax, validation_mode="strict"
    )
    assert res_sculpt_zero_tax["status"] == "success"
    assert res_sculpt_zero_tax["kpis"]["max_debt_usd"] == pytest.approx(
        d_expected_sculpted, rel=1e-7
    )

    # 3B: Exact after-tax closed form at tax_rate = 0.25 (non-deductible interest):
    # Annual depreciation = 100M / 5? Set capex = 50M so depreciation = 50M / 5 = 10M/yr ->
    # pre-fee taxable income = 15M - 10M = 5M/yr (> f*D < 1M so taxable income stays strictly positive).
    # Pre-fee post-tax CFADS = 15M - 0.25 * 5M = 13.75M USD.
    # Deductible senior fee f*D reduces EBITDA by f*D and tax by 0.25*f*D, so post-fee CFADS(D) =
    # 13.75M - (1 - 0.25) * f * D => D*_tax = 13.75M / ((1 - 0.25) * f + target_dscr * A(r, N)).
    tau = 0.25
    capex_tax_case = 60_000_000.0  # 60M / 5 = 12M/yr depreciation -> 3M taxable income (> f*D ~ 0.65M)
    cfads_posttax_pre_fee = 15_000_000.0 - tau * (
        15_000_000.0 - capex_tax_case / amort_years
    )
    d_expected_tax_shield = cfads_posttax_pre_fee / (
        (1.0 - tau) * fee_rate + target_dscr * annuity_const
    )
    cfg_tax_pf = _analytical_level_cfads_config(
        fee_rate=fee_rate,
        tax_rate=tau,
        interest_deductible=False,
        size_on_post_fee_cfads=True,
        target_dscr=target_dscr,
        tenor_years=tenor_years,
        interest_only_years=1,
        project_life_years=amort_years,
        interest_rate=rate,
    )
    cfg_tax_pf["capex"]["usd_total"] = capex_tax_case
    res_tax_pf = run_v14_pipeline(config=cfg_tax_pf, validation_mode="strict")
    assert res_tax_pf["status"] == "success"
    assert res_tax_pf["kpis"]["max_debt_usd"] == pytest.approx(
        d_expected_tax_shield, rel=1e-7
    )

    cfg_tax_pre = copy.deepcopy(cfg_tax_pf)
    cfg_tax_pre["debt"]["size_on_post_fee_cfads"] = False
    res_tax_pre = run_v14_pipeline(config=cfg_tax_pre, validation_mode="strict")
    assert res_tax_pf["kpis"]["max_debt_usd"] > res_tax_pre["kpis"]["max_debt_usd"]

    # 3C: Driver responsiveness guard:
    # - At f = 0.0, post-fee closed form equals CFADS_pre / (target_dscr * A), matching f=0 pre-fee.
    # - Doubling f strictly decreases sized debt monotonically.
    def _cfg_for_fee(f_val: float, *, post_fee: bool = True) -> dict[str, Any]:
        c = _analytical_level_cfads_config(
            fee_rate=f_val,
            size_on_post_fee_cfads=post_fee,
            target_dscr=target_dscr,
            tenor_years=tenor_years,
            interest_only_years=1,
            project_life_years=amort_years,
            interest_rate=rate,
        )
        c["capex"]["usd_total"] = capex_usd
        return c

    d_f0_pf = run_v14_pipeline(
        config=_cfg_for_fee(0.0, post_fee=True), validation_mode="strict"
    )["kpis"]["max_debt_usd"]
    d_f0_pre = run_v14_pipeline(
        config=_cfg_for_fee(0.0, post_fee=False), validation_mode="strict"
    )["kpis"]["max_debt_usd"]
    d_f1 = run_v14_pipeline(config=_cfg_for_fee(0.0075), validation_mode="strict")[
        "kpis"
    ]["max_debt_usd"]
    d_f2 = run_v14_pipeline(config=_cfg_for_fee(0.0150), validation_mode="strict")[
        "kpis"
    ]["max_debt_usd"]
    d_f4 = run_v14_pipeline(config=_cfg_for_fee(0.0300), validation_mode="strict")[
        "kpis"
    ]["max_debt_usd"]

    assert d_f0_pf == pytest.approx(
        cfads_pre_usd / (target_dscr * annuity_const), rel=1e-7
    )
    assert abs(d_f0_pf - d_f0_pre) <= 0.0025 * capex_usd
    assert d_f0_pf > d_f1 > d_f2 > d_f4


def test_post_fee_quarterly_sculpting_and_balloon_modes_converge_cleanly() -> None:
    """Quarterly sculpting, amortize resize, refinance, and cash_sweep work under post-fee sizing."""
    # 1. Quarterly sculpting + post-fee sizing (no double-subtraction error in quarterly_sculpting_v14)
    q_cfg = copy.deepcopy(dict(load_scenario_config(LENDERCASE_PATH)))
    q_cfg["debt"] = {
        **dict(q_cfg.get("debt") or {}),
        "size_on_post_fee_cfads": True,
    }
    q_cfg["cashflow"] = {
        **dict(q_cfg.get("cashflow") or {}),
        "monthly": {
            "cod_month": 1,
            "energy_shape": [1.0 / 12.0] * 12,
            "risk_haircut_rule": "month_adverse",
            "quarterly_sculpting": {"enabled": True},
        },
    }
    res_q = run_v14_pipeline(config=q_cfg, validation_mode="strict")
    assert res_q["status"] == "success"
    assert res_q["debt_result"]["quarterly_sculpting"] is not None
    assert (
        res_q["kpis"]["min_dscr"]
        >= float(q_cfg["Financing_Terms"]["target_dscr"]) - 1e-6
    )

    # 2. balloon_treatment="amortize" when high gearing cap on short sculpted tenor leaves a balloon
    amort_cfg = _analytical_level_cfads_config(
        fee_rate=0.015,
        tax_rate=0.0,
        size_on_post_fee_cfads=True,
        target_dscr=1.30,
        debt_ratio_cap=0.95,
        amortization_style="sculpted",
        tenor_years=4,
        interest_only_years=1,
        project_life_years=8,
        balloon_treatment="amortize",
    )
    amort_cfg["capex"]["usd_total"] = 100_000_000.0
    res_amort = run_v14_pipeline(config=amort_cfg, validation_mode="strict")
    assert res_amort["status"] == "success"
    assert float(res_amort["debt_result"]["balloon_remaining"]) <= 1.0
    assert (
        res_amort["debt_result"]["dual_dscr"]["binding_constraint"]
        == "AMORTIZATION_HORIZON"
    )

    # 3. Post-maturity balloon carry under cash_sweep and refinance (fixed debt_ratio leaving balloon)
    for treatment in ("cash_sweep", "refinance"):
        b_cfg = _analytical_level_cfads_config(
            fee_rate=0.015,
            tax_rate=0.20,
            interest_deductible=True,
            size_on_post_fee_cfads=True,
            target_dscr=1.30,
            debt_ratio_cap=0.80,
            amortization_style="sculpted",
            tenor_years=4,
            interest_only_years=1,
            project_life_years=8,
            balloon_treatment=treatment,
        )
        b_cfg["capex"]["usd_total"] = 100_000_000.0
        b_cfg["Financing_Terms"]["debt_sizing"] = "manual"
        res_b = run_v14_pipeline(config=b_cfg, validation_mode="strict")
        assert res_b["status"] == "success"
        assert float(res_b["debt_result"]["balloon_remaining"]) > 0.0

    # 4. Gearing cap binding, zero gearing cap, and bind_downside=True
    cap_cfg = _analytical_level_cfads_config(
        fee_rate=0.01,
        debt_ratio_cap=0.20,
        size_on_post_fee_cfads=True,
    )
    res_cap = run_v14_pipeline(config=cap_cfg, validation_mode="strict")
    assert res_cap["status"] == "success"
    assert res_cap["kpis"]["max_debt_usd"] == pytest.approx(10_000_000.0, rel=1e-9)

    zero_cap_cfg = _analytical_level_cfads_config(
        fee_rate=0.01,
        debt_ratio_cap=0.0,
        size_on_post_fee_cfads=True,
    )
    res_zero_cap = run_v14_pipeline(config=zero_cap_cfg, validation_mode="strict")
    assert res_zero_cap["status"] == "success"
    assert res_zero_cap["kpis"]["max_debt_usd"] == 0.0

    downside_cfg = _analytical_level_cfads_config(
        fee_rate=0.01,
        debt_ratio_cap=0.95,
        size_on_post_fee_cfads=True,
    )
    downside_cfg["Financing_Terms"]["bind_downside"] = True
    downside_cfg["Financing_Terms"]["dscr_target_p99"] = 1.25
    res_downside = run_v14_pipeline(config=downside_cfg, validation_mode="strict")
    assert res_downside["status"] == "success"

    # 5. Sub-grid positive root (high target_dscr) + unattainable negative-CFADS conservative floor
    subgrid_cfg = _analytical_level_cfads_config(
        fee_rate=0.01,
        target_dscr=250.0,
        debt_ratio_cap=0.50,
        size_on_post_fee_cfads=True,
    )
    res_subgrid = run_v14_pipeline(config=subgrid_cfg, validation_mode="strict")
    assert res_subgrid["status"] == "success"
    assert res_subgrid["kpis"]["max_debt_usd"] == pytest.approx(
        15_000_000.0 / (0.01 + 250.0 * _annuity_factor(0.05, 5)), abs=1.0
    )

    floor_cfg = _analytical_level_cfads_config(
        fee_rate=0.01,
        target_dscr=1.30,
        debt_ratio_cap=0.50,
        size_on_post_fee_cfads=True,
    )
    floor_cfg["opex"]["usd_per_year"] = 25_000_000.0
    res_floor = run_v14_pipeline(config=floor_cfg, validation_mode="strict")
    assert res_floor["status"] == "success"
    assert res_floor["kpis"]["max_debt_usd"] == pytest.approx(0.0025 * 50_000_000.0)

    # 6. No-op amortize resize (low gearing cap has zero balloon) + default-off amortize resize
    noop_amort_cfg = _analytical_level_cfads_config(
        fee_rate=0.01,
        debt_ratio_cap=0.10,
        amortization_style="sculpted",
        balloon_treatment="amortize",
        size_on_post_fee_cfads=True,
    )
    assert (
        run_v14_pipeline(config=noop_amort_cfg, validation_mode="strict")["status"]
        == "success"
    )
    pre_amort_cfg = copy.deepcopy(amort_cfg)
    pre_amort_cfg["debt"]["size_on_post_fee_cfads"] = False
    assert (
        run_v14_pipeline(config=pre_amort_cfg, validation_mode="strict")["status"]
        == "success"
    )


@pytest.mark.parametrize(
    "bad_value",
    [1, 0, "true", "false", None, 1.0, [True], np.bool_(True)],
)
def test_oracle_4_hostile_non_bool_rejected_across_all_boundaries(
    bad_value: Any,
) -> None:
    """Oracle 4: Non-bool values for size_on_post_fee_cfads fail closed everywhere."""
    base_cfg = _analytical_level_cfads_config(fee_rate=0.01)

    for section_name in ("debt", "Financing_Terms"):
        cfg_bad = copy.deepcopy(base_cfg)
        if section_name == "Financing_Terms":
            cfg_bad["debt"].pop("size_on_post_fee_cfads", None)
        cfg_bad[section_name]["size_on_post_fee_cfads"] = bad_value

        with pytest.raises(
            ValueError, match="size_on_post_fee_cfads must be a strict boolean"
        ):
            resolve_size_on_post_fee_cfads(cfg_bad)

        with pytest.raises(
            ConfigValidationError,
            match="size_on_post_fee_cfads must be a strict boolean",
        ):
            validate_config_for_v14(cfg_bad, "inline", ["cashflow", "debt"])

        with pytest.raises(
            PipelineValidationError,
            match="size_on_post_fee_cfads must be a strict boolean",
        ):
            run_v14_pipeline(config=cfg_bad, validation_mode="off")


def test_oracle_4_conflicting_sections_duplicate_keys_and_yaml_hardening(
    tmp_path: Path,
) -> None:
    """Duplicate case-variant keys, conflicting section flags, and YAML bombs fail closed."""
    base_cfg = _analytical_level_cfads_config(fee_rate=0.01)

    # Identical boolean in both debt and Financing_Terms is permitted.
    cfg_agree = copy.deepcopy(base_cfg)
    cfg_agree["debt"]["size_on_post_fee_cfads"] = True
    cfg_agree["Financing_Terms"]["size_on_post_fee_cfads"] = True
    assert resolve_size_on_post_fee_cfads(cfg_agree) is True

    # Conflicting booleans across debt and Financing_Terms fail closed.
    cfg_conflict = copy.deepcopy(base_cfg)
    cfg_conflict["debt"]["size_on_post_fee_cfads"] = True
    cfg_conflict["Financing_Terms"]["size_on_post_fee_cfads"] = False
    with pytest.raises(
        ValueError, match="Conflicting size_on_post_fee_cfads declarations"
    ):
        resolve_size_on_post_fee_cfads(cfg_conflict)
    with pytest.raises(
        ConfigValidationError, match="Conflicting size_on_post_fee_cfads declarations"
    ):
        validate_config_for_v14(cfg_conflict, "inline", ["cashflow", "debt"])

    # Duplicate case-variant keys in one section fail closed.
    cfg_dup = copy.deepcopy(base_cfg)
    cfg_dup["debt"]["SIZE_ON_POST_FEE_CFADS"] = True
    with pytest.raises(
        ValueError, match="Conflicting case-variant 'size_on_post_fee_cfads' keys"
    ):
        resolve_size_on_post_fee_cfads(cfg_dup)

    # Non-mapping debt section fails closed when Financing_Terms omits override.
    with pytest.raises(ValueError, match="debt section must be a mapping"):
        resolve_size_on_post_fee_cfads({"debt": "invalid"})

    # rows_carry_post_fee_cfads returns False when flag is False or non-bool or fees are 0.
    assert (
        rows_carry_post_fee_cfads(
            {"debt": {"size_on_post_fee_cfads": False}}, [{"senior_fee_lkr": 100.0}]
        )
        is False
    )
    with pytest.raises(
        ValueError, match="size_on_post_fee_cfads must be a strict boolean"
    ):
        rows_carry_post_fee_cfads(
            {"debt": {"size_on_post_fee_cfads": "bad"}}, [{"senior_fee_lkr": 100.0}]
        )
    assert (
        rows_carry_post_fee_cfads(
            {"debt": {"size_on_post_fee_cfads": True}}, [{"senior_fee_lkr": 0.0}]
        )
        is False
    )
    assert (
        rows_carry_post_fee_cfads(
            {"debt": {"size_on_post_fee_cfads": True}}, [{"senior_fee_lkr": 50.0}]
        )
        is True
    )

    # YAML defaults loader guards: canonical load + anchor/alias rejection + missing block rejection.
    defaults_obj = load_post_fee_sizing_defaults()
    assert isinstance(defaults_obj, PostFeeSizingDefaults)
    assert defaults_obj.size_on_post_fee_cfads is False

    alias_yaml = tmp_path / "alias_bomb.yaml"
    alias_yaml.write_text(
        "defaults:\n  debt: &d\n    size_on_post_fee_cfads: false\n  copy: *d\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"YAML anchors .* are forbidden"):
        load_post_fee_sizing_defaults(defaults_path=alias_yaml)

    missing_file = tmp_path / "does_not_exist.yaml"
    with pytest.raises(ValueError, match="Missing defaults configuration file"):
        load_post_fee_sizing_defaults(defaults_path=missing_file)

    list_yaml = tmp_path / "list_top.yaml"
    list_yaml.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="top-level YAML must be a mapping"):
        load_post_fee_sizing_defaults(defaults_path=list_yaml)

    no_defaults_yaml = tmp_path / "no_defaults.yaml"
    no_defaults_yaml.write_text("other: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing 'defaults' mapping"):
        load_post_fee_sizing_defaults(defaults_path=no_defaults_yaml)

    missing_debt_yaml = tmp_path / "missing_debt.yaml"
    missing_debt_yaml.write_text("defaults: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"missing 'defaults\.debt' mapping"):
        load_post_fee_sizing_defaults(defaults_path=missing_debt_yaml)

    with pytest.raises(ValueError, match="finite positive float"):
        PostFeeSizingDefaults(
            size_on_post_fee_cfads=False,
            post_fee_gearing_bisection_tol=True,
            post_fee_inner_fee_tol_usd=1e-6,
            post_fee_inner_max_passes=25,
        )
    with pytest.raises(ValueError, match="must be > 0 and finite"):
        PostFeeSizingDefaults(
            size_on_post_fee_cfads=False,
            post_fee_gearing_bisection_tol=0.0,
            post_fee_inner_fee_tol_usd=1e-6,
            post_fee_inner_max_passes=25,
        )
    with pytest.raises(ValueError, match="post_fee_inner_max_passes must be >= 1"):
        PostFeeSizingDefaults(
            size_on_post_fee_cfads=False,
            post_fee_gearing_bisection_tol=1e-8,
            post_fee_inner_fee_tol_usd=1e-6,
            post_fee_inner_max_passes=0,
        )

    with pytest.raises(ValueError, match="config must be a mapping"):
        resolve_size_on_post_fee_cfads("not_a_mapping")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Conflicting case-variant 'debt' sections"):
        resolve_size_on_post_fee_cfads({"debt": {}, "DEBT": {}})
    assert resolve_size_on_post_fee_cfads({"debt": None}) is False

    # Cashflow-only schema validation (no debt / Financing_Terms section) & validation_mode='off' guards
    cashflow_only_cfg = copy.deepcopy(base_cfg)
    cashflow_only_cfg.pop("debt", None)
    cashflow_only_cfg.pop("Financing_Terms", None)
    validate_config_for_v14(cashflow_only_cfg, "inline", ["cashflow"])

    bad_refi_cfg = copy.deepcopy(base_cfg)
    bad_refi_cfg["Financing_Terms"]["balloon_treatment"] = "refinance"
    bad_refi_cfg["constraints"].pop("refinancing", None)
    with pytest.raises(PipelineValidationError, match="refinance"):
        run_v14_pipeline(config=bad_refi_cfg, validation_mode="off")

    with pytest.raises(PipelineValidationError, match="tax block must be a mapping"):
        _size_debt_on_post_fee_levered_cfads(
            {**base_cfg, "tax": "bad"},
            build_annual_rows=lambda *a, **k: [],
            forbid_toy_fallback=False,
        )
    with pytest.raises(
        PipelineValidationError, match="tax.interest_deductibility must be a boolean"
    ):
        _size_debt_on_post_fee_levered_cfads(
            {**base_cfg, "tax": {"interest_deductibility": "bad"}},
            build_annual_rows=lambda *a, **k: [],
            forbid_toy_fallback=False,
        )
