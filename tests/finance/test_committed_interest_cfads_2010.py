"""Closed-form tax/TLCF and real-engine parity tests for #2010."""

from __future__ import annotations

from typing import Any

import pytest

from finance.cashflow_v14 import (
    CovenantInterestInput,
    build_covenant_cfads_on_interest,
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
        [CovenantInterestInput(1, 0, 0)],
        [CovenantInterestInput(1, 0, 0), CovenantInterestInput(1, 0, 0)],
        [CovenantInterestInput(1, float("nan"), 0), CovenantInterestInput(2, 0, 0)],
        [CovenantInterestInput(1, 0, True), CovenantInterestInput(2, 0, 0)],
    ],
)
def test_missing_duplicate_and_nonfinite_interest_refused(
    interest: list[CovenantInterestInput],
) -> None:
    with pytest.raises(ValueError):
        build_covenant_cfads_on_interest(_synthetic(), interest)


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


def test_p90_interest_translation_uses_explicit_paid_and_accrued_basis() -> None:
    from analytics.finance import p90_recomputed_downside as p90

    rows = [
        {
            "year": 1,
            "interest_usd": 10,
            "fx_rate": 300,
            "balloon_interest_accrued_usd": 4,
            "balloon_interest_paid_usd": 2,
        }
    ]
    assert p90._interest_lkr(rows, "paid") == [3600]
    assert p90._interest_lkr(rows, "accrued") == [4200]
    assert p90._interest_lkr(rows, "none") == [3000]
    with pytest.raises(ValueError, match="unsupported"):
        p90._interest_lkr(rows, "unknown")
    for field in ("interest_usd", "fx_rate", "balloon_interest_paid_usd"):
        bad = dict(rows[0])
        del bad[field]
        with pytest.raises(ValueError, match="missing or invalid"):
            p90._interest_lkr([bad], "paid")
    with pytest.raises(ValueError, match="identity"):
        p90._interest_lkr([{**rows[0], "year": 2}], "paid")
    with pytest.raises(ValueError, match="positive"):
        p90._interest_lkr([{**rows[0], "fx_rate": 0}], "paid")


def test_p90_rebuild_delegates_to_canonical_tax_and_wht() -> None:
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.finance import p90_recomputed_downside as p90

    cfg = _synthetic()
    cfg["tax"]["balloon_interest_tax_basis"] = "accrued"
    source = [
        {
            "year": y,
            "fx_rate": 300,
            "interest_usd": 10,
            "balloon_interest_accrued_usd": 4,
            "balloon_interest_paid_usd": 2,
        }
        for y in range(1, 6)
    ]
    canonical = build_covenant_cfads_on_interest(
        evaluated_scenario_config(cfg),
        [CovenantInterestInput(y, 4200, 3600) for y in range(1, 6)],
    )
    assert p90._covenant_cfads_on_interest(cfg, source) == [
        r.covenant_cfads_usd for r in canonical
    ]
    assert canonical[0].wht_on_interest_lkr == pytest.approx(360)
    with pytest.raises(ValueError, match="differs from evaluated FX"):
        p90._covenant_cfads_on_interest(cfg, [{**r, "fx_rate": 350} for r in source])
