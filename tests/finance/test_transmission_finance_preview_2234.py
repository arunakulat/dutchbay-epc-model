"""Independent arithmetic and hostile inputs for synthetic TX finance."""

import math
from dataclasses import replace

import pytest

from finance.transmission_finance_preview import (
    TransmissionTerms,
    TransmissionYear,
    preview_transmission_finance,
)

TERMS = TransmissionTerms(
    "fixture-transmission", 2030, 100000, 5000, 1000, 3, 13000, 800, 1200, 300
)
YEARS = tuple(
    TransmissionYear(y, 65000, 10000, 6000, 5000) for y in (2031, 2032, 2033, 2034)
)


def test_canonical_transmission_finance_without_generation_inputs():
    result = preview_transmission_finance(TERMS, YEARS, mode="synthetic_only")
    # Independently authored annuity oracle: 500 USD debt plus 50 IDC.
    service = 550 * 0.1 / (1 - 1.1**-3)
    assert result.debt_draw_usd == 500
    assert result.capitalized_idc_usd == 50
    assert result.opening_operating_debt_usd == 550
    assert result.equity_investment_usd == 500
    assert result.operating[0].scheduled_debt_service_usd == pytest.approx(2 * service)
    assert result.operating[0].bridge_service_folded_usd == pytest.approx(service)
    assert result.operating[0].scheduled_interest_usd == pytest.approx(
        55 + (550 - (service - 55)) * 0.1
    )
    assert result.operating[1].scheduled_debt_service_usd == pytest.approx(service)
    assert result.operating[2].scheduled_debt_service_usd == 0
    assert result.operating[2].covenant_dscr is None
    assert result.min_covenant_dscr == pytest.approx(500 / (2 * service))
    assert result.project_cashflows_usd == (-1000, 0, 490, 490, 490, 490)
    expected_equity = (-500, 0, 500 - 2 * service, 500 - service, 500, 500)
    assert result.equity_cashflows_usd == pytest.approx(expected_equity)
    assert result.project_npv_usd == pytest.approx(
        sum(c / 1.08**i for i, c in enumerate(result.project_cashflows_usd))
    )
    assert result.equity_npv_usd == pytest.approx(
        sum(c / 1.12**i for i, c in enumerate(expected_equity))
    )
    for root, flows in (
        (result.project_irr, result.project_cashflows_usd),
        (result.equity_irr, expected_equity),
    ):
        assert root is not None and math.isfinite(root)
        assert sum(c / (1 + root) ** i for i, c in enumerate(flows)) == pytest.approx(
            0, abs=1e-7
        )
    assert not result.finance_eligible


def test_low_cash_is_not_floored_to_zero():
    years = tuple(replace(y, receipt_cents=25000) for y in YEARS)
    result = preview_transmission_finance(TERMS, years, mode="synthetic_only")
    assert result.operating[0].equity_cash_usd < 0
    assert result.min_covenant_dscr < 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("project_id", ""),
        ("build_year", True),
        ("investment_cents", 0),
        ("investment_cents", 100001),
        ("debt_bps", 0),
        ("debt_bps", 10000),
        ("interest_bps", 0),
        ("tenor_years", 1),
        ("tenor_years", 6),
        ("project_discount_bps", -1),
        ("equity_discount_bps", float("nan")),
        ("fixture_lkr_per_usd", 0),
        ("dscr_target_bps", 0),
    ],
)
def test_invalid_terms_refused(field, value):
    with pytest.raises(ValueError):
        preview_transmission_finance(
            replace(TERMS, **{field: value}), YEARS, mode="synthetic_only"
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("year", 2032),
        ("receipt_cents", -1),
        ("opex_cents", True),
        ("unlevered_cash_tax_cents", None),
        ("levered_cash_tax_cents", float("nan")),
    ],
)
def test_invalid_year_refused(field, value):
    with pytest.raises(ValueError):
        preview_transmission_finance(
            TERMS,
            (replace(YEARS[0], **{field: value}), *YEARS[1:]),
            mode="synthetic_only",
        )


def test_no_effective_mode_or_missing_year():
    with pytest.raises(ValueError):
        preview_transmission_finance(TERMS, YEARS, mode="actual")
    with pytest.raises(ValueError):
        preview_transmission_finance(
            TERMS, (YEARS[0], *YEARS[2:]), mode="synthetic_only"
        )


def test_canonical_bridge_corruption_refused(monkeypatch):
    from finance import transmission_finance_preview as module

    original = module.plan_debt

    def corrupt(**kwargs):
        result = original(**kwargs)
        result["dscr_by_year"][1] = result["dscr_by_year"][1] * 2
        return result

    monkeypatch.setattr(module, "plan_debt", corrupt)
    with pytest.raises(ValueError, match="annual covenant DSCR"):
        preview_transmission_finance(TERMS, YEARS, mode="synthetic_only")
