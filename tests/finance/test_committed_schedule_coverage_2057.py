"""Oracle tests for ``finance.debt.committed_schedule`` validation and valuation (#2057)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from finance.debt_v14 import (
    NativeAmount,
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativeTranche,
    OperatingObligation,
)

P0 = NativeCalendarPeriod(0, date(2030, 1, 1), date(2030, 6, 30), 1)
P1 = NativeCalendarPeriod(1, date(2030, 7, 1), date(2030, 12, 31), 2)
LKR = NativeTranche("lkr", "LKR", "lkr schedule")
USD = NativeTranche("usd", "USD", "usd schedule")
K0 = NativeEventKey(0, date(2030, 6, 30), "lkr")
K1 = NativeEventKey(0, date(2030, 6, 30), "usd")
K2 = NativeEventKey(1, date(2030, 12, 31), "lkr")
K3 = NativeEventKey(1, date(2030, 12, 31), "usd")


def payments() -> tuple[NativePayment, ...]:
    return (
        NativePayment(K0, 100, 50, 5, 0, 0, 0, 10),
        NativePayment(K1, 2, 1, 1, 0, 0, 0, 2),
        NativePayment(K2, 80, 60, 2, 0, 0, 0, 0),
        NativePayment(K3, 3, 2, 1, 0, 0, 0, 0),
    )


def kwargs(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        periods=(P0, P1),
        tranches=(LKR, USD),
        expected_events=(K0, K1, K2, K3),
        payments=payments(),
        calendar_source_reference="calendar",
    )
    base.update(over)
    return base


def schedule(**over: Any) -> NativeFinancingSchedule:
    return NativeFinancingSchedule(**kwargs(**over))


def test_value_lkr_oracle_at_event_date_fx() -> None:
    fx = {date(2030, 6, 30): 300.0, date(2030, 12, 31): 320.0}
    values = schedule().value_lkr(fx_by_date=fx, balloon_basis="paid")
    p0, p1 = values
    # Period 0: LKR 100 + USD 2*300 interest; service adds principal 50 + 1*300.
    assert p0.deductible_interest_lkr == 100 + 2 * 300
    assert p0.paid_interest_lkr == 100 + 2 * 300
    assert p0.scheduled_service_lkr == 150 + 3 * 300
    assert p0.senior_fee_paid_lkr == 5 + 1 * 300
    assert p0.balloon_payment_lkr == 0
    assert p0.senior_fee_deferred_balance_lkr == 10 + 2 * 300
    assert p1.scheduled_service_lkr == 140 + 5 * 320
    # Closing balance is only known when every tranche reports it on the period end.
    assert p1.senior_fee_deferred_balance_lkr == 0 * 1 + 0 * 320
    assert (p0.operating_year, p1.operating_year) == (1, 2)


def test_value_lkr_refuses_missing_or_bad_fx_and_basis() -> None:
    with pytest.raises(ValueError, match="native event FX"):
        schedule().value_lkr(fx_by_date={}, balloon_basis="none")
    with pytest.raises(ValueError, match="native event FX must be positive"):
        schedule().value_lkr(
            fx_by_date={date(2030, 6, 30): 0.0, date(2030, 12, 31): 1.0},
            balloon_basis="none",
        )
    with pytest.raises(ValueError, match="unsupported balloon interest tax basis"):
        schedule().value_lkr(fx_by_date={}, balloon_basis="other")  # type: ignore[arg-type]


def test_value_lkr_balloon_bases() -> None:
    k0 = NativeEventKey(0, date(2030, 6, 30), "lkr")
    pay = (
        NativePayment(k0, 10, 0, 0, 100, 40, 30),
        NativePayment(K1, 0, 0, 0, 0, 0, 0),
        NativePayment(K2, 0, 0, 0, 0, 0, 0),
        NativePayment(K3, 0, 0, 0, 0, 0, 0),
    )
    s = schedule(payments=pay)
    fx = {date(2030, 6, 30): 1.0, date(2030, 12, 31): 1.0}
    assert (
        s.value_lkr(fx_by_date=fx, balloon_basis="paid")[0].deductible_interest_lkr
        == 40
    )
    assert (
        s.value_lkr(fx_by_date=fx, balloon_basis="accrued")[0].deductible_interest_lkr
        == 50
    )
    none = s.value_lkr(fx_by_date=fx, balloon_basis="none")[0]
    assert none.deductible_interest_lkr == 10 and none.paid_interest_lkr == 40
    assert none.balloon_payment_lkr == 100


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"calendar_source_reference": " "}, "declared source reference"),
        ({"periods": ()}, "requires periods, tranches and expected events"),
        ({"tranches": ()}, "requires periods, tranches and expected events"),
        ({"expected_events": ()}, "requires periods, tranches and expected events"),
        ({"periods": (P0, "x")}, "invalid calendar period"),
        ({"tranches": (LKR, "x")}, "invalid tranche declaration"),
        ({"expected_events": (K0, "x")}, "invalid expected event key"),
        ({"payments": ("x",)}, "invalid native payment"),
        ({"tranches": (LKR, LKR)}, "duplicate native tranche"),
        (
            {"periods": (P0, replace(P1, period=3))},
            "missing, duplicate or fractional native period",
        ),
        (
            {"periods": (P0, replace(P1, end_date=date(2030, 6, 1)))},
            "invalid native period dates",
        ),
        (
            {"periods": (P0, replace(P1, start_date=date(2030, 7, 5)))},
            "contiguous and nonoverlapping",
        ),
        (
            {"periods": (P0, replace(P1, operating_year=0))},
            "invalid native operating year",
        ),
        (
            {"periods": (P0, replace(P1, operating_year=5))},
            "unsupported native operating-year mapping",
        ),
        ({"expected_events": (K0, K0, K1, K2, K3)}, "duplicate expected native event"),
        (
            {
                "expected_events": (
                    K0,
                    K1,
                    K2,
                    NativeEventKey(5, date(2030, 12, 31), "usd"),
                )
            },
            "unknown native debt period",
        ),
        (
            {
                "expected_events": (
                    K0,
                    K1,
                    K2,
                    NativeEventKey(1, date(2030, 12, 31), "eur"),
                )
            },
            "unknown native tranche",
        ),
        (
            {
                "expected_events": (
                    K0,
                    K1,
                    K2,
                    NativeEventKey(1, date(2031, 1, 31), "usd"),
                )
            },
            "outside declared period",
        ),
        (
            {"expected_events": (K0, K2), "payments": (payments()[0], payments()[2])},
            "declared tranche missing",
        ),
        ({"payments": payments()[:3]}, "do not exactly cover expected events"),
        (
            {"payments": payments() + (payments()[0],)},
            "do not exactly cover expected events",
        ),
    ],
)
def test_schedule_validation_refusals(over: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        schedule(**over)


def test_payment_identity_and_balloon_liability_refusals() -> None:
    bad_key = NativePayment(NativeEventKey(0, "x", "lkr"), 0, 0, 0, 0, 0, 0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid native payment identity"):
        schedule(payments=(bad_key,) + payments()[1:])
    # Balloon interest paid on K0 exceeding anything accrued: refused cumulatively.
    pay = list(payments())
    pay[0] = NativePayment(K0, 0, 0, 0, 10, 0, 5)
    with pytest.raises(ValueError, match="paid exceeds accrued liability"):
        schedule(payments=tuple(pay))


def test_native_payment_validation() -> None:
    with pytest.raises(
        ValueError, match="balloon interest paid exceeds balloon payment"
    ):
        NativePayment(K0, 0, 0, 0, 1, 0, 2)
    for bad in (-1, float("nan"), True, "5", float("inf")):
        with pytest.raises(ValueError, match="expected a finite nonnegative amount"):
            NativePayment(K0, bad, 0, 0, 0, 0, 0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="amount overflow"):
        NativePayment(K0, 10**400, 0, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="native deferred senior fee balance"):
        NativePayment(K0, 0, 0, 0, 0, 0, 0, -1)


def test_native_amount_and_tranche_validation() -> None:
    assert NativeAmount("USD", 2, "src").value_lkr(300.0) == 600.0
    assert NativeAmount("LKR", 2, "src").value_lkr(300.0) == 2.0
    with pytest.raises(ValueError, match="unsupported or unknown native currency"):
        NativeAmount("EUR", 1, "src")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="declared source reference"):
        NativeAmount("USD", 1, " ")
    with pytest.raises(ValueError, match="trial FX must be positive"):
        NativeAmount("USD", 1, "src").value_lkr(0.0)
    with pytest.raises(ValueError, match="unique nonempty identifier"):
        NativeTranche(" ", "LKR", "src")
    with pytest.raises(ValueError, match="declared source reference"):
        NativeTranche("t", "LKR", "")


def obligation(**over: Any) -> OperatingObligation:
    base = dict(
        annual_row_index=0,
        operating_year=1,
        debt_period=1,
        scheduled_interest_usd=10.0,
        scheduled_service_usd=30.0,
        covenant_service_usd=30.0,
        fee_paid_usd=1.0,
        fee_deferred_usd=None,
        balloon_payment_usd=8.0,
        balloon_interest_accrued_usd=4.0,
        balloon_interest_paid_usd=3.0,
    )
    base.update(over)
    return OperatingObligation(**base)


def test_operating_obligation_interest_translation_oracle() -> None:
    ob = obligation()
    assert ob.interest_lkr(lkr_per_usd=300.0, balloon_basis="paid") == (
        13 * 300,
        13 * 300,
    )
    assert ob.interest_lkr(lkr_per_usd=300.0, balloon_basis="accrued") == (
        14 * 300,
        13 * 300,
    )
    assert ob.interest_lkr(lkr_per_usd=300.0, balloon_basis="none") == (
        10 * 300,
        13 * 300,
    )
    with pytest.raises(ValueError, match="trial FX must be positive"):
        ob.interest_lkr(lkr_per_usd=0.0, balloon_basis="none")
    with pytest.raises(ValueError, match="unsupported balloon interest tax basis"):
        ob.interest_lkr(lkr_per_usd=300.0, balloon_basis="other")  # type: ignore[arg-type]
