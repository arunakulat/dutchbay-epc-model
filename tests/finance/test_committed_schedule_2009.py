"""Independent hand-calculated schedule and failure-mode checks for #2009."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from finance.debt.committed_schedule import NativeAmount, freeze_model_schedule


def _fixture() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    debt = {
        "timeline_periods": 4,
        "construction_periods": 1,
        "tenor_years": 2,
        "bridge_debt_period": 1,
        "first_operating_period": 2,
        "annual_row_debt_period_map": [
            {"annual_row_index": 1, "year": 2, "debt_period": 3},
            {"annual_row_index": 0, "year": 1, "debt_period": 2},
        ],
        "debt_schedules": {
            "LKR": [(0, 0, 0), (3, 0, 3), (4, 6, 10)],
            "USD": [(0, 0, 0), (2, 0, 2), (1, 4, 5)],
            "DFI": [(0, 0, 0)] * 3,
        },
        "interest_total": [0, 5, 5, 0],
        "debt_service_total": [0, 5, 15, 0],
        "senior_fee_usd": [0, 0, 2, 1],
        "senior_fee_deferred_usd": [None, None, None, 2],
        "balloon_resolution": [0, 0, 0, 7],
        "balloon_interest": [0, 0, 0, 4],
        "balloon_interest_paid": [0, 0, 0, 3],
        "balloon_treatment": "cash_sweep",
    }
    rows = [
        {
            "year": 1.0,
            "interest_usd": 10,
            "debt_service_total": 20,
            "balloon_resolution": 0,
            "balloon_interest_accrued_usd": 0,
            "balloon_interest_paid_usd": 0,
        },
        {
            "year": 2.0,
            "interest_usd": 0,
            "debt_service_total": 0,
            "balloon_resolution": 7,
            "balloon_interest_accrued_usd": 4,
            "balloon_interest_paid_usd": 3,
        },
    ]
    return debt, rows


def test_frozen_relative_calendar_and_bridge_fold() -> None:
    debt, rows = _fixture()
    schedule = freeze_model_schedule(debt, rows, bridge_treatment="historical_fold")
    a, b = schedule.operating_rows
    assert a.scheduled_service_usd == a.covenant_service_usd == 20
    assert a.scheduled_interest_usd == 10
    assert a.interest_lkr(lkr_per_usd=300, balloon_basis="paid") == (3000, 3000)
    assert b.interest_lkr(lkr_per_usd=320, balloon_basis="accrued") == (1280, 960)
    assert b.interest_lkr(lkr_per_usd=320, balloon_basis="none") == (0, 960)
    assert b.fee_deferred_usd == 2
    assert b.balloon_payment_usd == 7
    assert schedule.amount_basis == "model_usd_equivalent_not_native"
    debt["interest_total"][2] = 99
    assert a.scheduled_interest_usd == 10
    with pytest.raises(FrozenInstanceError):
        a.scheduled_interest_usd = 99  # type: ignore[misc]


def test_capitalized_bridge_keeps_covenant_and_cash_distinct() -> None:
    debt, rows = _fixture()
    rows[0].update(interest_usd=5, debt_service_total=15)
    a = freeze_model_schedule(
        debt, rows, bridge_treatment="construction_capitalized"
    ).operating_rows[0]
    assert a.scheduled_interest_usd == 5
    assert a.scheduled_service_usd == 15
    assert a.covenant_service_usd == 20


def test_native_currency_is_explicit_and_not_reconverted() -> None:
    lkr = NativeAmount("LKR", 1000, "synthetic schedule")
    usd = NativeAmount("USD", 10, "synthetic schedule")
    assert lkr.value_lkr(300) + usd.value_lkr(300) == 4000
    assert lkr.value_lkr(350) + usd.value_lkr(350) == 4500
    with pytest.raises(ValueError):
        NativeAmount("USD", 10, "")
    with pytest.raises(ValueError):
        usd.value_lkr(float("nan"))


@pytest.mark.parametrize(
    "field,value",
    [
        ("interest_total", [0, 5, 5]),
        ("senior_fee_usd", [0, 0, 2, float("nan")]),
        ("debt_service_total", [0, 5, True, 0]),
        ("bridge_debt_period", 1.5),
        (
            "annual_row_debt_period_map",
            [{"annual_row_index": 0, "year": 1, "debt_period": 2}] * 2,
        ),
        ("balloon_interest_paid", [0, 0, 0, 5]),
        ("debt_service_total", [0, 5, 15, 1]),
        ("balloon_treatment", "legacy_ignore"),
    ],
)
def test_fails_closed_on_bad_period_contract(field: str, value: Any) -> None:
    debt, rows = _fixture()
    debt[field] = value
    with pytest.raises(ValueError):
        freeze_model_schedule(debt, rows, bridge_treatment="historical_fold")


def test_actual_tranche_and_row_amounts_must_reconcile() -> None:
    debt, rows = _fixture()
    debt["debt_schedules"]["USD"].pop()
    with pytest.raises(ValueError):
        freeze_model_schedule(debt, rows, bridge_treatment="historical_fold")
    debt, rows = _fixture()
    rows[0]["interest_usd"] = 0
    with pytest.raises(ValueError):
        freeze_model_schedule(debt, rows, bridge_treatment="historical_fold")


@pytest.mark.parametrize("quarterly", [False, True])
def test_actual_engine_schedule_matches_enriched_rows(quarterly: bool) -> None:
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
    debt = result["debt_result"]
    rows = result["annual_rows"]
    assert ("quarterly_sculpting" in debt) is quarterly
    schedule = freeze_model_schedule(
        debt, rows, bridge_treatment=rows[0]["bridge_period_treatment"]
    )
    assert len(schedule.operating_rows) == len(rows)
    assert len(schedule.periods) == debt["timeline_periods"]
    for row, obligation in zip(rows, schedule.operating_rows, strict=True):
        assert obligation.scheduled_interest_usd == pytest.approx(row["interest_usd"])
        assert obligation.scheduled_service_usd == pytest.approx(
            row["debt_service_total"]
        )
        paid = row["interest_usd"] + row["balloon_interest_paid_usd"]
        accrued = row["interest_usd"] + row["balloon_interest_accrued_usd"]
        assert obligation.interest_lkr(
            lkr_per_usd=row["fx_rate"], balloon_basis="accrued"
        ) == pytest.approx((accrued * row["fx_rate"], paid * row["fx_rate"]))
