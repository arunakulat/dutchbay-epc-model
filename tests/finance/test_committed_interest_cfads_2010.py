"""Closed-form tax/TLCF and real-engine parity tests for #2010."""

from __future__ import annotations

from typing import Any, cast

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
