"""Tests for currency-aware project-cost contract verifier (#1629)."""

from __future__ import annotations

from decimal import Decimal, Inexact, Rounded, localcontext
from fractions import Fraction

import pytest

from finance.currency_cost_contract_verify import (
    CurrencyCostContractError,
    _centralized_convert_to_usd,
    verify_currency_cost_contract,
)


def test_mixed_usd_and_lkr_contract_reconciles_all_four_buckets() -> None:
    lines = [
        {
            "item_id": "wtg-supply",
            "bucket": "equipment",
            "original_currency": "USD",
            "original_amount": "85000000.00",
        },
        {
            "item_id": "civil-bop",
            "bucket": "capex",
            "original_currency": "LKR",
            "original_amount": "3000000000.00",
            "fx_rate_lkr_per_usd": "300.00",
            "fx_date": "2026-11-13",
            "fx_source": "CBSL_INDICATIVE_SPOT",
            "reported_usd_amount": "10000000.00",
        },
        {
            "item_id": "local-om-staff",
            "bucket": "opex",
            "original_currency": "LKR",
            "original_amount": "150000000.00",
            "fx_rate_lkr_per_usd": "300.00",
            "fx_date": "2026-11-13",
            "fx_source": "CBSL_INDICATIVE_SPOT",
        },
        {
            "item_id": "upfront-arrangement-fee",
            "bucket": "fees_reserves",
            "original_currency": "USD",
            "original_amount": "1250000.00",
        },
    ]
    report = verify_currency_cost_contract(
        lines,
        declared_bucket_totals_usd={
            "equipment": "85000000.00",
            "capex": "10000000.00",
            "opex": "500000.00",
            "fees_reserves": "1250000.00",
        },
        declared_grand_total_usd="96750000.00",
    )
    assert report.total_usd == Decimal("96750000.00")
    assert report.legacy_usd_passthrough_only is False
    assert report.conservation_verified is True
    assert report.commercial_fx_terms_certified is False
    assert report.independent_r3_approved is False
    assert report.rollups["capex"].lkr_converted_lines == 1
    assert report.rollups["equipment"].usd_native_lines == 1


def test_legacy_all_usd_contract_passes_through_unchanged() -> None:
    lines = [
        {
            "item_id": "epc-base",
            "bucket": "capex",
            "original_currency": "USD",
            "original_amount": Decimal("120000000.00"),
        },
        {
            "item_id": "om-base",
            "bucket": "opex",
            "original_currency": "USD",
            "original_amount": Decimal("2500000.00"),
        },
    ]
    report = verify_currency_cost_contract(
        lines, declared_grand_total_usd=Decimal("122500000.00")
    )
    assert report.legacy_usd_passthrough_only is True
    assert report.total_usd == Decimal("122500000.00")


def test_hostile_missing_fx_unknown_keys_and_parity_breaches_fail_closed() -> None:
    # Missing FX rate on LKR line (refuses invented quotation)
    with pytest.raises(CurrencyCostContractError, match="no invented FX"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "lkr-no-fx",
                    "bucket": "opex",
                    "original_currency": "LKR",
                    "original_amount": "300000.00",
                    "fx_date": "2026-11-13",
                    "fx_source": "CBSL",
                }
            ]
        )

    # Unknown/conflicting monetary key
    with pytest.raises(
        CurrencyCostContractError, match="forbidden/unknown monetary keys"
    ):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "conflict",
                    "bucket": "capex",
                    "original_currency": "USD",
                    "original_amount": "100.00",
                    "amount_lkr": "30000.00",
                }
            ]
        )

    # USD line with extraneous FX rate
    with pytest.raises(CurrencyCostContractError, match="must not supply fx_rate"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "usd-with-fx",
                    "bucket": "capex",
                    "original_currency": "USD",
                    "original_amount": "100.00",
                    "fx_rate_lkr_per_usd": "300.00",
                }
            ]
        )

    # Bool masquerading as amount
    with pytest.raises(CurrencyCostContractError, match="must not be a bool"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "bool-amt",
                    "bucket": "capex",
                    "original_currency": "USD",
                    "original_amount": True,
                }
            ]
        )

    # Reported USD parity mismatch
    with pytest.raises(CurrencyCostContractError, match="disagrees with centralized"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "bad-parity",
                    "bucket": "capex",
                    "original_currency": "LKR",
                    "original_amount": "300000.00",
                    "fx_rate_lkr_per_usd": "300.00",
                    "fx_date": "2026-11-13",
                    "fx_source": "CBSL",
                    "reported_usd_amount": "1200.00",
                }
            ]
        )


def test_exact_fraction_conservation_and_fx_responsiveness_oracle() -> None:
    # Closed-form oracle: three lines of 1000 LKR at 300 LKR/USD are 10/3 USD each
    # (3.33 rounded per line), while exact Fraction rollup is 3 * (10/3) == 10.00 USD
    # (not 9.99 USD from premature per-line rounding).
    three_thirds = [
        {
            "item_id": f"line-{i}",
            "bucket": "opex",
            "original_currency": "LKR",
            "original_amount": 1000,
            "fx_rate_lkr_per_usd": 300.0,
            "fx_date": "2026-11-13",
            "fx_source": "CBSL",
        }
        for i in range(3)
    ]
    rep_300 = verify_currency_cost_contract(three_thirds)
    assert [ln.converted_usd for ln in rep_300.lines] == [
        Decimal("3.33"),
        Decimal("3.33"),
        Decimal("3.33"),
    ]
    assert rep_300.total_usd_exact == Fraction(10, 1)
    assert rep_300.rollups["opex"].total_usd == Decimal("10.00")
    assert rep_300.total_usd == Decimal("10.00")

    # Half-up tie check: 500 LKR @ 20000 LKR/USD = 0.025 USD -> 0.03 USD.
    tie_rep = verify_currency_cost_contract(
        [
            {
                "item_id": "half-cent",
                "bucket": "fees_reserves",
                "original_currency": "LKR",
                "original_amount": "500",
                "fx_rate_lkr_per_usd": "20000",
                "fx_date": "2026-11-13",
                "fx_source": "CBSL",
            }
        ]
    )
    assert tie_rep.total_usd == Decimal("0.03")

    # Responsiveness guard: doubling LKR/USD FX rate halves converted USD total.
    rep_600 = verify_currency_cost_contract(
        [{**row, "fx_rate_lkr_per_usd": 600.0} for row in three_thirds]
    )
    assert rep_600.total_usd_exact == Fraction(5, 1)
    assert rep_600.total_usd == Decimal("5.00")

    # USD line with optional valid ISO fx_date and fx_source metadata passes cleanly.
    usd_dated = verify_currency_cost_contract(
        [
            {
                "item_id": "usd-dated",
                "bucket": "equipment",
                "original_currency": "USD",
                "original_amount": 250.5,
                "fx_date": "2026-11-13",
                "fx_source": "INVOICE_USD",
            }
        ]
    )
    assert usd_dated.total_usd == Decimal("250.50")


def test_comprehensive_validation_and_calendar_date_negative_controls() -> None:
    with pytest.raises(CurrencyCostContractError, match="non-empty"):
        verify_currency_cost_contract([])

    with pytest.raises(CurrencyCostContractError, match="must be a mapping"):
        verify_currency_cost_contract(["not-a-mapping"])  # type: ignore[list-item]

    with pytest.raises(CurrencyCostContractError, match="non-empty string"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "   ",
                    "bucket": "capex",
                    "original_currency": "USD",
                    "original_amount": 10,
                }
            ]
        )

    with pytest.raises(CurrencyCostContractError, match="bucket must be one of"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "b1",
                    "bucket": "invalid_bucket",
                    "original_currency": "USD",
                    "original_amount": 10,
                }
            ]
        )

    with pytest.raises(CurrencyCostContractError, match="duplicate"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "dup",
                    "bucket": "capex",
                    "original_currency": "USD",
                    "original_amount": 10,
                },
                {
                    "item_id": "dup",
                    "bucket": "capex",
                    "original_currency": "USD",
                    "original_amount": 20,
                },
            ]
        )

    with pytest.raises(CurrencyCostContractError, match="original_currency must be in"):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "eur",
                    "bucket": "capex",
                    "original_currency": "EUR",
                    "original_amount": 10,
                }
            ]
        )

    for bad_amount, match in (
        (float("inf"), "must be finite"),
        ("", "non-empty numeric string"),
        ("abc", "not a valid decimal"),
        (object(), "must be Decimal, int, float, or numeric string"),
        (Decimal("NaN"), "must be finite"),
        ("-1.00", "must be >= 0"),
    ):
        with pytest.raises(CurrencyCostContractError, match=match):
            verify_currency_cost_contract(
                [
                    {
                        "item_id": "bad-num",
                        "bucket": "capex",
                        "original_currency": "USD",
                        "original_amount": bad_amount,
                    }
                ]
            )

    for bad_date in ("2026-02-30", "20261113"):
        with pytest.raises(
            CurrencyCostContractError, match="valid ISO calendar date YYYY-MM-DD"
        ):
            verify_currency_cost_contract(
                [
                    {
                        "item_id": "bad-date",
                        "bucket": "capex",
                        "original_currency": "USD",
                        "original_amount": 10,
                        "fx_date": bad_date,
                    }
                ]
            )

    with pytest.raises(
        CurrencyCostContractError, match="fx_rate_lkr_per_usd must be > 0"
    ):
        verify_currency_cost_contract(
            [
                {
                    "item_id": "zero-fx",
                    "bucket": "capex",
                    "original_currency": "LKR",
                    "original_amount": 100,
                    "fx_rate_lkr_per_usd": 0,
                    "fx_date": "2026-11-13",
                    "fx_source": "CBSL",
                }
            ]
        )

    with pytest.raises(CurrencyCostContractError, match="strictly positive"):
        _centralized_convert_to_usd(
            currency="LKR", amount=Decimal("100"), fx_rate_lkr_per_usd=None
        )
    with pytest.raises(CurrencyCostContractError, match="unsupported currency"):
        _centralized_convert_to_usd(
            currency="EUR", amount=Decimal("100"), fx_rate_lkr_per_usd=None
        )

    valid_lines = [
        {
            "item_id": "ok",
            "bucket": "capex",
            "original_currency": "USD",
            "original_amount": "100.00",
        }
    ]
    with pytest.raises(CurrencyCostContractError, match="unknown buckets"):
        verify_currency_cost_contract(
            valid_lines, declared_bucket_totals_usd={"bogus": "100.00"}
        )
    with pytest.raises(CurrencyCostContractError, match="declared total"):
        verify_currency_cost_contract(
            valid_lines, declared_bucket_totals_usd={"capex": "99.00"}
        )
    with pytest.raises(CurrencyCostContractError, match="declared grand total"):
        verify_currency_cost_contract(valid_lines, declared_grand_total_usd="99.00")


@pytest.mark.parametrize("precision", [1, 6, 28, 50])
def test_currency_rounding_is_independent_of_decimal_context(precision: int) -> None:
    lines = [
        {
            "item_id": "usd",
            "bucket": "capex",
            "original_currency": "USD",
            "original_amount": "123456789.125",
        },
        {
            "item_id": "lkr",
            "bucket": "opex",
            "original_currency": "LKR",
            "original_amount": "1000",
            "fx_rate_lkr_per_usd": "300",
            "fx_date": "2026-12-15",
            "fx_source": "synthetic",
        },
    ]
    with localcontext() as ctx:
        ctx.prec = precision
        ctx.traps[Inexact] = True
        ctx.traps[Rounded] = True
        report = verify_currency_cost_contract(
            lines,
            declared_bucket_totals_usd={"capex": "123456789.13", "opex": "3.33"},
            declared_grand_total_usd="123456792.46",
        )
        assert report.lines[0].converted_usd == Decimal("123456789.13")
        assert report.lines[1].converted_usd == Decimal("3.33")
        assert report.total_usd == Decimal("123456792.46")
        assert report.total_usd_exact == Fraction(123456789125, 1000) + Fraction(10, 3)
        assert report.conservation_verified


@pytest.mark.parametrize("where", ["line", "bucket", "grand"])
def test_tolerance_is_exact_under_low_decimal_precision(where: str) -> None:
    line = {
        "item_id": "usd",
        "bucket": "capex",
        "original_currency": "USD",
        "original_amount": "123456789.13",
    }

    def check(value: str) -> None:
        if where == "line":
            verify_currency_cost_contract([line | {"reported_usd_amount": value}])
        elif where == "bucket":
            verify_currency_cost_contract(
                [line], declared_bucket_totals_usd={"capex": value}
            )
        else:
            verify_currency_cost_contract([line], declared_grand_total_usd=value)

    with localcontext() as ctx:
        ctx.prec = 1
        ctx.traps[Inexact] = True
        ctx.traps[Rounded] = True
        check("123456789.14")
        with pytest.raises(CurrencyCostContractError):
            check("123456789.1401")
        with pytest.raises(CurrencyCostContractError):
            check("123456789.1199")
