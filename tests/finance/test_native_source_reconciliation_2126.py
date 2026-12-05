"""Independent literal source obligations for recovered #2126 structural gate.

These are synthetic fixture terms, not authenticated financing agreements.
The source manifest is constructed independently of schedule.payments.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from hashlib import sha256

import pytest

from finance.debt.committed_schedule import (
    NativeAgreementManifest,
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativeTranche,
    reconcile_native_source_manifest,
)

P0 = NativeCalendarPeriod(0, date(2030, 1, 1), date(2030, 6, 30), 1)
P1 = NativeCalendarPeriod(1, date(2030, 7, 1), date(2030, 12, 31), 2)
LKR = NativeTranche("lkr", "LKR", "synthetic LKR term schedule")
USD = NativeTranche("usd", "USD", "synthetic USD term schedule")
K0 = NativeEventKey(0, date(2030, 6, 30), "lkr")
K1 = NativeEventKey(0, date(2030, 6, 30), "usd")
K2 = NativeEventKey(1, date(2030, 12, 31), "lkr")
K3 = NativeEventKey(1, date(2030, 12, 31), "usd")
DATES = (P0, P1)
FX = {P0.end_date: 300, P1.end_date: 320}


def independent_documents() -> tuple[NativeAgreementManifest, ...]:
    """Literal expected terms, not derived from the model schedule under test."""
    lkr_obligations = (
        NativePayment(K0, 100, 50, 5, 0, 0, 0, 10),
        NativePayment(K2, 80, 60, 2, 0, 0, 0, 0),
    )
    usd_obligations = (
        NativePayment(K1, 2, 1, 1, 0, 0, 0, 2),
        NativePayment(K3, 3, 2, 1, 0, 0, 0, 0),
    )
    return (
        NativeAgreementManifest(
            tranche=LKR,
            source_sha256=sha256(b"independent LKR synthetic terms").hexdigest(),
            maturity_date=P1.end_date,
            expected_payments=lkr_obligations,
            contingent_obligations="none_declared",
            deferred_fee_status="scheduled",
        ),
        NativeAgreementManifest(
            tranche=USD,
            source_sha256=sha256(b"independent USD synthetic terms").hexdigest(),
            maturity_date=P1.end_date,
            expected_payments=usd_obligations,
            contingent_obligations="none_declared",
            deferred_fee_status="scheduled",
        ),
    )


def independent_schedule() -> NativeFinancingSchedule:
    """Build a second set of payment objects as though supplied by the scheduler."""
    payments = (
        NativePayment(K3, 3, 2, 1, 0, 0, 0, 0),
        NativePayment(K0, 100, 50, 5, 0, 0, 0, 10),
        NativePayment(K2, 80, 60, 2, 0, 0, 0, 0),
        NativePayment(K1, 2, 1, 1, 0, 0, 0, 2),
    )
    return NativeFinancingSchedule(
        periods=DATES,
        tranches=(USD, LKR),
        expected_events=(K3, K2, K0, K1),
        payments=payments,
        calendar_source_reference="independent declared synthetic period calendar",
    )


def reconcile(schedule: NativeFinancingSchedule, **overrides: object):
    params = {
        "calendar_sha256": sha256(b"independent synthetic calendar").hexdigest(),
        "calendar_source_reference": "independent declared synthetic period calendar",
        "expected_periods": DATES,
        "agreements": independent_documents(),
    }
    params.update(overrides)
    return reconcile_native_source_manifest(schedule, **params)


def test_source_independent_terms_and_deferred_fee_cash_separation() -> None:
    admission = reconcile(independent_schedule())
    assert admission.requires_external_admission is True
    assert admission.authority == "declared_source_manifest_match_not_authenticated"
    first, second = admission.schedule.value_lkr(fx_by_date=FX, balloon_basis="paid")
    assert first.senior_fee_deferred_balance_lkr == 10 + 2 * 300
    assert second.senior_fee_deferred_balance_lkr == 0
    assert first.scheduled_service_lkr == 150 + (2 + 1) * 300
    assert first.senior_fee_paid_lkr == 5 + 300
    assert second.scheduled_service_lkr == 140 + (3 + 2) * 320
    assert first.senior_fee_deferred_balance_lkr not in (
        first.senior_fee_paid_lkr,
        first.scheduled_service_lkr,
    )


@pytest.mark.parametrize("delta", [1, -1])
def test_independent_expected_payments_refuse_service_mismatch(delta: int) -> None:
    schedule = independent_schedule()
    mutated = tuple(
        replace(p, principal_paid=p.principal_paid + delta) if p.key == K1 else p
        for p in schedule.payments
    )
    if delta == -1:
        # Still a valid nonnegative native schedule, but not the declared source.
        assert all(p.principal_paid >= 0 for p in mutated)
    with pytest.raises(ValueError, match="differ"):
        reconcile(replace(schedule, payments=mutated))


def test_source_calendar_and_open_liability_refuse() -> None:
    schedule = independent_schedule()
    with pytest.raises(ValueError, match="calendar differs"):
        reconcile(
            schedule, expected_periods=(P0, replace(P1, end_date=date(2030, 12, 30)))
        )
    documents = independent_documents()
    with pytest.raises(ValueError, match="contingent"):
        reconcile(
            schedule,
            agreements=(
                replace(documents[0], contingent_obligations="unresolved"),
                documents[1],
            ),
        )
    with pytest.raises(ValueError, match="period closing"):
        short = tuple(
            replace(p, senior_fee_deferred_balance=None) if p.key == K2 else p
            for p in documents[0].expected_payments
        )
        changed_doc = replace(documents[0], expected_payments=short)
        changed_schedule = replace(
            schedule,
            payments=tuple(
                replace(p, senior_fee_deferred_balance=None) if p.key == K2 else p
                for p in schedule.payments
            ),
        )
        reconcile(changed_schedule, agreements=(changed_doc, documents[1]))
    with pytest.raises(ValueError, match="closing deferred fee"):
        later_fee = tuple(
            replace(p, senior_fee_deferred_balance=3) if p.key == K2 else p
            for p in documents[0].expected_payments
        )
        changed_doc = replace(documents[0], expected_payments=later_fee)
        changed_schedule = replace(
            schedule,
            payments=tuple(
                replace(p, senior_fee_deferred_balance=3) if p.key == K2 else p
                for p in schedule.payments
            ),
        )
        reconcile(changed_schedule, agreements=(changed_doc, documents[1]))


def test_missing_fx_refuses_without_making_up_rate() -> None:
    with pytest.raises(ValueError, match="event FX"):
        independent_schedule().value_lkr(
            fx_by_date={P0.end_date: 300}, balloon_basis="paid"
        )
