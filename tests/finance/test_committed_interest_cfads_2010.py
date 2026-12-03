"""Closed-form tax/TLCF and real-engine parity tests for #2010."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import pytest

from finance.cashflow_v14 import (
    CovenantInterestInput,
    build_covenant_cfads_on_interest,
    covenant_interest_from_model_schedule,
    covenant_interest_from_native_schedule,
    reconstruct_covenant_cfads,
)


def _synthetic() -> dict[str, Any]:
    return {
        "project": {
            "name": "synthetic interest oracle",
            "capacity_mw": 1.0,
            "capacity_factor": 0.5,
            "degradation": 0.0,
            "life_years": 5,
            "grid_loss_pct": 0.0,
            "jurisdiction": "Sri Lanka",
        },
        "tariff": {"lkr_per_kwh": 0.02, "tariff_type": "fixed"},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.0},
        "capex": {"usd_total": 200.0},
        "opex": {"usd_per_year": 100.0, "escalation_pct": 0.0},
        "tax": {
            "corporate_tax_rate": 0.3,
            "depreciation_method": "straight_line",
            "depreciation_start_year": 1,
            "depreciation_years": 2,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.0,
            "loss_carryforward_years": 6,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 0,
            "wht_on_interest_to_nonresidents": 0.1,
            "wht_on_interest_enabled": True,
            "wht_gross_up": False,
            "interest_deductibility": True,
        },
        "statutory": {
            "success_fee_pct": 0.0,
            "env_surcharge_pct": 0.0,
            "social_services_levy_pct": 0.0,
        },
        "risk_adjustment": {"cfads_haircut_pct": 0.0},
        "timeline": {"construction_years": 0, "ops_years": 5},
    }


def test_hand_calculated_two_year_loss_and_wht() -> None:
    # Each year: revenue 87,600; opex 30,000; EBITDA 57,600;
    # depreciation 30,000; taxable before interest 27,600.
    # Interest 37,600 in y1 creates a loss of 10,000.
    # y2 27,600-7,600-10,000 = 10,000 taxable => 3,000 tax.
    cfg = _synthetic()
    rows = build_covenant_cfads_on_interest(
        cfg,
        [
            CovenantInterestInput(2, 7600, 5000),
            CovenantInterestInput(1, 37600, 20000),
            *(CovenantInterestInput(y, 0, 0) for y in range(3, 6)),
        ],
    )
    assert [r.tax_lkr for r in rows[:2]] == pytest.approx([0, 3000])
    assert [r.carried_forward_losses_lkr for r in rows[:2]] == pytest.approx([10000, 0])
    assert [r.covenant_cfads_usd for r in rows[:2]] == pytest.approx(
        [57600 / 300, 54600 / 300]
    )
    assert [r.wht_on_interest_lkr for r in rows[:2]] == pytest.approx([2000, 500])
    cfg["tax"]["interest_deductibility"] = False
    off = build_covenant_cfads_on_interest(
        cfg,
        [
            CovenantInterestInput(1, 37600, 20000),
            CovenantInterestInput(2, 7600, 5000),
            *(CovenantInterestInput(y, 0, 0) for y in range(3, 6)),
        ],
    )
    assert [r.tax_lkr for r in off[:2]] == pytest.approx([8280, 8280])


@pytest.mark.parametrize(
    "interest",
    [
        [],
        ["not-an-input"],
        [CovenantInterestInput(1, 0, 0)],
        [
            CovenantInterestInput(0, 0, 0),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
        [
            CovenantInterestInput(cast(Any, 1.5), 0, 0),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
        [CovenantInterestInput(1, 0, 0), CovenantInterestInput(1, 0, 0)],
        [
            CovenantInterestInput(1, 0, 0),
            CovenantInterestInput(2, 0, 0),
            CovenantInterestInput(3, 0, 0),
            CovenantInterestInput(4, 0, 0),
            CovenantInterestInput(6, 0, 0),
        ],
        [CovenantInterestInput(y, 0, 0) for y in range(1, 7)],
        [
            CovenantInterestInput(1, float("nan"), 0),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
        [
            CovenantInterestInput(1, float("inf"), 0),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
        [
            CovenantInterestInput(1, -1.0, 0),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
        [
            CovenantInterestInput(1, 0, -1.0),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
        [
            CovenantInterestInput(1, 0, True),
            *(CovenantInterestInput(y, 0, 0) for y in range(2, 6)),
        ],
    ],
)
def test_missing_duplicate_and_nonfinite_interest_refused(
    interest: list[Any],
) -> None:
    with pytest.raises(ValueError):
        build_covenant_cfads_on_interest(_synthetic(), interest)
    with pytest.raises(ValueError, match="invalid evaluated configuration"):
        build_covenant_cfads_on_interest([], [CovenantInterestInput(1, 0, 0)])  # type: ignore[arg-type]


@pytest.mark.parametrize("quarterly", [False, True])
def test_real_engine_own_interest_parity_and_reconstruction(quarterly: bool) -> None:
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from analytics.scenario_loader import load_scenario_config

    cfg = dict(load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml"))
    if quarterly:
        cfg["cashflow"] = {
            **dict(cfg.get("cashflow") or {}),
            "monthly": {
                "cod_month": 7,
                "energy_shape": [
                    0.06,
                    0.05,
                    0.05,
                    0.05,
                    0.10,
                    0.12,
                    0.13,
                    0.12,
                    0.10,
                    0.08,
                    0.07,
                    0.07,
                ],
                "quarterly_sculpting": {"enabled": True},
            },
        }
    result = run_v14_pipeline(config=cfg)
    annual = result["annual_rows"]
    debt = result["debt_result"]
    evaluated = evaluated_scenario_config(cfg)
    same = [
        CovenantInterestInput(
            i,
            (r["interest_usd"] + r["balloon_interest_paid_usd"]) * r["fx_rate"],
            (r["interest_usd"] + r["balloon_interest_paid_usd"]) * r["fx_rate"],
        )
        for i, r in enumerate(annual, start=1)
    ]
    own = reconstruct_covenant_cfads(evaluated, annual, debt, same)
    assert [r.covenant_cfads_usd for r in own] == pytest.approx(
        [r["cfads_usd"] for r in debt["annual_row_debt_period_map"]], abs=1e-6
    )
    no_interest = [CovenantInterestInput(i, 0, 0) for i in range(1, len(annual) + 1)]
    changed = reconstruct_covenant_cfads(evaluated, annual, debt, no_interest)
    assert sum(r.tax_lkr for r in changed) >= sum(r.tax_lkr for r in own)
    assert any(
        abs(a.covenant_cfads_usd - b.covenant_cfads_usd) > 1e-6
        for a, b in zip(own, changed, strict=True)
    )
    broken = {
        **debt,
        "annual_row_debt_period_map": debt["annual_row_debt_period_map"][:-1],
    }
    with pytest.raises(ValueError, match="incomplete"):
        reconstruct_covenant_cfads(evaluated, annual, broken, same)
    broken = {
        **debt,
        "annual_row_debt_period_map": [
            {**m, "cfads_usd": m["cfads_usd"] + 1}
            for m in debt["annual_row_debt_period_map"]
        ],
    }
    with pytest.raises(ValueError, match="parity failed"):
        reconstruct_covenant_cfads(evaluated, annual, broken, same)


def test_loss_expiry_and_holiday_preservation() -> None:
    cfg = _synthetic()
    cfg["tax"]["loss_carryforward_years"] = 1
    cfg["tax"]["pack_overrides"] = {
        "loss_carryforward_years": "synthetic expiry oracle; not a statutory assumption"
    }
    inputs = [
        CovenantInterestInput(1, 37600, 0),
        CovenantInterestInput(2, 27600, 0),
        *(CovenantInterestInput(y, 0, 0) for y in range(3, 6)),
    ]
    expired = build_covenant_cfads_on_interest(cfg, inputs)
    assert expired[0].carried_forward_losses_lkr == pytest.approx(10000)
    assert expired[1].carried_forward_losses_lkr == pytest.approx(10000)
    assert expired[2].carried_forward_losses_lkr == 0
    assert expired[2].tax_lkr == pytest.approx(57600 * 0.3)
    cfg["tax"].update(
        loss_carryforward_years=6, tax_holiday_start_year=2, tax_holiday_years=1
    )
    inputs[1] = CovenantInterestInput(2, 0, 0)
    holiday = build_covenant_cfads_on_interest(cfg, inputs)
    assert holiday[1].tax_lkr == 0
    assert holiday[1].carried_forward_losses_lkr == pytest.approx(10000)
    assert holiday[2].tax_lkr == pytest.approx((57600 - 10000) * 0.3)


def _synthetic_reconstruct_fixture(
    basis: str = "paid", *, uppercase_tax: bool = False
) -> tuple[
    dict[str, Any], list[dict[str, Any]], dict[str, Any], list[CovenantInterestInput]
]:
    cfg = _synthetic()
    cfg["tax"]["balloon_interest_tax_basis"] = basis
    if uppercase_tax:
        cfg["Tax"] = cfg.pop("tax")
    # Asymmetric scheduled + accrued + paid balloon USD interest across years 1..5
    sched_usd = [50.0, 20.0, 0.0, 0.0, 0.0]
    paid_b_usd = [10.0, 0.0, 0.0, 0.0, 0.0]
    accr_b_usd = [75.0, 5.0, 0.0, 0.0, 0.0]
    fx = 300.0
    own_inputs = []
    for y in range(1, 6):
        extra = (
            paid_b_usd[y - 1]
            if basis == "paid"
            else accr_b_usd[y - 1] if basis == "accrued" else 0.0
        )
        own_inputs.append(
            CovenantInterestInput(
                y,
                (sched_usd[y - 1] + extra) * fx,
                (sched_usd[y - 1] + paid_b_usd[y - 1]) * fx,
            )
        )
    expected = build_covenant_cfads_on_interest(cfg, own_inputs)
    annual_rows = [
        {
            "year": y,
            "fx_rate": fx,
            "interest_usd": sched_usd[y - 1],
            "balloon_interest_paid_usd": paid_b_usd[y - 1],
            "balloon_interest_accrued_usd": accr_b_usd[y - 1],
        }
        for y in range(1, 6)
    ]
    debt_result = {
        "construction_periods": 0,
        "bridge_debt_period": None,
        "first_operating_period": 0,
        "timeline_periods": 5,
        "annual_row_debt_period_map": [
            {
                "annual_row_index": i,
                "year": i + 1,
                "debt_period": i,
                "cfads_usd": expected[i].covenant_cfads_usd,
            }
            for i in range(5)
        ],
    }
    committed = [
        CovenantInterestInput(1, 37600.0, 20000.0),
        CovenantInterestInput(2, 7600.0, 5000.0),
        *(CovenantInterestInput(y, 0.0, 0.0) for y in range(3, 6)),
    ]
    return cfg, annual_rows, debt_result, committed


@pytest.mark.parametrize(
    ("basis", "uppercase_tax"),
    [
        ("paid", False),
        ("accrued", False),
        ("accrued", True),
        ("none", False),
        ("none", True),
    ],
)
def test_reconstruct_balloon_tax_basis_and_case_insensitive_tax_section(
    basis: str, uppercase_tax: bool
) -> None:
    cfg, annual_rows, debt_result, committed = _synthetic_reconstruct_fixture(
        basis, uppercase_tax=uppercase_tax
    )
    rebuilt = reconstruct_covenant_cfads(cfg, annual_rows, debt_result, committed)
    assert [r.tax_lkr for r in rebuilt[:2]] == pytest.approx([0.0, 3000.0])
    assert [r.wht_on_interest_lkr for r in rebuilt[:2]] == pytest.approx(
        [2000.0, 500.0]
    )
    assert [r.covenant_cfads_usd for r in rebuilt[:2]] == pytest.approx(
        [57600.0 / 300.0, 54600.0 / 300.0]
    )
    # Changing declared basis must fail parity loudly when balloon accrued != paid
    other_basis = "paid" if basis != "paid" else "accrued"
    mutated = dict(cfg)
    tax_key = "Tax" if uppercase_tax else "tax"
    mutated[tax_key] = {**cfg[tax_key], "balloon_interest_tax_basis": other_basis}
    with pytest.raises(ValueError, match="parity failed"):
        reconstruct_covenant_cfads(mutated, annual_rows, debt_result, committed)


def test_reconstruct_non_quarterly_tax_paying_sculpted_parity() -> None:
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from analytics.scenario_loader import load_scenario_config

    cfg = dict(load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml"))
    cfg["tax"] = {
        **dict(cfg.get("tax") or {}),
        "corporate_tax_rate": 0.40,
        "depreciation_method": "straight_line",
        "depreciation_years": 20,
        "tax_holiday_years": 0,
        "pack_overrides": {
            "corporate_tax_rate": "non-quarterly fixed-point parity test",
        },
    }
    cfg["Financing_Terms"] = {
        **dict(cfg.get("Financing_Terms") or {}),
        "interest_only_years": 0,
        "amortization_style": "auto",
        "target_dscr": 1.25,
    }
    result = run_v14_pipeline(config=cfg)
    annual = result["annual_rows"]
    debt = result["debt_result"]
    evaluated = evaluated_scenario_config(cfg)
    same = [
        CovenantInterestInput(
            i,
            (r["interest_usd"] + r["balloon_interest_paid_usd"]) * r["fx_rate"],
            (r["interest_usd"] + r["balloon_interest_paid_usd"]) * r["fx_rate"],
        )
        for i, r in enumerate(annual, start=1)
    ]
    rebuilt = reconstruct_covenant_cfads(evaluated, annual, debt, same)
    assert [r.covenant_cfads_usd for r in rebuilt] == pytest.approx(
        [m["cfads_usd"] for m in debt["annual_row_debt_period_map"]], abs=0.01
    )
    tampered = {
        **debt,
        "annual_row_debt_period_map": [
            {**m, "cfads_usd": m["cfads_usd"] + 0.05}
            for m in debt["annual_row_debt_period_map"]
        ],
    }
    with pytest.raises(ValueError, match="parity failed"):
        reconstruct_covenant_cfads(evaluated, annual, tampered, same)
    # Explicit tighter tolerance works when valid and rejects invalid tolerance
    with pytest.raises(ValueError, match="parity tolerance"):
        reconstruct_covenant_cfads(evaluated, annual, debt, same, parity_tol_usd=0.0)
    with pytest.raises(ValueError, match="parity tolerance"):
        reconstruct_covenant_cfads(evaluated, annual, debt, same, parity_tol_usd=True)


def test_reconstruct_negative_controls_tax_taxonomy_and_alignment() -> None:
    cfg, annual_rows, debt_result, committed = _synthetic_reconstruct_fixture("paid")

    # Non-mapping top-level arguments and empty/string annual rows
    with pytest.raises(ValueError, match="invalid evaluated configuration"):
        reconstruct_covenant_cfads([], annual_rows, debt_result, committed)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid own debt result"):
        reconstruct_covenant_cfads(cfg, annual_rows, [], committed)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="missing own annual rows"):
        reconstruct_covenant_cfads(cfg, [], debt_result, committed)
    with pytest.raises(ValueError, match="missing own annual rows"):
        reconstruct_covenant_cfads(cfg, "bad", debt_result, committed)  # type: ignore[arg-type]

    # Falsy non-mapping tax values must NOT silently coerce to {}
    bad_taxes: tuple[Any, ...] = ([], False, "", 0)
    for bad_tax in bad_taxes:
        with pytest.raises(ValueError, match="invalid tax configuration"):
            reconstruct_covenant_cfads(
                {**cfg, "tax": bad_tax}, annual_rows, debt_result, committed
            )
    with pytest.raises(ValueError, match="conflicting tax configuration keys"):
        reconstruct_covenant_cfads(
            {**cfg, "Tax": dict(cfg["tax"])}, annual_rows, debt_result, committed
        )

    # Unsupported / non-string balloon_interest_tax_basis
    for bad_basis in ("bogus", 123, True):
        bad_cfg = {
            **cfg,
            "tax": {**cfg["tax"], "balloon_interest_tax_basis": bad_basis},
        }
        with pytest.raises(ValueError, match="unsupported balloon interest tax basis"):
            reconstruct_covenant_cfads(bad_cfg, annual_rows, debt_result, committed)

    # Own annual row identity, FX, and missing scheduled interest guards
    bad_rows = [dict(r) for r in annual_rows]
    bad_rows[0]["year"] = 2
    with pytest.raises(ValueError, match="invalid own annual row identity"):
        reconstruct_covenant_cfads(cfg, bad_rows, debt_result, committed)

    bad_rows = [dict(r) for r in annual_rows]
    bad_rows[0]["fx_rate"] = 0.0
    with pytest.raises(ValueError, match="own FX must be positive"):
        reconstruct_covenant_cfads(cfg, bad_rows, debt_result, committed)

    bad_rows = [dict(r) for r in annual_rows]
    bad_rows[0]["fx_rate"] = 305.0
    with pytest.raises(ValueError, match="own FX mismatch"):
        reconstruct_covenant_cfads(cfg, bad_rows, debt_result, committed)

    bad_rows = [dict(r) for r in annual_rows]
    del bad_rows[0]["interest_usd"]
    with pytest.raises(ValueError, match="scheduled interest"):
        reconstruct_covenant_cfads(cfg, bad_rows, debt_result, committed)

    # Construction / bridge / first_operating_period taxonomy guards (even under flat FX!)
    with pytest.raises(ValueError, match="construction periods mismatch"):
        reconstruct_covenant_cfads(
            cfg,
            annual_rows,
            {
                **debt_result,
                "construction_periods": 2,
                "bridge_debt_period": None,
                "first_operating_period": 2,
                "timeline_periods": 7,
                "annual_row_debt_period_map": [
                    {**m, "debt_period": m["debt_period"] + 2}
                    for m in debt_result["annual_row_debt_period_map"]
                ],
            },
            committed,
        )
    no_bridge_key = {k: v for k, v in debt_result.items() if k != "bridge_debt_period"}
    with pytest.raises(ValueError, match="missing bridge period"):
        reconstruct_covenant_cfads(cfg, annual_rows, no_bridge_key, committed)

    with pytest.raises(ValueError, match="invalid bridge period"):
        reconstruct_covenant_cfads(
            cfg,
            annual_rows,
            {
                **debt_result,
                "bridge_debt_period": 1,
                "first_operating_period": 1,
                "timeline_periods": 6,
            },
            committed,
        )
    with pytest.raises(ValueError, match="inconsistent first operating period"):
        reconstruct_covenant_cfads(
            cfg,
            annual_rows,
            {
                **debt_result,
                "bridge_debt_period": 0,
                "first_operating_period": 0,
                "timeline_periods": 6,
            },
            committed,
        )
    with pytest.raises(ValueError, match="duplicate or misaligned covenant row"):
        reconstruct_covenant_cfads(
            cfg,
            annual_rows,
            {
                **debt_result,
                "annual_row_debt_period_map": [
                    {**debt_result["annual_row_debt_period_map"][0], "debt_period": 9},
                    *debt_result["annual_row_debt_period_map"][1:],
                ],
            },
            committed,
        )
    with pytest.raises(ValueError, match="invalid debt timeline"):
        reconstruct_covenant_cfads(
            cfg,
            annual_rows,
            {**debt_result, "timeline_periods": 0},
            committed,
        )


def test_model_schedule_adapter_end_to_end_and_trial_fx_translation() -> None:
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from analytics.scenario_loader import load_scenario_config
    from finance.debt.committed_schedule import freeze_model_schedule

    cfg = dict(load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml"))
    result = run_v14_pipeline(config=cfg)
    annual = result["annual_rows"]
    debt = result["debt_result"]
    evaluated = evaluated_scenario_config(cfg)
    treatment = annual[0]["bridge_period_treatment"]
    schedule = freeze_model_schedule(debt, annual, bridge_treatment=treatment)

    base_inputs = covenant_interest_from_model_schedule(
        schedule, evaluated, annual, require_bridge_treatment=True
    )
    assert len(base_inputs) == len(annual)
    own = reconstruct_covenant_cfads(evaluated, annual, debt, base_inputs)
    assert [r.covenant_cfads_usd for r in own] == pytest.approx(
        [m["cfads_usd"] for m in debt["annual_row_debt_period_map"]], abs=1e-6
    )

    # Translate frozen model USD obligations at a +15% stressed operating FX curve.
    stressed_rows = [{**row, "fx_rate": float(row["fx_rate"]) * 1.15} for row in annual]
    stressed_inputs = covenant_interest_from_model_schedule(
        schedule, evaluated, stressed_rows, require_bridge_treatment=True
    )
    for base_in, stressed_in, row in zip(
        base_inputs, stressed_inputs, annual, strict=True
    ):
        expected_lkr = (
            (float(row["interest_usd"]) + float(row["balloon_interest_paid_usd"]))
            * float(row["fx_rate"])
            * 1.15
        )
        assert stressed_in.deductible_lkr == pytest.approx(expected_lkr, rel=1e-12)
        assert stressed_in.paid_lkr == pytest.approx(expected_lkr, rel=1e-12)
        assert stressed_in.deductible_lkr == pytest.approx(
            base_in.deductible_lkr * 1.15, rel=1e-12
        )


def _synthetic_model_schedule() -> Any:
    from finance.debt.committed_schedule import (
        ModelDebtPeriod,
        ModelFinancingSchedule,
        ModelTranchePeriod,
        OperatingObligation,
    )

    periods = tuple(
        ModelDebtPeriod(
            period=i,
            annual_row_index=i,
            operating_year=i + 1,
            kind="operating",
            tranches=(
                ModelTranchePeriod(
                    "USD",
                    50.0 if i == 0 else 20.0 if i == 1 else 0.0,
                    0.0,
                    50.0 if i == 0 else 20.0 if i == 1 else 0.0,
                ),
            ),
            scheduled_interest_usd=50.0 if i == 0 else 20.0 if i == 1 else 0.0,
            scheduled_service_usd=50.0 if i == 0 else 20.0 if i == 1 else 0.0,
            fee_paid_usd=0.0,
            fee_deferred_usd=None,
            balloon_payment_usd=10.0 if i == 0 else 0.0,
            balloon_interest_accrued_usd=75.0 if i == 0 else 5.0 if i == 1 else 0.0,
            balloon_interest_paid_usd=10.0 if i == 0 else 0.0,
        )
        for i in range(5)
    )
    obligations = tuple(
        OperatingObligation(
            annual_row_index=i,
            operating_year=i + 1,
            debt_period=i,
            scheduled_interest_usd=p.scheduled_interest_usd,
            scheduled_service_usd=p.scheduled_service_usd,
            covenant_service_usd=p.scheduled_service_usd,
            fee_paid_usd=0.0,
            fee_deferred_usd=None,
            balloon_payment_usd=p.balloon_payment_usd,
            balloon_interest_accrued_usd=p.balloon_interest_accrued_usd,
            balloon_interest_paid_usd=p.balloon_interest_paid_usd,
        )
        for i, p in enumerate(periods)
    )
    return ModelFinancingSchedule(
        periods=periods,
        operating_rows=obligations,
        bridge_treatment="historical_fold",
        balloon_treatment="cash_sweep",
    )


@pytest.mark.parametrize(
    ("basis", "uppercase_tax", "expected_deductible_y1", "expected_deductible_y2"),
    [
        ("paid", False, (50.0 + 10.0) * 320.0, (20.0 + 0.0) * 340.0),
        ("accrued", False, (50.0 + 75.0) * 320.0, (20.0 + 5.0) * 340.0),
        ("none", False, 50.0 * 320.0, 20.0 * 340.0),
        ("accrued", True, (50.0 + 75.0) * 320.0, (20.0 + 5.0) * 340.0),
    ],
)
def test_model_schedule_adapter_balloon_bases_and_case_insensitive_tax(
    basis: str,
    uppercase_tax: bool,
    expected_deductible_y1: float,
    expected_deductible_y2: float,
) -> None:
    cfg = _synthetic()
    cfg["tax"]["balloon_interest_tax_basis"] = basis
    if uppercase_tax:
        cfg["Tax"] = cfg.pop("tax")
    schedule = _synthetic_model_schedule()
    fx_rates = [320.0, 340.0, 350.0, 360.0, 370.0]
    rows = [
        {
            "year": y,
            "fx_rate": fx_rates[y - 1],
            "bridge_period_treatment": "historical_fold",
        }
        for y in range(1, 6)
    ]
    inputs = covenant_interest_from_model_schedule(
        schedule, cfg, rows, require_bridge_treatment=True
    )
    assert inputs[0].deductible_lkr == pytest.approx(expected_deductible_y1)
    assert inputs[1].deductible_lkr == pytest.approx(expected_deductible_y2)
    # Cash-paid interest (for WHT) always follows scheduled + paid balloon.
    assert inputs[0].paid_lkr == pytest.approx((50.0 + 10.0) * 320.0)
    assert inputs[1].paid_lkr == pytest.approx(20.0 * 340.0)
    rebuilt = build_covenant_cfads_on_interest(cfg, inputs)
    assert rebuilt[0].wht_on_interest_lkr == pytest.approx((50.0 + 10.0) * 320.0 * 0.1)


def test_model_schedule_adapter_negative_controls() -> None:
    from finance.debt.committed_schedule import ModelFinancingSchedule

    cfg = _synthetic()
    schedule = _synthetic_model_schedule()
    rows = [
        {"year": y, "fx_rate": 300.0, "bridge_period_treatment": "historical_fold"}
        for y in range(1, 6)
    ]

    with pytest.raises(ValueError, match="invalid committed model financing schedule"):
        covenant_interest_from_model_schedule(cast(Any, {}), cfg, rows)
    empty_sched = ModelFinancingSchedule((), (), "historical_fold", "cash_sweep")
    with pytest.raises(ValueError, match="no operating rows"):
        covenant_interest_from_model_schedule(empty_sched, cfg, rows)
    with pytest.raises(ValueError, match="invalid evaluated configuration"):
        covenant_interest_from_model_schedule(schedule, cast(Any, []), rows)
    with pytest.raises(ValueError, match="missing operating rows"):
        covenant_interest_from_model_schedule(schedule, cfg, [])
    with pytest.raises(ValueError, match="operating horizon differs"):
        covenant_interest_from_model_schedule(schedule, cfg, rows[:-1])
    with pytest.raises(ValueError, match="expected finite numeric value"):
        covenant_interest_from_model_schedule(
            schedule, cfg, [{**rows[0], "year": True}, *rows[1:]]
        )
    with pytest.raises(ValueError, match="operating row year differs"):
        covenant_interest_from_model_schedule(
            schedule, cfg, [{**rows[0], "year": 2}, *rows[1:]]
        )
    with pytest.raises(ValueError, match="bridge treatment differs"):
        covenant_interest_from_model_schedule(
            schedule,
            cfg,
            [{**rows[0], "bridge_period_treatment": "equity_cfads_match"}, *rows[1:]],
        )
    no_bridge = [{"year": y, "fx_rate": 300.0} for y in range(1, 6)]
    assert len(covenant_interest_from_model_schedule(schedule, cfg, no_bridge)) == 5
    with pytest.raises(ValueError, match="bridge treatment differs"):
        covenant_interest_from_model_schedule(
            schedule, cfg, no_bridge, require_bridge_treatment=True
        )
    with pytest.raises(ValueError, match="operating row FX must be positive"):
        covenant_interest_from_model_schedule(
            schedule, cfg, [{**rows[0], "fx_rate": 0.0}, *rows[1:]]
        )
    with pytest.raises(ValueError, match="conflicting tax"):
        covenant_interest_from_model_schedule(
            schedule, {**cfg, "Tax": dict(cfg["tax"])}, rows
        )
    with pytest.raises(ValueError, match="unsupported balloon interest tax basis"):
        covenant_interest_from_model_schedule(
            schedule,
            {**cfg, "tax": {**cfg["tax"], "balloon_interest_tax_basis": 123}},
            rows,
        )


def _synthetic_native_schedule(*, construction_interest: float = 0.0) -> Any:
    from finance.debt.committed_schedule import (
        NativeCalendarPeriod,
        NativeEventKey,
        NativeFinancingSchedule,
        NativePayment,
        NativeTranche,
    )

    periods = (
        NativeCalendarPeriod(0, date(2026, 1, 1), date(2026, 12, 31), None),
        NativeCalendarPeriod(1, date(2027, 1, 1), date(2027, 12, 31), 1),
        NativeCalendarPeriod(2, date(2028, 1, 1), date(2028, 12, 31), 2),
        NativeCalendarPeriod(3, date(2029, 1, 1), date(2029, 12, 31), 3),
        NativeCalendarPeriod(4, date(2030, 1, 1), date(2030, 12, 31), 4),
        NativeCalendarPeriod(5, date(2031, 1, 1), date(2031, 12, 31), 5),
    )
    tranches = (
        NativeTranche("LKR-T1", "LKR", "synthetic-ref-lkr"),
        NativeTranche("USD-T1", "USD", "synthetic-ref-usd"),
    )
    events = (
        NativeEventKey(0, date(2026, 6, 30), "LKR-T1"),
        NativeEventKey(1, date(2027, 6, 30), "LKR-T1"),
        NativeEventKey(1, date(2027, 6, 30), "USD-T1"),
        NativeEventKey(2, date(2028, 6, 30), "LKR-T1"),
        NativeEventKey(2, date(2028, 6, 30), "USD-T1"),
        NativeEventKey(3, date(2029, 6, 30), "LKR-T1"),
        NativeEventKey(4, date(2030, 6, 30), "LKR-T1"),
        NativeEventKey(5, date(2031, 6, 30), "LKR-T1"),
    )
    payments = (
        NativePayment(events[0], construction_interest, 0.0, 0.0, 0.0, 0.0, 0.0),
        NativePayment(events[1], 10000.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        NativePayment(events[2], 30.0, 0.0, 0.0, 20.0, 25.0, 10.0),
        NativePayment(events[3], 5000.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        NativePayment(events[4], 10.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        NativePayment(events[5], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        NativePayment(events[6], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        NativePayment(events[7], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    )
    return NativeFinancingSchedule(
        periods=periods,
        tranches=tranches,
        expected_events=events,
        payments=payments,
        calendar_source_reference="synthetic-calendar-ref",
    )


def test_native_schedule_adapter_changing_fx_and_end_to_end_reconstruction() -> None:
    schedule = _synthetic_native_schedule()
    fx_a = {date(2027, 6, 30): 300.0, date(2028, 6, 30): 320.0}
    fx_b = {date(2027, 6, 30): 400.0, date(2028, 6, 30): 360.0}

    # Paid basis under two FX paths: native LKR (10,000 / 5,000) stays fixed, USD scales.
    cfg_paid = _synthetic()
    cfg_paid["tax"]["balloon_interest_tax_basis"] = "paid"
    in_a = covenant_interest_from_native_schedule(schedule, cfg_paid, fx_by_date=fx_a)
    in_b = covenant_interest_from_native_schedule(schedule, cfg_paid, fx_by_date=fx_b)
    assert in_a[0].deductible_lkr == pytest.approx(10000.0 + (30.0 + 10.0) * 300.0)
    assert in_b[0].deductible_lkr == pytest.approx(10000.0 + (30.0 + 10.0) * 400.0)
    assert in_b[0].deductible_lkr - in_a[0].deductible_lkr == pytest.approx(
        (30.0 + 10.0) * (400.0 - 300.0)
    )
    assert in_a[1].deductible_lkr == pytest.approx(5000.0 + 10.0 * 320.0)
    assert in_b[1].deductible_lkr == pytest.approx(5000.0 + 10.0 * 360.0)

    # Accrued basis with uppercase Tax section: deductible uses accrued (25 USD), WHT uses paid (10 USD).
    cfg_accr = _synthetic()
    cfg_accr["tax"]["balloon_interest_tax_basis"] = "accrued"
    cfg_accr["Tax"] = cfg_accr.pop("tax")
    in_accr = covenant_interest_from_native_schedule(
        schedule, cfg_accr, fx_by_date=fx_b
    )
    assert in_accr[0].deductible_lkr == pytest.approx(10000.0 + (30.0 + 25.0) * 400.0)
    assert in_accr[0].paid_lkr == pytest.approx(10000.0 + (30.0 + 10.0) * 400.0)

    # Feed straight into reconstruct_covenant_cfads (verifies full #2009 -> #2010 handoff).
    cfg_rec, annual_rows, debt_result, _ = _synthetic_reconstruct_fixture(
        basis="accrued", uppercase_tax=True
    )
    rebuilt = reconstruct_covenant_cfads(cfg_rec, annual_rows, debt_result, in_accr)
    # Year 1: pretax 27,600 - deductible 32,000 = -4,400 loss; WHT = 10% of 26,000 = 2,600.
    assert rebuilt[0].tax_lkr == pytest.approx(0.0)
    assert rebuilt[0].carried_forward_losses_lkr == pytest.approx(4400.0)
    assert rebuilt[0].wht_on_interest_lkr == pytest.approx(2600.0)


def test_native_schedule_adapter_negative_controls() -> None:
    from finance.debt.committed_schedule import (
        NativeCalendarPeriod,
        NativeEventKey,
        NativeFinancingSchedule,
        NativePayment,
        NativeTranche,
    )

    cfg = _synthetic()
    fx = {date(2027, 6, 30): 300.0, date(2028, 6, 30): 320.0}

    with pytest.raises(ValueError, match="invalid native financing schedule"):
        covenant_interest_from_native_schedule(cast(Any, {}), cfg, fx_by_date=fx)
    with pytest.raises(ValueError, match="invalid evaluated configuration"):
        covenant_interest_from_native_schedule(
            _synthetic_native_schedule(), cast(Any, []), fx_by_date=fx
        )
    with pytest.raises(ValueError, match="invalid native FX mapping"):
        covenant_interest_from_native_schedule(
            _synthetic_native_schedule(), cfg, fx_by_date=cast(Any, [])
        )
    # Non-operating (construction/bridge) period carrying positive interest must fail closed.
    with pytest.raises(
        ValueError, match="non-operating native period carries positive interest"
    ):
        covenant_interest_from_native_schedule(
            _synthetic_native_schedule(construction_interest=500.0), cfg, fx_by_date=fx
        )
    # Missing dated FX for USD tranche fails closed.
    with pytest.raises(ValueError, match="native event FX"):
        covenant_interest_from_native_schedule(
            _synthetic_native_schedule(), cfg, fx_by_date={date(2027, 6, 30): 300.0}
        )
    # Schedule with zero operating periods fails closed.
    key = NativeEventKey(0, date(2026, 6, 30), "LKR-T1")
    only_construction = NativeFinancingSchedule(
        periods=(NativeCalendarPeriod(0, date(2026, 1, 1), date(2026, 12, 31), None),),
        tranches=(NativeTranche("LKR-T1", "LKR", "ref"),),
        expected_events=(key,),
        payments=(NativePayment(key, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),),
        calendar_source_reference="ref",
    )
    with pytest.raises(ValueError, match="no operating periods"):
        covenant_interest_from_native_schedule(only_construction, cfg, fx_by_date={})
