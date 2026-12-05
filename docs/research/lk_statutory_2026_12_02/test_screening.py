from datetime import date
from fractions import Fraction as F

import pytest
from screening import (
    financial_cost_current_limit,
    import_value_and_cost,
    new_undertaking_eca_band,
)


def test_eca_exact_boundaries_and_effective_year():
    y = date(2026, 4, 1)
    assert new_undertaking_eca_band(F(250000), y, northern=False) is None
    assert new_undertaking_eca_band(F(25000001, 100), y, northern=True) == 1
    assert new_undertaking_eca_band(F(3000000), y, northern=True) == 1
    assert new_undertaking_eca_band(F(300000001, 100), y, northern=True) == 2
    assert new_undertaking_eca_band(F(100000000), y, northern=False) == 1
    assert new_undertaking_eca_band(F(100000001), y, northern=False) == F(3, 2)
    assert (
        new_undertaking_eca_band(F(1000000), date(2025, 4, 1), northern=False) is None
    )
    with pytest.raises(ValueError):
        new_undertaking_eca_band(F(1000000), date(2026, 1, 1), northern=False)


def test_financial_cost_limitation():
    assert financial_cost_current_limit(F(100), F(800), F(100)) == (50, 50)
    assert financial_cost_current_limit(F(100), F(200), F(100)) == (100, 0)
    with pytest.raises(ValueError):
        financial_cost_current_limit(F(100), F(0), F(100))


def test_import_valuation_no_vat_on_sscl_and_recovery():
    r = import_value_and_cost(
        F(1000), F(100), F(40), F(50), F(0), F(0), F(18, 100), F(25, 1000), F(1, 2)
    )
    assert r["tax_base"] == 1290
    assert r["vat"] == F(1161, 5)
    assert r["sscl"] == F(129, 4)
    assert r["recoverable_vat"] == F(1161, 10)
    assert r["gross_cash"] - r["recoverable_vat"] == r["cost_excluding_recoverable_vat"]
    with pytest.raises(ValueError):
        import_value_and_cost(
            F(1000), F(100), F(0), F(0), F(0), F(0), F(18, 100), F(25, 1000), F(2)
        )
