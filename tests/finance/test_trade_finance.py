"""Closed-form and conservation checks for the advisory trade-finance ledger."""

from dataclasses import replace

import pytest

from finance.trade_finance import Instrument, Terms, evaluate, sensitivity


def reference() -> Terms:
    """Synthetic $20m transaction; rates are not market quotations."""
    return Terms(
        Instrument.CONFIRMED_LC,
        20_000_000,
        180,
        180,
        365,
        370,
        100,
        20,
        0.5,
        2,
        0.25,
        10_000,
        0,
        300,
        320,
        330,
    )


def test_closed_form_and_conservation() -> None:
    result = evaluate(reference())
    assert result.face_security_usd == 20_000_000
    assert result.peak_restricted_cash_usd == 4_000_000
    assert result.fees_usd == pytest.approx(560_000)
    assert result.incremental_cost_usd == pytest.approx(560_000)
    assert sum(event.cash_usd for event in result.events) == pytest.approx(-20_560_000)
    assert sum(event.cash_lkr for event in result.events) == pytest.approx(
        -560_000 * 300 - 20_000_000 * 320 + 4_000_000 * (330 - 300)
    )
    assert not result.eligibility_verified


@pytest.mark.parametrize(
    "instrument", [i for i in Instrument if i is not Instrument.SUPPLIER_CREDIT]
)
def test_security_does_not_create_funding(instrument: Instrument) -> None:
    result = evaluate(replace(reference(), instrument=instrument))
    assert (
        len([event for event in result.events if event.kind == "supplier_principal"])
        == 1
    )
    assert sum(event.cash_usd for event in result.events) == pytest.approx(-20_560_000)


def test_supplier_credit() -> None:
    result = evaluate(
        replace(
            reference(),
            instrument=Instrument.SUPPLIER_CREDIT,
            shipment_day=0,
            settlement_day=365,
            security_pct=0,
            margin_pct=0,
            confirmation_fee_annual_pct=0,
            issuance_fee_pct=0,
            intermediary_fee_pct=0,
            fixed_fee_usd=0,
            supplier_interest_annual_pct=5,
        )
    )
    assert result.supplier_interest_usd == pytest.approx(1_000_000)
    assert result.face_security_usd == 0
    assert sum(event.cash_usd for event in result.events) == pytest.approx(-21_000_000)


def test_sensitivity_and_evidence() -> None:
    terms = replace(
        reference(), eligibility_verified=True, evidence_ref="synthetic-test-only"
    )
    assert evaluate(terms, require_verified=True).eligibility_verified
    grid = sensitivity(terms, [1, 2], [0, 20], [180, 365])
    assert len(grid) == 8
    assert all(not case.eligibility_verified for case in grid)
    assert grid[-1].fees_usd > grid[0].fees_usd
    assert grid[-1].peak_restricted_cash_usd == 4_000_000
    assert grid[-1].events[-1].day == 370
    with pytest.raises(ValueError, match="not verified"):
        evaluate(reference(), require_verified=True)


@pytest.mark.parametrize(
    "change",
    [
        {"principal_usd": float("nan")},
        {"margin_pct": 101},
        {"settlement_day": 181},
        {"expiry_day": 179},
        {"release_day": 364},
        {"fx_issue_lkr_per_usd": 0},
        {"eligibility_verified": True},
        {"supplier_interest_annual_pct": 1},
        {"security_pct": 0},
        {"fixed_fee_usd": -1},
    ],
)
def test_invalid_terms(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(reference(), **change)  # type: ignore[arg-type]
