"""Tests for opt-in model-basis held-financing sponsor returns (#2141)."""

from __future__ import annotations

import copy
import math
from typing import Any

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
from analytics.mc.fixed_debt_coverage import (
    committed_base_dscr_tolerance,
    committed_interest_fixed_debt_min_dscr,
    freeze_committed_model_schedule,
)
from analytics.mc.held_equity_returns import (
    BoundModelEvaluation,
    HeldEquityCohortResult,
    HeldFinancingSchedule,
    evaluate_held_equity_cohort,
    evaluate_held_equity_trial,
    freeze_held_model_financing,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.scenario_loader import load_scenario_config
from finance.cashflow_v14 import OperatingCashAdjustment


def _independent_npv(rate: float, cashflows: tuple[float, ...] | list[float]) -> float:
    """Independent NPV formula (never importing finance.irr)."""
    return sum(float(cf) / ((1.0 + rate) ** t) for t, cf in enumerate(cashflows))


def _independent_bisect_irr(
    cashflows: tuple[float, ...] | list[float],
    low: float = -0.95,
    high: float = 2.0,
) -> float:
    """Independent root solver verifying NPV(r) = 0 without calling finance.irr."""
    f_low = _independent_npv(low, cashflows)
    f_high = _independent_npv(high, cashflows)
    assert f_low * f_high <= 0.0, f"bracket mismatch: {f_low}, {f_high}"
    for _ in range(120):
        mid = 0.5 * (low + high)
        f_mid = _independent_npv(mid, cashflows)
        if abs(f_mid) < 1e-11:
            return mid
        if f_low * f_mid <= 0.0:
            high = mid
            f_high = f_mid
        else:
            low = mid
            f_low = f_mid
    return 0.5 * (low + high)


def _simple_amortizing_config() -> dict[str, Any]:
    """Minimal deterministic amortizing scenario for closed-form oracle checks."""
    cfg = load_scenario_config("scenarios/test_base_scenario.yaml")
    cfg["project"].update(
        {
            "degradation_pct": 0.0,
            "grid_loss_pct": 0.0,
            "life_years": 10,
        }
    )
    cfg["fx"]["annual_depr"] = 0.0
    cfg["risk"]["haircut_pct"] = 0.0
    cfg["tax"].update(
        {
            "depreciation_years": 10,
            "tax_holiday_years": 0,
            "loss_carryforward_years": 0,
            "interest_deductibility": True,
            "capitalize_idc_in_depreciable_base": False,
        }
    )
    cfg["Financing_Terms"].update(
        {
            "construction_periods": 1,
            "tenor_years": 10,
            "reserves": {"dsra_months": 0},
            "construction_schedule": [100.0],
            "debt_drawdown_pct": [1.0],
        }
    )
    return cfg


def _evaluate(
    cfg: dict[str, Any], overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    return evaluate_with_overrides(
        raw_config=cfg, overrides=overrides, return_full_result=True
    )


def test_same_financing_base_parity_lendercase_and_amortizing() -> None:
    """Trial=base exactly matches pre-existing pipeline equity cashflows, IRR, and NPV."""
    for scenario_path in (
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
        "scenarios/test_base_scenario.yaml",
    ):
        cfg = load_scenario_config(scenario_path)
        base_full = _evaluate(cfg)
        base_ed = base_full["equity_distribution"]
        base_summary = base_ed["equity_summary"]

        held = freeze_held_model_financing(base_config=cfg, base_evaluation=base_full)
        assert isinstance(held, HeldFinancingSchedule)
        assert held.base_equity_irr == pytest.approx(
            base_summary["equity_irr"], abs=1e-12
        )
        assert held.base_equity_npv_usd == pytest.approx(
            base_summary["equity_npv"], abs=1e-6
        )
        assert list(held.base_equity_cashflows_usd) == pytest.approx(
            base_ed["equity_cashflows_usd"], abs=1e-6
        )

        cohort = evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[
                BoundModelEvaluation(
                    trial_identity="base", overrides=None, full_result=base_full
                )
            ],
            expected_trial_identities=["base"],
        )
        assert isinstance(cohort, HeldEquityCohortResult)
        assert cohort.notice == F5_NON_RELIANCE_NOTICE
        trial = cohort.trials[0]

        assert trial.held_equity_investment_usd == pytest.approx(
            base_summary["equity_investment_usd"], abs=1e-6
        )
        assert list(trial.held_sponsor_cashflows_usd) == pytest.approx(
            base_ed["equity_cashflows_usd"], abs=1e-6
        )
        assert trial.held_equity_irr == pytest.approx(
            base_summary["equity_irr"], abs=1e-12
        )
        assert trial.held_equity_npv_usd == pytest.approx(
            base_summary["equity_npv"], abs=1e-6
        )
        assert trial.held_cash_conservation_gap_usd < 1e-4

        evaluated_base = resolved_trial_config(cfg, None, base_full)
        dscr_tol = (
            committed_base_dscr_tolerance(base_full["debt_result"], evaluated_base)
            + 1e-12
        )
        assert trial.committed_fixed_debt_min_dscr == pytest.approx(
            base_full["debt_result"]["min_dscr"], abs=dscr_tol
        )


def test_fx_and_operating_stress_responsiveness_and_strict_separation() -> None:
    """Held-financing IRR/NPV responds to FX and operating stress and stays distinct from resized/DSCR."""
    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    base_cfg_snapshot = copy.deepcopy(cfg)
    base_full = _evaluate(cfg)
    base_snapshot = copy.deepcopy(base_full)

    ov_fx_weak = {"fx.start_lkr_per_usd": 380.0}
    ov_op_stress = {"fx.start_lkr_per_usd": 370.0, "project.capacity_factor": 0.29}
    ov_upside = {"fx.start_lkr_per_usd": 295.0, "project.capacity_factor": 0.37}

    t_fx = _evaluate(cfg, ov_fx_weak)
    t_stress = _evaluate(cfg, ov_op_stress)
    t_upside = _evaluate(cfg, ov_upside)

    cohort = evaluate_held_equity_cohort(
        base_config=cfg,
        base_evaluation=base_full,
        evaluations=[
            BoundModelEvaluation("base", None, base_full, index=0),
            BoundModelEvaluation("fx-weak", ov_fx_weak, t_fx, index=1),
            BoundModelEvaluation("op-stress", ov_op_stress, t_stress, index=2),
            BoundModelEvaluation("upside", ov_upside, t_upside, index=3),
        ],
        expected_trial_identities=["base", "fx-weak", "op-stress", "upside"],
    )

    # Caller inputs remain unmutated.
    assert cfg == base_cfg_snapshot
    assert base_full == base_snapshot

    r_base, r_fx, r_stress, r_upside = cohort.trials
    # Responsiveness guard (TEST-01): FX depreciation & lower yield strictly worsen equity NPV/IRR;
    # upside strictly improves equity NPV/IRR.
    assert r_fx.held_equity_npv_usd < r_base.held_equity_npv_usd
    assert r_fx.held_equity_irr is not None and r_base.held_equity_irr is not None
    assert r_fx.held_equity_irr < r_base.held_equity_irr
    assert r_stress.held_equity_npv_usd < r_fx.held_equity_npv_usd
    assert r_upside.held_equity_npv_usd > r_base.held_equity_npv_usd
    assert (
        r_upside.held_equity_irr is not None
        and r_upside.held_equity_irr > r_base.held_equity_irr
    )

    # Strict separation: when trial debt resizes, held IRR/NPV differs from trial-resized IRR/NPV,
    # and committed-interest DSCR matches independent fixed-debt oracle rather than leaking into IRR.
    schedule = freeze_committed_model_schedule(base_full)
    for ov, raw_full, res in (
        (ov_fx_weak, t_fx, r_fx),
        (ov_op_stress, t_stress, r_stress),
        (ov_upside, t_upside, r_upside),
    ):
        assert res.trial_resized_debt_total_usd != pytest.approx(
            cohort.base_financing.debt_total_usd
        )
        assert res.held_equity_npv_usd != pytest.approx(
            res.trial_resized_equity_npv_usd, abs=1.0
        )
        if res.held_equity_irr is not None and res.trial_resized_equity_irr is not None:
            assert res.held_equity_irr != pytest.approx(
                res.trial_resized_equity_irr, abs=1e-5
            )

        eval_cfg = resolved_trial_config(cfg, ov, raw_full)
        expected_dscr = committed_interest_fixed_debt_min_dscr(
            schedule, base_full["debt_result"], raw_full, eval_cfg
        )
        assert res.committed_fixed_debt_min_dscr == pytest.approx(
            expected_dscr, abs=1e-12
        )
        assert res.committed_fixed_debt_min_dscr != pytest.approx(
            res.held_equity_irr or 0.0, abs=1e-3
        )

    # Under combined operating stress, sponsor faces shortfall cure or lockup on held debt.
    assert r_stress.held_shortfall_years > 0 or r_stress.held_covenant_locked_years > 0
    assert r_stress.held_cash_conservation_gap_usd < 1e-4


def test_signed_sponsor_cash_conservation_and_independent_arithmetic_oracle() -> None:
    """Verify closed-form operating/tax/equity arithmetic and independent NPV/IRR oracles."""
    cfg = _simple_amortizing_config()
    base_full = _evaluate(cfg)
    held = freeze_held_model_financing(base_config=cfg, base_evaluation=base_full)

    # Mild trial and stress trial (FX depreciation + tariff drop triggers covenant lockup
    # and cash shortfall while base $64.8M 7.2% 10-year debt remains held fixed).
    ov_mild = {"fx.start_lkr_per_usd": 330.0, "tariff.lkr_per_kwh": 42.0}
    trial_mild = _evaluate(cfg, ov_mild)

    ov_stress = {"fx.start_lkr_per_usd": 420.0, "tariff.lkr_per_kwh": 21.0}
    trial_stress = _evaluate(cfg, ov_stress)

    cohort = evaluate_held_equity_cohort(
        base_config=cfg,
        base_evaluation=base_full,
        evaluations=[
            BoundModelEvaluation("mild", ov_mild, trial_mild, index=0),
            BoundModelEvaluation("stress", ov_stress, trial_stress, index=1),
        ],
        expected_trial_identities=["mild", "stress"],
    )

    capex_usd = 90_000_000.0
    debt_usd = 64_800_000.0
    eq_inv = capex_usd - debt_usd
    assert held.debt_total_usd == pytest.approx(debt_usd, abs=1e-6)
    assert held.equity_investment_usd == pytest.approx(eq_inv, abs=1e-6)
    assert held.construction_years == 1
    base_svc = [op.scheduled_service_usd for op in held.model_schedule.operating_rows]
    base_int = [op.scheduled_interest_usd for op in held.model_schedule.operating_rows]
    dep_usd = capex_usd / 10.0
    tax_rate = 0.24
    disc_rate = 0.10
    dscr_lockup = 1.25

    for overrides, result in (
        (ov_mild, cohort.trials[0]),
        (ov_stress, cohort.trials[1]),
    ):
        fx = float(overrides["fx.start_lkr_per_usd"])
        tariff_lkr = float(overrides["tariff.lkr_per_kwh"])
        aep_kwh = 75.0 * 1000.0 * 8760.0 * 0.43
        rev_lkr = aep_kwh * tariff_lkr
        opex_lkr = 8_000_000.0 * fx
        ebitda_lkr = rev_lkr - opex_lkr
        dep_lkr = dep_usd * fx

        expected_dists: list[float] = []
        trapped_cash = 0.0
        for yr in range(10):
            interest_lkr = base_int[yr] * fx
            taxable_lkr = ebitda_lkr - dep_lkr - interest_lkr
            tax_lkr = max(0.0, taxable_lkr * tax_rate)
            cfads_usd = (ebitda_lkr - tax_lkr) / fx
            svc_usd = base_svc[yr]
            cf_after = cfads_usd - svc_usd
            dscr = (cfads_usd / svc_usd) if svc_usd > 0.0 else None
            if cf_after < 0.0:
                shortfall = -cf_after
                used_trapped = min(shortfall, trapped_cash)
                trapped_cash -= used_trapped
                cure = shortfall - used_trapped
                dist = -cure
            elif dscr is not None and dscr < dscr_lockup - 1e-9:
                trapped_cash += cf_after
                dist = 0.0
            else:
                dist = cf_after + trapped_cash
                trapped_cash = 0.0
            expected_dists.append(dist)
        if trapped_cash > 1e-9:
            expected_dists[-1] += trapped_cash

        expected_cfs = [-eq_inv, 0.0, *expected_dists]
        expected_npv = _independent_npv(disc_rate, expected_cfs)
        expected_irr = _independent_bisect_irr(expected_cfs)

        assert list(result.held_sponsor_cashflows_usd) == pytest.approx(
            expected_cfs, abs=1e-4
        )
        assert result.held_equity_npv_usd == pytest.approx(expected_npv, abs=1e-4)
        assert result.held_equity_irr is not None
        assert result.held_equity_irr == pytest.approx(expected_irr, abs=1e-9)
        assert abs(_independent_npv(result.held_equity_irr, expected_cfs)) < 1e-5
        assert result.held_cash_conservation_gap_usd < 1e-6
        assert result.held_net_cash_flow_usd == pytest.approx(
            sum(expected_cfs), abs=1e-6
        )

    assert cohort.trials[1].held_covenant_locked_years > 0
    assert cohort.trials[1].held_equity_npv_usd < cohort.trials[0].held_equity_npv_usd

    # Extreme wipeout where cumulative inflows < initial equity: undefined IRR preserves
    # finite NPV and full signed sponsor cash conservation.
    ov_wipeout = {"tariff.lkr_per_kwh": 6.0}
    trial_wipeout = _evaluate(cfg, ov_wipeout)
    wipeout_res = evaluate_held_equity_trial(
        base_config=cfg,
        held_financing=held,
        trial=BoundModelEvaluation("wipeout", ov_wipeout, trial_wipeout, index=0),
    )
    assert wipeout_res.held_shortfall_years == 10
    assert wipeout_res.held_sponsor_cure_total_usd > 0.0
    assert math.isfinite(wipeout_res.held_equity_npv_usd)
    assert wipeout_res.held_equity_npv_usd == pytest.approx(
        _independent_npv(disc_rate, wipeout_res.held_sponsor_cashflows_usd), abs=1e-4
    )
    assert wipeout_res.held_equity_irr is None
    assert wipeout_res.held_equity_irr_pct is None
    assert wipeout_res.held_cash_conservation_gap_usd < 1e-6


def test_whole_cohort_ordered_coverage_and_binding() -> None:
    """Enforce whole-cohort ordered coverage, aggregation, and config binding."""
    cfg = _simple_amortizing_config()
    base_full = _evaluate(cfg)
    ov1 = {"tariff.lkr_per_kwh": 52.0}
    ov2 = {"tariff.lkr_per_kwh": 6.0}  # Undefined IRR wipeout
    t1 = _evaluate(cfg, ov1)
    t2 = _evaluate(cfg, ov2)

    ev0 = BoundModelEvaluation("t-0", None, base_full, index=0)
    ev1 = BoundModelEvaluation("t-1", ov1, t1, index=1)
    ev2 = BoundModelEvaluation("t-2", ov2, t2, index=2)

    cohort = evaluate_held_equity_cohort(
        base_config=cfg,
        base_evaluation=base_full,
        evaluations=[ev0, ev1, ev2],
        expected_trial_identities=["t-0", "t-1", "t-2"],
    )
    assert cohort.trial_identities == ("t-0", "t-1", "t-2")
    assert cohort.undefined_irr_trial_identities == ("t-2",)
    assert cohort.min_held_equity_npv_usd == pytest.approx(
        cohort.trials[2].held_equity_npv_usd
    )
    assert cohort.max_held_equity_npv_usd == pytest.approx(
        cohort.trials[1].held_equity_npv_usd
    )

    with pytest.raises(ValueError, match="non-empty ordered sequence"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[],
        )

    with pytest.raises(ValueError, match="incomplete or mismatched cohort"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[ev0, ev1],
            expected_trial_identities=["t-0", "t-1", "t-2"],
        )

    with pytest.raises(ValueError, match="incomplete or mismatched cohort"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[ev0, ev1, ev2],
            expected_trial_identities=["t-0", "t-1"],
        )

    with pytest.raises(ValueError, match="cohort order mismatch"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[
                ev0,
                BoundModelEvaluation("t-2", ov2, t2),
                BoundModelEvaluation("t-1", ov1, t1),
            ],
            expected_trial_identities=["t-0", "t-1", "t-2"],
        )

    with pytest.raises(ValueError, match="unordered cohort entry"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[ev0, BoundModelEvaluation("t-1", ov1, t1, index=2)],
        )

    with pytest.raises(ValueError, match="duplicate cohort trial_identity"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[ev0, BoundModelEvaluation("t-0", ov1, t1)],
        )

    with pytest.raises(ValueError, match="non-empty stripped string"):
        BoundModelEvaluation("  bad ", ov1, t1)

    # Mismatched overrides vs evaluated config fails closed via resolved_trial_config.
    with pytest.raises(ValueError):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[
                BoundModelEvaluation("tampered-ov", {"tariff.lkr_per_kwh": 99.0}, t1)
            ],
        )

    toy_eval = copy.deepcopy(t1)
    toy_eval["toy_fallback"] = True
    with pytest.raises(ValueError, match="toy fallback"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[BoundModelEvaluation("toy", ov1, toy_eval)],
        )

    underscore_toy_eval = copy.deepcopy(t1)
    underscore_toy_eval["_toy_fallback"] = True
    with pytest.raises(ValueError, match="toy fallback"):
        evaluate_held_equity_cohort(
            base_config=cfg,
            base_evaluation=base_full,
            evaluations=[BoundModelEvaluation("toy-priv", ov1, underscore_toy_eval)],
        )

    base_toy_eval = copy.deepcopy(base_full)
    base_toy_eval["_toy_fallback"] = True
    with pytest.raises(ValueError, match="toy fallback"):
        freeze_held_model_financing(base_config=cfg, base_evaluation=base_toy_eval)

    # Standalone evaluate_held_equity_trial rejects base_config mismatch vs held base_config_sha256.
    held_simple = freeze_held_model_financing(
        base_config=cfg, base_evaluation=base_full
    )
    wrong_base_cfg = copy.deepcopy(cfg)
    wrong_base_cfg["tariff"]["lkr_per_kwh"] = 50.0
    wrong_trial = _evaluate(wrong_base_cfg, ov1)
    with pytest.raises(ValueError, match="base_config_sha256"):
        evaluate_held_equity_trial(
            base_config=wrong_base_cfg,
            held_financing=held_simple,
            trial=BoundModelEvaluation("wrong-base", ov1, wrong_trial),
        )

    # Also validate base_overrides consistency in standalone evaluate_held_equity_trial.
    ov_base_mode = {
        "Financing_Terms.bridge_period_treatment": "construction_capitalized"
    }
    base_mode_eval = _evaluate(cfg, ov_base_mode)
    held_mode = freeze_held_model_financing(
        base_config=cfg,
        base_overrides=ov_base_mode,
        base_evaluation=base_mode_eval,
    )
    mode_trial = _evaluate(cfg, {**ov_base_mode, **ov1})
    ok_mode = evaluate_held_equity_trial(
        base_config=cfg,
        held_financing=held_mode,
        trial=BoundModelEvaluation("ok-mode", {**ov_base_mode, **ov1}, mode_trial),
    )
    assert ok_mode.held_cash_conservation_gap_usd < 1e-4
    with pytest.raises(ValueError, match="base_config_sha256"):
        evaluate_held_equity_trial(
            base_config=cfg,
            held_financing=held_mode,
            trial=BoundModelEvaluation(
                "bad-base-ov", {**ov_base_mode, **ov1}, mode_trial
            ),
            base_overrides={
                "Financing_Terms.bridge_period_treatment": "historical_fold"
            },
        )


def test_rejects_unsupported_calendars_conditional_balloon_and_invalid_financing_cash() -> (
    None
):
    """Reject quarterly sculpting, partial/misaligned calendars, cash_sweep balloons, and bad cash."""
    lender_cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    lender_base = _evaluate(lender_cfg)

    # 1. Conditional balloon cash: cash_sweep with positive balloon must fail closed.
    sweep_ov = {"Financing_Terms.balloon_treatment": "cash_sweep"}
    sweep_eval = _evaluate(lender_cfg, sweep_ov)
    with pytest.raises(ValueError, match="conditional balloon cash"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=sweep_ov,
            base_evaluation=sweep_eval,
        )

    # 2. Quarterly sculpting calendar unsupported on base or trial.
    qs_ov = {
        "cashflow.monthly.cod_month": 1,
        "cashflow.monthly.quarterly_sculpting.enabled": True,
    }
    qs_eval = _evaluate(lender_cfg, qs_ov)
    with pytest.raises(ValueError, match="quarterly sculpting"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=qs_ov,
            base_evaluation=qs_eval,
        )

    # 3. Partial first year grid availability and non-January COD unsupported.
    partial_ov = {"project.first_year_grid_unavailable_months": 3}
    partial_eval = _evaluate(lender_cfg, partial_ov)
    with pytest.raises(ValueError, match="partial operating first year"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=partial_ov,
            base_evaluation=partial_eval,
        )

    july_ov = {"project.cod_month": 7}
    july_eval = _evaluate(lender_cfg, july_ov)
    with pytest.raises(ValueError, match="non-January project.cod_month"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=july_ov,
            base_evaluation=july_eval,
        )

    recv_ov = {"cashflow.monthly.cod_month": 1, "cashflow.monthly.receivable_days": 45}
    recv_eval = _evaluate(lender_cfg, recv_ov)
    with pytest.raises(ValueError, match="receivable_days"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=recv_ov,
            base_evaluation=recv_eval,
        )

    # 4. Non-contiguous operating years / construction mismatch between base and trial.
    bad_year_eval = copy.deepcopy(lender_base)
    bad_year_eval["annual_rows"][1]["year"] = 99
    with pytest.raises(ValueError):
        freeze_held_model_financing(
            base_config=lender_cfg, base_evaluation=bad_year_eval
        )

    simple_cfg = _simple_amortizing_config()
    simple_base = _evaluate(simple_cfg)
    held_simple = freeze_held_model_financing(
        base_config=simple_cfg, base_evaluation=simple_base
    )
    bad_constr_ov = {
        "Financing_Terms.construction_periods": 2,
        "Financing_Terms.construction_schedule": [50.0, 50.0],
        "Financing_Terms.debt_drawdown_pct": [0.5, 0.5],
    }
    bad_constr_eval = _evaluate(simple_cfg, bad_constr_ov)
    with pytest.raises(ValueError, match="construction_years=2"):
        evaluate_held_equity_trial(
            base_config=simple_cfg,
            held_financing=held_simple,
            trial=BoundModelEvaluation("bad-constr", bad_constr_ov, bad_constr_eval),
        )

    # 5. Non-finite & boolean financing values rejected.
    nan_eval = copy.deepcopy(simple_base)
    nan_eval["debt_result"]["debt_service_total"][0] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        freeze_held_model_financing(base_config=simple_cfg, base_evaluation=nan_eval)

    bool_eval = copy.deepcopy(simple_base)
    bool_eval["debt_result"]["senior_fee_usd"][0] = True
    with pytest.raises(ValueError, match="finite"):
        freeze_held_model_financing(base_config=simple_cfg, base_evaluation=bool_eval)

    # 6. Financing cash mismatches: tampered base equity_distribution, unbalanced S&U,
    # nonzero deferred senior fees, CAPEX <= held_debt_total, altered tax debt shield.
    tampered_ed = copy.deepcopy(simple_base)
    tampered_ed["equity_distribution"]["equity_cashflows_usd"][2] += 50_000.0
    with pytest.raises(ValueError, match="financing cash mismatch"):
        freeze_held_model_financing(base_config=simple_cfg, base_evaluation=tampered_ed)

    unbalanced_sau = copy.deepcopy(lender_base)
    unbalanced_sau["debt_result"]["funding"]["sources_and_uses"]["balanced"] = False
    with pytest.raises(ValueError, match="unbalanced"):
        freeze_held_model_financing(
            base_config=lender_cfg, base_evaluation=unbalanced_sau
        )

    deferred_eval = copy.deepcopy(simple_base)
    deferred_eval["debt_result"]["senior_fee_deferred_usd"][2] = 25_000.0
    with pytest.raises(ValueError, match="deferred senior fee"):
        freeze_held_model_financing(
            base_config=simple_cfg, base_evaluation=deferred_eval
        )

    low_capex_ov = {"capex.usd_total": 50_000_000.0}  # <= held $64.8M debt
    low_capex_eval = _evaluate(simple_cfg, low_capex_ov)
    with pytest.raises(ValueError, match="does not exceed held model debt"):
        evaluate_held_equity_trial(
            base_config=simple_cfg,
            held_financing=held_simple,
            trial=BoundModelEvaluation("low-capex", low_capex_ov, low_capex_eval),
        )

    tax_shield_ov = {"tax.interest_deductibility": False}
    tax_shield_eval = _evaluate(simple_cfg, tax_shield_ov)
    with pytest.raises(ValueError, match="interest_deductibility"):
        evaluate_held_equity_trial(
            base_config=simple_cfg,
            held_financing=held_simple,
            trial=BoundModelEvaluation("no-int-shield", tax_shield_ov, tax_shield_eval),
        )


def test_bridge_treatments_equity_cfads_match_and_construction_capitalized() -> None:
    """Verify equity_cfads_match (including negative Year-1 CFADS) and construction_capitalized."""
    lender_cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    for treatment in ("equity_cfads_match", "construction_capitalized"):
        ov_base = {"Financing_Terms.bridge_period_treatment": treatment}
        base_full = _evaluate(lender_cfg, ov_base)
        held = freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=ov_base,
            base_evaluation=base_full,
        )
        assert held.bridge_period_treatment == treatment

        ov_stress = {**ov_base, "fx.start_lkr_per_usd": 365.0}
        trial_stress = _evaluate(lender_cfg, ov_stress)
        cohort = evaluate_held_equity_cohort(
            base_config=lender_cfg,
            base_overrides=ov_base,
            base_evaluation=base_full,
            evaluations=[
                BoundModelEvaluation("base", ov_base, base_full, index=0),
                BoundModelEvaluation("stress", ov_stress, trial_stress, index=1),
            ],
            expected_trial_identities=["base", "stress"],
        )
        assert cohort.trials[0].held_equity_npv_usd == pytest.approx(
            held.base_equity_npv_usd, abs=1e-6
        )
        assert (
            cohort.trials[1].held_equity_npv_usd < cohort.trials[0].held_equity_npv_usd
        )
        assert cohort.trials[1].held_cash_conservation_gap_usd < 1e-4

    # Independent closed-form oracle for equity_cfads_match on positive, negative, and
    # contaminated trial_debt_result.cfads_bridge_usd trials, plus operating_adjustments.
    simple_cfg = _simple_amortizing_config()
    simple_cfg["Financing_Terms"]["bridge_period_treatment"] = "equity_cfads_match"
    simple_base = _evaluate(simple_cfg)
    held_match = freeze_held_model_financing(
        base_config=simple_cfg, base_evaluation=simple_base
    )

    base_svc = [
        op.scheduled_service_usd for op in held_match.model_schedule.operating_rows
    ]
    base_int = [
        op.scheduled_interest_usd for op in held_match.model_schedule.operating_rows
    ]
    aep_kwh = 75.0 * 1000.0 * 8760.0 * 0.43
    dep_usd = 90_000_000.0 / 10.0

    # Downside trial with negative Year-1 CFADS AND contaminated trial cfads_bridge_usd.
    ov_neg = {"fx.start_lkr_per_usd": 350.0, "tariff.lkr_per_kwh": 2.0}
    trial_neg = _evaluate(simple_cfg, ov_neg)
    trial_neg_contam = copy.deepcopy(trial_neg)
    trial_neg_contam["debt_result"]["cfads_bridge_usd"] = -7_654_321.0
    adj_y1 = OperatingCashAdjustment(
        operating_year=1,
        revenue_lkr=350.0 * 1_000_000.0,
        cost_lkr=0.0,
        source_receipt_sha256="a" * 64,
    )
    res_neg = evaluate_held_equity_trial(
        base_config=simple_cfg,
        held_financing=held_match,
        trial=BoundModelEvaluation("neg-y1", ov_neg, trial_neg_contam, index=0),
        operating_adjustments=(adj_y1,),
    )
    fx = 350.0
    raw_ebitda_lkr_y1 = (aep_kwh * 2.0 + 350.0 * 1_000_000.0) - 8_000_000.0 * fx
    expected_y1_cfads = (
        raw_ebitda_lkr_y1
        - max(0.0, (raw_ebitda_lkr_y1 - dep_usd * fx - base_int[0] * fx) * 0.24)
    ) / fx
    assert expected_y1_cfads < 0.0
    # Negative Year-1 CFADS must NOT be padded or fail on negative cfads_bridge_usd.
    assert res_neg.annual_distributions[0]["cf_pre_debt_usd"] == pytest.approx(
        expected_y1_cfads, abs=1e-4
    )
    assert res_neg.held_cash_conservation_gap_usd < 1e-4

    # Positive Year-1 trial with operating adjustment + contaminated trial cfads_bridge_usd:
    # bridge credit must reflect held-interest + operating_adjustments, NOT trial_debt["cfads_bridge_usd"].
    ov_pos = {"fx.start_lkr_per_usd": 340.0, "tariff.lkr_per_kwh": 45.0}
    trial_pos = _evaluate(simple_cfg, ov_pos)
    trial_pos_contam = copy.deepcopy(trial_pos)
    trial_pos_contam["debt_result"]["cfads_bridge_usd"] = 123_456_789.0
    res_pos = evaluate_held_equity_trial(
        base_config=simple_cfg,
        held_financing=held_match,
        trial=BoundModelEvaluation("pos-y1-contam", ov_pos, trial_pos_contam, index=0),
        operating_adjustments=(adj_y1,),
    )
    fx_pos = 340.0
    ebitda_pos_y1 = (aep_kwh * 45.0 + 350.0 * 1_000_000.0) - 8_000_000.0 * fx_pos
    tax_pos_y1 = max(
        0.0, (ebitda_pos_y1 - dep_usd * fx_pos - base_int[0] * fx_pos) * 0.24
    )
    y1_cfads_held = (ebitda_pos_y1 - tax_pos_y1) / fx_pos
    assert res_pos.annual_distributions[0]["cf_pre_debt_usd"] == pytest.approx(
        1.5 * y1_cfads_held, abs=1e-4
    )
    assert res_pos.annual_distributions[0]["debt_service_usd"] == pytest.approx(
        base_svc[0], abs=1e-4
    )
    assert res_pos.held_cash_conservation_gap_usd < 1e-4

    # Closed-form check for construction_capitalized: Year 1 excludes bridge service.
    cap_cfg = _simple_amortizing_config()
    cap_cfg["Financing_Terms"]["bridge_period_treatment"] = "construction_capitalized"
    cap_base = _evaluate(cap_cfg)
    held_cap = freeze_held_model_financing(
        base_config=cap_cfg, base_evaluation=cap_base
    )
    ov_cap_trial = {"fx.start_lkr_per_usd": 340.0}
    cap_trial = _evaluate(cap_cfg, ov_cap_trial)
    res_cap = evaluate_held_equity_trial(
        base_config=cap_cfg,
        held_financing=held_cap,
        trial=BoundModelEvaluation("cap-trial", ov_cap_trial, cap_trial, index=0),
    )
    # Year-1 debt service equals Year-2 service (bridge period was capitalized, not folded).
    assert res_cap.annual_distributions[0]["debt_service_usd"] == pytest.approx(
        res_cap.annual_distributions[1]["debt_service_usd"], abs=1e-4
    )
    assert res_cap.held_cash_conservation_gap_usd < 1e-4


def test_percent_wacc_and_empty_equity_distribution_shadowing() -> None:
    """Normalize percent-form wacc.cost_of_equity and prevent empty equity_distribution from shadowing equity."""
    base_cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    populated_equity = {
        "enabled": True,
        "min_reserve_months": 6.0,
        "holdback_pct": 10.0,
        "distribution_sweep_pct": 100.0,
    }

    # Configure percent-form wacc.cost_of_equity (12.0 -> 0.12) AND empty equity_distribution: {}
    # alongside populated equity block (with holdback, dividend WHT, DSRA target).
    cfg = copy.deepcopy(base_cfg)
    cfg["wacc"]["cost_of_equity"] = 12.0
    cfg["equity_distribution"] = {}
    cfg["equity"] = copy.deepcopy(populated_equity)

    base_full = _evaluate(cfg)
    held = freeze_held_model_financing(base_config=cfg, base_evaluation=base_full)
    assert held.discount_rate == pytest.approx(0.12, abs=1e-12)
    assert held.holdback_pct == pytest.approx(10.0, abs=1e-12)
    assert held.wht_on_dividends_enabled is True
    assert held.wht_on_dividends_rate == pytest.approx(0.15, abs=1e-12)

    ov_fx = {"fx.start_lkr_per_usd": 360.0}
    trial_full = _evaluate(cfg, ov_fx)
    res = evaluate_held_equity_trial(
        base_config=cfg,
        held_financing=held,
        trial=BoundModelEvaluation("fx-pct-wacc", ov_fx, trial_full, index=0),
    )
    assert res.held_discount_rate == pytest.approx(0.12, abs=1e-12)
    assert sum(row["wht_on_dividends_usd"] for row in res.annual_distributions) > 0.0
    assert res.held_cash_conservation_gap_usd < 1e-4

    # Equivalent decimal override matches percent-form held rate, while distinct rate is rejected.
    ov_same_dec = {"wacc.cost_of_equity": 0.12, "fx.start_lkr_per_usd": 350.0}
    trial_same_dec = _evaluate(cfg, ov_same_dec)
    res_same = evaluate_held_equity_trial(
        base_config=cfg,
        held_financing=held,
        trial=BoundModelEvaluation("same-dec", ov_same_dec, trial_same_dec, index=0),
    )
    assert res_same.held_discount_rate == pytest.approx(0.12, abs=1e-12)

    ov_diff_ke = {"wacc.cost_of_equity": 15.0}
    trial_diff_ke = _evaluate(cfg, ov_diff_ke)
    with pytest.raises(ValueError, match="cost of equity"):
        evaluate_held_equity_trial(
            base_config=cfg,
            held_financing=held,
            trial=BoundModelEvaluation("diff-ke", ov_diff_ke, trial_diff_ke, index=0),
        )

    # target_equity_return percent form also normalizes properly.
    cfg_target = copy.deepcopy(base_cfg)
    del cfg_target["wacc"]["cost_of_equity"]
    cfg_target["wacc"]["target_equity_return"] = 12.0
    cfg_target["equity_distribution"] = {}
    cfg_target["equity"] = copy.deepcopy(populated_equity)
    base_target = _evaluate(cfg_target)
    held_target = freeze_held_model_financing(
        base_config=cfg_target, base_evaluation=base_target
    )
    assert held_target.discount_rate == pytest.approx(0.12, abs=1e-12)
    assert held_target.holdback_pct == pytest.approx(10.0, abs=1e-12)
    t_target = _evaluate(cfg_target, ov_fx)
    res_target = evaluate_held_equity_trial(
        base_config=cfg_target,
        held_financing=held_target,
        trial=BoundModelEvaluation("target-ke", ov_fx, t_target, index=0),
    )
    assert res_target.held_discount_rate == pytest.approx(0.12, abs=1e-12)


def test_wacc_precedence_drives_discount_rate_and_capm_drift() -> None:
    """Enforce pipeline WACC precedence over shadowed equity.discount_rate and reject CAPM/drives drift."""
    lender_cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")

    # 1. Valid config carrying shadowed equity.discount_rate=0.10 alongside driving
    # build_up WACC (cost_of_equity=0.12) must not self-reject.
    shadow_cfg = copy.deepcopy(lender_cfg)
    shadow_cfg["equity"] = {
        "enabled": True,
        "discount_rate": 0.10,
        "min_reserve_months": 6.0,
        "distribution_sweep_pct": 100.0,
        "holdback_pct": 0.0,
    }
    shadow_cfg["wacc"] = {
        "mode": "build_up",
        "drives_discount_rate": True,
        "cost_of_equity": 0.12,
        "prudential_spread_bps": 100,
    }
    shadow_base = _evaluate(shadow_cfg)
    held_shadow = freeze_held_model_financing(
        base_config=shadow_cfg, base_evaluation=shadow_base
    )
    assert held_shadow.discount_rate == pytest.approx(0.12, abs=1e-12)

    ov_fx = {"fx.start_lkr_per_usd": 360.0}
    shadow_trial = _evaluate(shadow_cfg, ov_fx)
    shadow_res = evaluate_held_equity_trial(
        base_config=shadow_cfg,
        held_financing=held_shadow,
        trial=BoundModelEvaluation("shadow-fx", ov_fx, shadow_trial, index=0),
    )
    assert shadow_res.held_discount_rate == pytest.approx(0.12, abs=1e-12)
    assert shadow_res.held_cash_conservation_gap_usd < 1e-4

    # 2. A trial that stops discounting at the WACC and states another equity rate is
    # rejected: 0.10 against the held 0.12.
    lender_base = _evaluate(lender_cfg)
    held_lender = freeze_held_model_financing(
        base_config=lender_cfg, base_evaluation=lender_base
    )
    ov_nodrive = {
        "wacc.drives_discount_rate": False,
        "returns.equity_discount_rate": 0.10,
    }
    nodrive_trial = _evaluate(lender_cfg, ov_nodrive)
    with pytest.raises(ValueError, match="discount_rate"):
        evaluate_held_equity_trial(
            base_config=lender_cfg,
            held_financing=held_lender,
            trial=BoundModelEvaluation("no-drive", ov_nodrive, nodrive_trial, index=0),
        )

    # 3. Payload-level metadata.discount_rate drift is rejected fail-closed.
    tampered_meta_trial = copy.deepcopy(shadow_trial)
    tampered_meta_trial["equity_distribution"]["metadata"]["discount_rate"] = 0.09
    with pytest.raises(ValueError, match="metadata.discount_rate"):
        evaluate_held_equity_trial(
            base_config=shadow_cfg,
            held_financing=held_shadow,
            trial=BoundModelEvaluation(
                "bad-meta-disc", ov_fx, tampered_meta_trial, index=0
            ),
        )

    # 4. CAPM WACC mode accepts matching trials and rejects cost_of_equity drift.
    capm_cfg = _simple_amortizing_config()
    capm_cfg["wacc"] = {
        "mode": "capm",
        "drives_discount_rate": True,
        "risk_free_rate": 0.04,
        "market_risk_premium": 0.06,
        "asset_beta": 0.80,
        "target_debt_to_equity": 1.50,
        "cost_of_debt": 0.07,
        "prudential_spread_bps": 100,
    }
    capm_base = _evaluate(capm_cfg)
    held_capm = freeze_held_model_financing(
        base_config=capm_cfg, base_evaluation=capm_base
    )
    capm_ok_ov = {"fx.start_lkr_per_usd": 340.0}
    capm_ok_trial = _evaluate(capm_cfg, capm_ok_ov)
    capm_res = evaluate_held_equity_trial(
        base_config=capm_cfg,
        held_financing=held_capm,
        trial=BoundModelEvaluation("capm-fx", capm_ok_ov, capm_ok_trial, index=0),
    )
    assert capm_res.held_discount_rate == pytest.approx(
        held_capm.discount_rate, abs=1e-12
    )

    capm_drift_ov = {"wacc.risk_free_rate": 0.06}
    capm_drift_trial = _evaluate(capm_cfg, capm_drift_ov)
    with pytest.raises(ValueError, match="cost of equity"):
        evaluate_held_equity_trial(
            base_config=capm_cfg,
            held_financing=held_capm,
            trial=BoundModelEvaluation(
                "capm-drift", capm_drift_ov, capm_drift_trial, index=0
            ),
        )

    # 5. Non-empty equity_distribution section precedes equity/WACC injection in pipeline,
    # so trial == base must succeed cleanly even when wacc.drives_discount_rate=True differs.
    ed_precedence_cfg = copy.deepcopy(lender_cfg)
    ed_precedence_cfg["equity_distribution"] = {
        "enabled": True,
        "discount_rate": 0.10,
        "min_reserve_months": 6.0,
        "distribution_sweep_pct": 100.0,
        "holdback_pct": 0.0,
    }
    ed_precedence_cfg["wacc"] = {
        "mode": "build_up",
        "drives_discount_rate": True,
        "cost_of_equity": 0.12,
        "prudential_spread_bps": 100,
    }
    ed_base = _evaluate(ed_precedence_cfg)
    held_ed_prec = freeze_held_model_financing(
        base_config=ed_precedence_cfg, base_evaluation=ed_base
    )
    assert held_ed_prec.discount_rate == pytest.approx(0.10, abs=1e-12)
    ed_res = evaluate_held_equity_trial(
        base_config=ed_precedence_cfg,
        held_financing=held_ed_prec,
        trial=BoundModelEvaluation("ed-base", None, ed_base, index=0),
    )
    assert ed_res.held_discount_rate == pytest.approx(0.10, abs=1e-12)
    assert ed_res.held_equity_npv_usd == pytest.approx(
        held_ed_prec.base_equity_npv_usd, abs=1e-6
    )


def test_explicit_equity_unshielded_and_trial_term_drift_rejections() -> None:
    """Exercise unshielded equity, explicit equity commitments, and trial financing-term drift guards."""
    # 1. Both interest_deductibility=False and capitalize_idc_in_depreciable_base=False:
    # exercises unshielded equity row reconstruction path + rejects any trial mismatch.
    unshielded_cfg = _simple_amortizing_config()
    unshielded_cfg["tax"]["interest_deductibility"] = False
    unshielded_cfg["tax"]["capitalize_idc_in_depreciable_base"] = False
    unshielded_base = _evaluate(unshielded_cfg)
    held_unsh = freeze_held_model_financing(
        base_config=unshielded_cfg, base_evaluation=unshielded_base
    )
    ov_fx = {"fx.start_lkr_per_usd": 350.0}
    unsh_trial = _evaluate(unshielded_cfg, ov_fx)
    res_unsh = evaluate_held_equity_trial(
        base_config=unshielded_cfg,
        held_financing=held_unsh,
        trial=BoundModelEvaluation("unsh-fx", ov_fx, unsh_trial, index=0),
    )
    assert res_unsh.held_cash_conservation_gap_usd < 1e-4

    # Reject capitalize_idc_in_depreciable_base / balloon_interest_tax_basis drift on trials.
    cap_idc_ov = {"tax.capitalize_idc_in_depreciable_base": True}
    cap_idc_eval = _evaluate(unshielded_cfg, cap_idc_ov)
    with pytest.raises(ValueError, match="capitalize_idc_in_depreciable_base"):
        evaluate_held_equity_trial(
            base_config=unshielded_cfg,
            held_financing=held_unsh,
            trial=BoundModelEvaluation("idc-drift", cap_idc_ov, cap_idc_eval),
        )

    balloon_basis_ov = {"tax.balloon_interest_tax_basis": "accrued"}
    balloon_basis_eval = _evaluate(unshielded_cfg, balloon_basis_ov)
    with pytest.raises(ValueError, match="balloon_interest_tax_basis"):
        evaluate_held_equity_trial(
            base_config=unshielded_cfg,
            held_financing=held_unsh,
            trial=BoundModelEvaluation(
                "basis-drift", balloon_basis_ov, balloon_basis_eval
            ),
        )

    # 2. Explicit equity_investment_usd mode: valid FX trial passes, while CAPEX change,
    # explicit investment drift, or mode flip fails closed.
    exp_cfg = _simple_amortizing_config()
    exp_cfg["equity_distribution"] = {
        "enabled": True,
        "discount_rate": 0.10,
        "min_dscr_threshold": 1.25,
        "min_reserve_months": 0.0,
        "distribution_sweep_pct": 100.0,
        "holdback_pct": 0.0,
        "equity_investment_usd": 30_000_000.0,
    }
    exp_base = _evaluate(exp_cfg)
    held_exp = freeze_held_model_financing(
        base_config=exp_cfg, base_evaluation=exp_base
    )
    exp_fx_trial = _evaluate(exp_cfg, ov_fx)
    res_exp = evaluate_held_equity_trial(
        base_config=exp_cfg,
        held_financing=held_exp,
        trial=BoundModelEvaluation("exp-fx", ov_fx, exp_fx_trial, index=0),
    )
    assert res_exp.held_equity_investment_usd == pytest.approx(30_000_000.0, abs=1e-6)

    exp_capex_ov = {"capex.usd_total": 95_000_000.0}
    exp_capex_eval = _evaluate(exp_cfg, exp_capex_ov)
    with pytest.raises(ValueError, match="explicit equity is held"):
        evaluate_held_equity_trial(
            base_config=exp_cfg,
            held_financing=held_exp,
            trial=BoundModelEvaluation("exp-capex", exp_capex_ov, exp_capex_eval),
        )

    exp_amt_ov = {"equity_distribution.equity_investment_usd": 32_000_000.0}
    exp_amt_eval = _evaluate(exp_cfg, exp_amt_ov)
    with pytest.raises(ValueError, match="explicit equity_investment_usd"):
        evaluate_held_equity_trial(
            base_config=exp_cfg,
            held_financing=held_exp,
            trial=BoundModelEvaluation("exp-amt", exp_amt_ov, exp_amt_eval),
        )

    exp_mode_ov = {"equity_distribution.equity_investment_usd": None}
    exp_mode_eval = _evaluate(exp_cfg, exp_mode_ov)
    with pytest.raises(ValueError, match="investment mode differs"):
        evaluate_held_equity_trial(
            base_config=exp_cfg,
            held_financing=held_exp,
            trial=BoundModelEvaluation("exp-mode", exp_mode_ov, exp_mode_eval),
        )

    # 3. Equity waterfall terms (holdback, WHT switches) & calendar parity across trials.
    for ov, expected_msg in (
        ({"equity_distribution.holdback_pct": 15.0}, "holdback_pct"),
        (
            {"tax.wht_gross_up": True, "tax.wht_on_interest_to_nonresidents": 0.05},
            "wht_gross_up",
        ),
        (
            {"tax.wht_on_dividends_enabled": True, "tax.wht_on_dividends": 0.0},
            "wht_on_dividends_enabled",
        ),
        (
            {"tax.wht_on_dividends_enabled": True, "tax.wht_on_dividends": 0.10},
            "wht_on_dividends_rate",
        ),
        (
            {"Financing_Terms.bridge_period_treatment": "equity_cfads_match"},
            "bridge_period_treatment",
        ),
        ({"project.life_years": 12}, "operating_years"),
        ({"project.cod_year": 2028}, "cod_year"),
    ):
        trial_ov = _evaluate(unshielded_cfg, ov)
        # Note: test_base_scenario starts with project.cod_year unset; pin cod_year on base for cod_year check.
        base_for_check = unshielded_cfg
        base_eval_for_check = unshielded_base
        held_for_check = held_unsh
        if "project.cod_year" in ov:
            base_for_check = copy.deepcopy(unshielded_cfg)
            base_for_check["project"]["cod_year"] = 2027
            base_eval_for_check = _evaluate(base_for_check)
            held_for_check = freeze_held_model_financing(
                base_config=base_for_check, base_evaluation=base_eval_for_check
            )
            trial_ov = _evaluate(base_for_check, ov)
        with pytest.raises(ValueError, match=expected_msg):
            evaluate_held_equity_trial(
                base_config=base_for_check,
                held_financing=held_for_check,
                trial=BoundModelEvaluation("drift", ov, trial_ov),
            )


def test_base_schedule_debt_and_equity_integrity_rejections() -> None:
    """Cover scalar, vector, calendar, refinance, funding, and reconciliation failure modes."""
    lender_cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    lender_base = _evaluate(lender_cfg)
    simple_cfg = _simple_amortizing_config()
    simple_base = _evaluate(simple_cfg)
    held_simple = freeze_held_model_financing(
        base_config=simple_cfg, base_evaluation=simple_base
    )

    # BoundModelEvaluation and API type guards.
    any_bad: Any = "invalid"
    with pytest.raises(ValueError, match="overrides must be a mapping"):
        BoundModelEvaluation("x", any_bad, simple_base)
    with pytest.raises(ValueError, match="full_result must be a mapping"):
        BoundModelEvaluation("x", None, any_bad)
    with pytest.raises(ValueError, match=">= 0"):
        BoundModelEvaluation("x", None, simple_base, index=-1)
    with pytest.raises(ValueError, match="got boolean"):
        BoundModelEvaluation("x", None, simple_base, index=True)
    any_float: Any = 1.5
    with pytest.raises(ValueError, match="whole integer"):
        BoundModelEvaluation("x", None, simple_base, index=any_float)
    any_neg_float: Any = -1.0
    with pytest.raises(ValueError, match=">= 0"):
        BoundModelEvaluation("x", None, simple_base, index=any_neg_float)
    with pytest.raises(ValueError, match="must be an integer"):
        BoundModelEvaluation("x", None, simple_base, index=any_bad)

    with pytest.raises(ValueError, match="base_config must be a mapping"):
        freeze_held_model_financing(base_config=any_bad, base_evaluation=simple_base)
    with pytest.raises(ValueError, match="base_evaluation must be a mapping"):
        freeze_held_model_financing(base_config=simple_cfg, base_evaluation=any_bad)
    with pytest.raises(ValueError, match="base_config must be a mapping"):
        evaluate_held_equity_trial(
            base_config=any_bad,
            held_financing=held_simple,
            trial=BoundModelEvaluation("t", None, simple_base),
        )
    with pytest.raises(ValueError, match="HeldFinancingSchedule"):
        evaluate_held_equity_trial(
            base_config=simple_cfg,
            held_financing=any_bad,
            trial=BoundModelEvaluation("t", None, simple_base),
        )
    with pytest.raises(ValueError, match="BoundModelEvaluation"):
        evaluate_held_equity_trial(
            base_config=simple_cfg,
            held_financing=held_simple,
            trial=any_bad,
        )
    with pytest.raises(ValueError, match="cohort position"):
        evaluate_held_equity_trial(
            base_config=simple_cfg,
            held_financing=held_simple,
            trial=BoundModelEvaluation("t", None, simple_base, index=3),
            index=0,
        )
    with pytest.raises(ValueError, match="must be a BoundModelEvaluation"):
        evaluate_held_equity_cohort(
            base_config=simple_cfg,
            base_evaluation=simple_base,
            evaluations=[any_bad],
        )
    with pytest.raises(ValueError, match="non-empty sequence of identifiers"):
        evaluate_held_equity_cohort(
            base_config=simple_cfg,
            base_evaluation=simple_base,
            evaluations=[BoundModelEvaluation("t", None, simple_base)],
            expected_trial_identities="",
        )
    with pytest.raises(ValueError, match="non-empty stripped strings"):
        evaluate_held_equity_cohort(
            base_config=simple_cfg,
            base_evaluation=simple_base,
            evaluations=[BoundModelEvaluation("t", None, simple_base)],
            expected_trial_identities=["  t "],
        )
    with pytest.raises(ValueError, match="duplicate entries"):
        evaluate_held_equity_cohort(
            base_config=simple_cfg,
            base_evaluation=simple_base,
            evaluations=[BoundModelEvaluation("t", None, simple_base)],
            expected_trial_identities=["t", "t"],
        )

    # Calendar, vector, scalar, and debt_result structural rejections.
    def _mutated_base(mutator: Any) -> dict[str, Any]:
        clone = copy.deepcopy(simple_base)
        mutator(clone)
        return clone

    # Overflow / infinite / negative / non-sequence / length-mismatch debt & funding values.
    with pytest.raises(ValueError, match="overflows float"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("debt_total", 10**400)
            ),
        )
    with pytest.raises(ValueError, match="non-negative"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("total_idc", -1.0)
            ),
        )
    with pytest.raises(ValueError):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("debt_service_total", "bad")
            ),
        )
    with pytest.raises(ValueError):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("interest_total", [0.0])
            ),
        )

    # Unsupported / tampered calendar fields.
    with pytest.raises(ValueError, match="missing debt_result mapping"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(lambda c: c.__setitem__("debt_result", None)),
        )
    with pytest.raises(ValueError, match="quarterly_sculpting payload"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("quarterly_sculpting", {})
            ),
        )
    with pytest.raises(ValueError, match="missing non-empty annual_rows"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(lambda c: c.__setitem__("annual_rows", [])),
        )
    with pytest.raises(ValueError, match="must be a mapping"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["annual_rows"].__setitem__(0, "bad")
            ),
        )
    with pytest.raises(ValueError, match="must be positive"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["annual_rows"][0].__setitem__("fx_rate", 0.0)
            ),
        )
    with pytest.raises(ValueError, match="unsupported bridge_period_treatment"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["annual_rows"][0].__setitem__(
                    "bridge_period_treatment", "unknown"
                )
            ),
        )
    with pytest.raises(ValueError, match="inconsistent bridge_period_treatment"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["annual_rows"][1].__setitem__(
                    "bridge_period_treatment", "equity_cfads_match"
                )
            ),
        )
    with pytest.raises(ValueError, match="bridge_debt_period"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"].__setitem__("bridge_debt_period", 0),
            ),
        )

    cod_day_ov = {"project.cod_day": 15}
    cod_day_eval = _evaluate(lender_cfg, cod_day_ov)
    with pytest.raises(ValueError, match="non-first-of-month"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_overrides=cod_day_ov,
            base_evaluation=cod_day_eval,
        )

    # Base debt/funding/refinance consistency & cash rejections.
    with pytest.raises(ValueError, match="principal_by_tranche"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"]["principal_by_tranche"].__setitem__(
                    "usd", 1.0
                )
            ),
        )
    with pytest.raises(ValueError, match="balloon treatment"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("balloon_treatment", "unknown")
            ),
        )
    with pytest.raises(ValueError, match="balloon residual"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("balloon_residual", 100.0)
            ),
        )
    with pytest.raises(ValueError, match="deferred senior fee residual"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__(
                    "senior_fee_deferred_residual", 50.0
                )
            ),
        )
    with pytest.raises(ValueError):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("senior_fee_deferred_usd", [])
            ),
        )
    with pytest.raises(ValueError):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"]["balloon_interest"].__setitem__(2, 1000.0)
            ),
        )
    with pytest.raises(ValueError, match="debt_total must be positive"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("debt_total", 0.0)
            ),
        )
    with pytest.raises(ValueError, match="funding must be a mapping"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("funding", "bad")
            ),
        )
    with pytest.raises(ValueError, match="fund_at_close is False"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"]["funding"].__setitem__(
                    "initial_dsra_usd", 500.0
                )
            ),
        )
    with pytest.raises(ValueError, match="sources_and_uses must be a mapping"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"]["funding"].__setitem__(
                    "sources_and_uses", "bad"
                ),
            ),
        )
    with pytest.raises(ValueError, match="uses_total_usd"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"]["funding"]["sources_and_uses"].__setitem__(
                    "uses_total_usd", 1.0
                ),
            ),
        )

    # Refinance disclosure checks on lendercase.
    with pytest.raises(ValueError, match="missing refinance disclosure mapping"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base, lambda c: c["debt_result"].__setitem__("refinance", None)
            ),
        )
    with pytest.raises(ValueError, match="missing coverage_by_period"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"]["refinance"].__setitem__(
                    "coverage_by_period", None
                ),
            ),
        )
    with pytest.raises(ValueError, match="invalid refinance coverage_by_period entry"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"]["refinance"].__setitem__(
                    "coverage_by_period", ["bad"]
                ),
            ),
        )
    with pytest.raises(ValueError, match="duplicate refinance coverage period"):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"]["refinance"]["coverage_by_period"].append(
                    copy.deepcopy(
                        c["debt_result"]["refinance"]["coverage_by_period"][0]
                    )
                ),
            ),
        )
    with pytest.raises(
        ValueError, match="does not cover all refinanced balloon periods"
    ):
        freeze_held_model_financing(
            base_config=lender_cfg,
            base_evaluation=_mutated_base_from(
                lender_base,
                lambda c: c["debt_result"]["refinance"].__setitem__(
                    "coverage_by_period", []
                ),
            ),
        )

    # Equity distribution validation & base reconciliation rejections.
    with pytest.raises(ValueError, match="missing equity_distribution mapping"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c.__setitem__("equity_distribution", None)
            ),
        )
    with pytest.raises(ValueError, match="success=True and status='computed'"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"].__setitem__("status", "disabled")
            ),
        )
    with pytest.raises(ValueError, match="missing equity_summary or metadata"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"].__setitem__("equity_summary", None)
            ),
        )
    with pytest.raises(ValueError, match="non-empty annual_distributions"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"].__setitem__(
                    "annual_distributions", []
                )
            ),
        )
    with pytest.raises(ValueError, match="missing equity_cashflows_usd"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"].__setitem__(
                    "equity_cashflows_usd", None
                )
            ),
        )
    with pytest.raises(ValueError, match="disagrees with expected"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"]["equity_cashflows_usd"].append(0.0)
            ),
        )
    with pytest.raises(ValueError, match="equity_investment_usd must be positive"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"]["equity_summary"].__setitem__(
                    "equity_investment_usd", 0.0
                )
            ),
        )
    with pytest.raises(ValueError, match="base equity_investment_usd"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"]["equity_summary"].__setitem__(
                    "equity_investment_usd", 1.0
                )
            ),
        )
    with pytest.raises(ValueError, match="base equity_irr"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"]["equity_summary"].__setitem__(
                    "equity_irr", 0.99
                )
            ),
        )
    with pytest.raises(ValueError, match="base equity_npv"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"]["equity_summary"].__setitem__(
                    "equity_npv", 1.0
                )
            ),
        )
    with pytest.raises(ValueError, match="debt_result.min_dscr"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["debt_result"].__setitem__("min_dscr", 9.9)
            ),
        )
    with pytest.raises(ValueError, match="toy fallback"):
        freeze_held_model_financing(
            base_config=simple_cfg,
            base_evaluation=_mutated_base(
                lambda c: c["equity_distribution"].__setitem__("_toy_fallback", True)
            ),
        )


def _mutated_base_from(payload: dict[str, Any], mutator: Any) -> dict[str, Any]:
    clone = copy.deepcopy(payload)
    mutator(clone)
    return clone
