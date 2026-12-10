"""Synthetic-only A02a native WBS bridge; independent small closed-form oracles."""

from dataclasses import replace
from decimal import Decimal, localcontext

import pytest

from analytics.portfolio.tech_wbs import preview_synthetic_native_wbs
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine


def _line(
    asset: str, component: str, category: CostCategory, currency: str, amount: str
) -> NativeWbsLine:
    return NativeWbsLine(
        asset,
        AssetScope.TURBINE,
        component,
        category,
        currency,
        "2026-01-01",
        "fixture",
        Decimal(amount),
        "synthetic",
    )


LINES = (
    _line("t1", "supply", CostCategory.CAPEX, "USD", "100"),
    _line("t1", "civil", CostCategory.CAPEX, "LKR", "6000"),
    _line("t1", "maintenance", CostCategory.OPEX_ANNUAL, "LKR", "900"),
    _line("t1", "service", CostCategory.OPEX_ANNUAL, "USD", "7"),
)
SCOPE = tuple((x.asset_id, x.component_id, x.cost_category) for x in LINES)


def _preview(lines=LINES, scope=SCOPE, **kwargs):
    return preview_synthetic_native_wbs(
        **(
            {
                "lines": lines,
                "expected_scope": scope,
                "price_basis_id": "fixture",
                "price_vintage_date": "2026-01-01",
                "fx_lkr_per_usd": Decimal("300"),
                "fx_date": "2026-01-01",
                "fx_source": "fixture-only",
                "mode": "synthetic_only",
            }
            | kwargs
        )
    )


def test_native_totals_and_independent_usd_oracle():
    native, capex, opex = _preview()
    assert native.line_count == 4
    assert capex == 120
    assert opex == 10
    assert {
        (d.cost_category, d.currency): d.candidate_amount for d in native.deltas
    } == {
        (CostCategory.CAPEX, "USD"): Decimal("100"),
        (CostCategory.CAPEX, "LKR"): Decimal("6000"),
        (CostCategory.OPEX_ANNUAL, "LKR"): Decimal("900"),
        (CostCategory.OPEX_ANNUAL, "USD"): Decimal("7"),
    }


def test_fx_responsiveness_and_order_invariance():
    native, capex, opex = _preview(
        tuple(reversed(LINES)), fx_lkr_per_usd=Decimal("600")
    )
    assert (capex, opex) == (110, 8.5)
    assert native == _preview()[0]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "actual"},
        {"fx_lkr_per_usd": Decimal("0")},
        {"fx_lkr_per_usd": Decimal("NaN")},
        {"fx_lkr_per_usd": 300},
        {"fx_source": ""},
        {"fx_date": "2026-01-02"},
        {"fx_date": "20260101"},
        {"price_vintage_date": "2025-01-01"},
        {"price_basis_id": "other"},
    ],
)
def test_refuses_unsupported_basis_or_mode(kwargs):
    with pytest.raises(ValueError):
        _preview(**kwargs)


@pytest.mark.parametrize(
    "lines",
    [
        LINES[:-1],
        LINES + (LINES[0],),
        (replace(LINES[0], currency="EUR"), *LINES[1:]),
        (replace(LINES[0], amount=Decimal("NaN")), *LINES[1:]),
        (replace(LINES[0], amount=Decimal("-1")), *LINES[1:]),
        (replace(LINES[0], amount=Decimal("1e-400")), *LINES[1:]),
    ],
)
def test_refuses_incomplete_duplicate_or_bad_lines(lines):
    with pytest.raises(ValueError):
        _preview(lines)


def test_zero_opex_without_invented_currency_split():
    lines = tuple(
        (
            replace(x, amount=Decimal(0))
            if x.cost_category is CostCategory.OPEX_ANNUAL
            else x
        )
        for x in LINES
    )
    assert _preview(lines)[1:] == (120, 0)


def test_zero_capex_refused_by_canonical_resolver():
    lines = tuple(
        replace(x, amount=Decimal(0)) if x.cost_category is CostCategory.CAPEX else x
        for x in LINES
    )
    with pytest.raises(ValueError, match="sums to"):
        _preview(lines)


def test_decimal_context_rounding_cannot_pass_native_reconciliation():
    lines = (replace(LINES[0], amount=Decimal("123456.789")), *LINES[1:])
    with localcontext() as context:
        context.prec = 5
        with pytest.raises(ValueError, match="conservation"):
            _preview(lines)


def test_opex_only_closed_scope_has_no_invented_capex():
    lines = LINES[2:]
    scope = SCOPE[2:]
    native, capex, opex = _preview(lines, scope)
    assert native.line_count == 2
    assert (capex, opex) == (0, 10)
    with pytest.raises(ValueError):
        _preview(lines, SCOPE)
    zero = tuple(replace(line, amount=Decimal(0)) for line in lines)
    assert _preview(zero, scope)[1:] == (0, 0)
