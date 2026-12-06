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

    # 2. Flipping wacc.drives_discount_rate=False drops active hurdle from 0.12 to 0.10 -> rejected.
    lender_base = _evaluate(lender_cfg)
    held_lender = freeze_held_model_financing(
        base_config=lender_cfg, base_evaluation=lender_base
    )
    ov_nodrive = {"wacc.drives_discount_rate": False}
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
