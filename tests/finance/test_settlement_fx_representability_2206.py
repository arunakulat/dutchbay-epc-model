"""Fail-closed floating-point boundary for exact dated settlement FX."""

from datetime import date
from fractions import Fraction

import pytest

from finance.shared_bess_funding import SettlementFX


@pytest.mark.parametrize("rate", [Fraction(10**400), Fraction(1, 10**400)])
def test_unrepresentable_positive_quote_refused(rate: Fraction) -> None:
    with pytest.raises(ValueError, match="nonfinite dated FX|unrepresentable dated FX"):
        SettlementFX(date(2026, 1, 1), rate, "synthetic")


@pytest.mark.parametrize(
    "rate",
    [
        Fraction(601, 2),
        Fraction(1, 2**1074),
        Fraction.from_float(float.fromhex("0x1.fffffffffffffp+1023")),
    ],
)
def test_representable_quote_retains_exact_fraction(rate: Fraction) -> None:
    quote = SettlementFX(date(2026, 1, 1), rate, "synthetic")
    assert quote.lkr_per_usd is rate
    assert quote.payload()["lkr_per_usd"] == str(rate)
