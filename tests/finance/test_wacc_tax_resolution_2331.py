"""#2331: the WACC tax shield uses the cash-flow engine's tax-rate resolver."""

from __future__ import annotations

import warnings

import pytest

from finance.cashflow_v14_tax import _get_tax_rate_with_compat
from finance.wacc_v14 import compute_build_up_wacc, compute_wacc_from_config

TAX_BLOCKS = [
    pytest.param({"corporate_rate": 30}, 0.30, id="compact-percent"),
    pytest.param({"corporate_rate": 0.24}, 0.24, id="compact-decimal"),
    pytest.param({"corporate_tax_rate_pct": 1.0}, 0.01, id="pct-one-percent"),
    pytest.param({"corporate_tax_rate_pct": 30.0}, 0.30, id="pct-thirty"),
    pytest.param(
        {"corporate_tax_rate": 0.24, "corporate_tax_rate_pct": 30.0},
        0.24,
        id="canonical-wins-over-pct",
    ),
    pytest.param({"Corporate_Tax_Rate": 0.24}, 0.24, id="case-insensitive"),
]

CAPM = {
    "prudential_spread_bps": 100,
    "risk_free_rate": 0.04,
    "asset_beta": 0.8,
    "market_risk_premium": 0.06,
    "target_gearing": 0.7,
    "cost_of_debt": 0.08,
}


def _engine(tax):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return _get_tax_rate_with_compat(tax)


@pytest.mark.parametrize(("tax", "expected"), TAX_BLOCKS)
def test_build_up_wacc_tax_matches_engine(tax, expected):
    cfg = {
        "wacc": {
            "mode": "build_up",
            "cost_of_equity": 0.14,
            "prudential_spread_bps": 100,
        },
        "tax": tax,
    }
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        out = compute_build_up_wacc(cfg, debt_to_value=0.7, cost_of_debt_pretax=0.08)
    assert out["tax_rate"] == pytest.approx(expected)
    assert out["tax_rate"] == pytest.approx(_engine(tax))
    assert out["wacc_nominal"] == pytest.approx(
        0.3 * 0.14 + 0.7 * 0.08 * (1 - expected)
    )


@pytest.mark.parametrize(("tax", "expected"), TAX_BLOCKS)
def test_capm_wacc_tax_matches_engine(tax, expected):
    cfg = {"wacc": {"mode": "capm", **CAPM}, "tax": tax}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        out = compute_wacc_from_config(cfg)
    assert out["tax_rate"] == pytest.approx(expected)


def test_wacc_tax_rate_override_still_wins():
    cfg = {
        "wacc": {
            "mode": "build_up",
            "cost_of_equity": 0.14,
            "prudential_spread_bps": 100,
            "tax_rate": 24.0,
        },
        "tax": {"corporate_rate": 30},
    }
    out = compute_build_up_wacc(cfg, debt_to_value=0.5, cost_of_debt_pretax=0.08)
    assert out["tax_rate"] == pytest.approx(0.24)


def test_build_up_without_tax_keys_keeps_zero_fallback():
    cfg = {
        "wacc": {
            "mode": "build_up",
            "cost_of_equity": 0.14,
            "prudential_spread_bps": 100,
        },
        "tax": {},
    }
    out = compute_build_up_wacc(cfg, debt_to_value=0.5, cost_of_debt_pretax=0.08)
    assert out["tax_rate"] == 0.0


def test_capm_without_tax_keys_still_raises():
    with pytest.raises(ValueError, match="tax_rate"):
        compute_wacc_from_config({"wacc": {"mode": "capm", **CAPM}, "tax": {}})


@pytest.mark.parametrize(
    "tax",
    [
        {"corporate_tax_rate": 24.0},
        {"corporate_rate": 130},
        {"corporate_tax_rate_pct": 130},
    ],
)
def test_invalid_engine_tax_rate_fails_loud_in_wacc(tax):
    cfg = {
        "wacc": {
            "mode": "build_up",
            "cost_of_equity": 0.14,
            "prudential_spread_bps": 100,
        },
        "tax": tax,
    }
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        with pytest.raises(ValueError):
            compute_build_up_wacc(cfg, debt_to_value=0.5, cost_of_debt_pretax=0.08)
