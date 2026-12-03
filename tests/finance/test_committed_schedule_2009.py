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


def _native_fixture() -> Any:
    from datetime import date

    from finance.debt.committed_schedule import (
        NativeCalendarPeriod,
        NativeEventKey,
        NativeFinancingSchedule,
        NativePayment,
        NativeTranche,
    )

    d1, d2 = date(2030, 6, 30), date(2030, 12, 31)
    keys = (
        NativeEventKey(0, d1, "local"),
        NativeEventKey(0, d1, "foreign"),
        NativeEventKey(0, d2, "foreign"),
    )
    return NativeFinancingSchedule(
        periods=(NativeCalendarPeriod(0, date(2030, 1, 1), d2, 1),),
        tranches=(
            NativeTranche("local", "LKR", "synthetic local terms"),
            NativeTranche("foreign", "USD", "synthetic USD terms"),
        ),
        expected_events=keys,
        payments=(
            NativePayment(keys[2], 0, 0, 0, 3, 0, 3),
            NativePayment(keys[0], 1000, 2000, 50, 0, 0, 0),
            NativePayment(keys[1], 10, 20, 1, 0, 4, 0),
        ),
        calendar_source_reference="synthetic declared calendar",
    )


def test_dated_native_payment_values_and_accrual_vs_payment() -> None:
    from datetime import date

    schedule = _native_fixture()
    fx = {date(2030, 6, 30): 300, date(2030, 12, 31): 350}
    a = schedule.value_lkr(fx_by_date=fx, balloon_basis="accrued")[0]
    assert a.deductible_interest_lkr == 1000 + (10 + 4) * 300
    assert a.paid_interest_lkr == 1000 + 10 * 300 + 3 * 350
    assert a.scheduled_service_lkr == 3000 + 30 * 300
    assert a.senior_fee_paid_lkr == 50 + 300
    assert a.balloon_payment_lkr == 3 * 350
    b = schedule.value_lkr(fx_by_date=fx, balloon_basis="paid")[0]
    assert b.deductible_interest_lkr == a.paid_interest_lkr
    assert schedule.authority == "declared_native_schedule_not_authenticated"
    changed = schedule.value_lkr(
        fx_by_date={k: v + 100 for k, v in fx.items()}, balloon_basis="paid"
    )[0]
    assert changed.scheduled_service_lkr - a.scheduled_service_lkr == 3000


def test_native_schedule_rejects_incomplete_duplicate_or_invalid_dates() -> None:
    from dataclasses import replace
    from datetime import date

    schedule = _native_fixture()
    with pytest.raises(ValueError, match="exactly cover"):
        replace(schedule, payments=schedule.payments[:-1])
    with pytest.raises(ValueError, match="exactly cover"):
        replace(schedule, payments=schedule.payments + (schedule.payments[0],))
    key = replace(schedule.expected_events[0], event_date=date(2031, 1, 1))
    with pytest.raises(ValueError, match="outside"):
        replace(schedule, expected_events=(key,) + schedule.expected_events[1:])
    with pytest.raises(ValueError, match="native event FX"):
        schedule.value_lkr(fx_by_date={}, balloon_basis="paid")
    with pytest.raises(ValueError, match="accrued liability"):
        bad = replace(schedule.payments[-1], balloon_payment=6, balloon_interest_paid=6)
        replace(schedule, payments=schedule.payments[:-1] + (bad,))


def test_native_deferred_fee_snapshot_not_cash_or_sum() -> None:
    from dataclasses import replace
    from datetime import date

    from finance.debt.committed_schedule import NativeEventKey, NativePayment

    schedule = _native_fixture()
    end = date(2030, 12, 31)
    key = NativeEventKey(0, end, "local")
    payments = tuple(
        (
            replace(p, senior_fee_deferred_balance=2)
            if p.key.tranche_id == "foreign" and p.key.event_date == end
            else replace(p, senior_fee_deferred_balance=100)
        )
        for p in schedule.payments
    ) + (
        NativePayment(key, 0, 0, 0, 0, 0, 0, 50),
    )
    valued = replace(
        schedule, payments=payments, expected_events=schedule.expected_events + (key,)
    ).value_lkr(fx_by_date={date(2030, 6, 30): 300, end: 350}, balloon_basis="paid")[0]
    assert valued.senior_fee_deferred_balance_lkr == 50 + 2 * 350
    assert valued.scheduled_service_lkr == 12000
    assert valued.senior_fee_paid_lkr == 350
    unknown = schedule.value_lkr(
        fx_by_date={date(2030, 6, 30): 300, end: 350}, balloon_basis="paid"
    )[0]
    assert unknown.senior_fee_deferred_balance_lkr is None


def _source_fixture() -> Any:
    from dataclasses import replace
    from datetime import date

    from finance.debt.committed_schedule import NativeAgreementManifest

    schedule = _native_fixture()
    # The source declares a fully settled 3 USD balloon interest liability.
    # The original fixture intentionally leaves one USD outstanding.
    payments = tuple(
        replace(p, balloon_interest_accrued=3) if p.balloon_interest_accrued else p
        for p in schedule.payments
    )
    schedule = replace(schedule, payments=payments)
    terms = tuple(
        NativeAgreementManifest(
            tranche=tranche,
            source_sha256=("a" if tranche.currency == "LKR" else "b") * 64,
            maturity_date=date(2030, 6, 30),
            expected_payments=tuple(
                p for p in schedule.payments if p.key.tranche_id == tranche.tranche_id
            ),
            contingent_obligations="none_declared",
            deferred_fee_status="none_declared",
        )
        for tranche in schedule.tranches
    )
    kwargs = {
        "calendar_sha256": "c" * 64,
        "calendar_source_reference": schedule.calendar_source_reference,
        "expected_periods": schedule.periods,
        "agreements": terms,
    }
    return schedule, kwargs


def test_native_source_manifest_match_never_authenticates() -> None:
    from finance.debt.committed_schedule import reconcile_native_source_manifest

    schedule, kwargs = _source_fixture()
    receipt = reconcile_native_source_manifest(schedule, **kwargs)
    assert receipt.authority == "declared_source_manifest_match_not_authenticated"
    assert receipt.requires_external_admission
    assert receipt.schedule.authority == "declared_native_schedule_not_authenticated"
    assert receipt.calendar_sha256 == "c" * 64
    # Legitimate declared post-maturity balloon settlement stays outside service.
    from datetime import date

    valued = receipt.schedule.value_lkr(
        fx_by_date={date(2030, 6, 30): 300, date(2030, 12, 31): 350},
        balloon_basis="paid",
    )[0]
    assert valued.scheduled_service_lkr == 12000
    assert valued.balloon_payment_lkr == 1050


def test_native_source_manifest_rejects_unresolved_and_mismatch() -> None:
    from dataclasses import replace
    from datetime import date

    from finance.debt.committed_schedule import reconcile_native_source_manifest

    schedule, kwargs = _source_fixture()
    terms = kwargs["agreements"]
    for change, match in (
        ({"contingent_obligations": "unresolved"}, "contingent"),
        ({"deferred_fee_status": "unresolved"}, "deferred"),
        ({"maturity_date": date(2030, 6, 29)}, "after declared maturity"),
        (
            {
                "expected_payments": (
                    replace(terms[0].expected_payments[0], interest_paid=999),
                )
                + terms[0].expected_payments[1:]
            },
            "differ",
        ),
        ({"deferred_fee_status": "scheduled"}, "period closing"),
    ):
        with pytest.raises(ValueError, match=match):
            reconcile_native_source_manifest(
                schedule,
                **{**kwargs, "agreements": (replace(terms[0], **change),) + terms[1:]},
            )
    with pytest.raises(ValueError, match="every tranche"):
        reconcile_native_source_manifest(
            schedule, **{**kwargs, "agreements": terms[:1]}
        )
    with pytest.raises(ValueError, match="SHA-256"):
        reconcile_native_source_manifest(
            schedule, **{**kwargs, "calendar_sha256": "source text"}
        )
    with pytest.raises(ValueError, match="calendar differs"):
        reconcile_native_source_manifest(schedule, **{**kwargs, "expected_periods": ()})
    with pytest.raises(ValueError, match="denomination"):
        changed = replace(
            terms[0],
            tranche=replace(
                terms[0].tranche,
                currency="LKR" if terms[0].tranche.currency == "USD" else "USD",
            ),
        )
        reconcile_native_source_manifest(
            schedule, **{**kwargs, "agreements": (changed,) + terms[1:]}
        )
