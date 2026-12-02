from fractions import Fraction as F
from typing import Any

import pytest

from docs.research.r1991_2011.method import stress, synthetic_cfads

BASE: dict[str, Any] = {
    "annual_row_debt_period_map": [
        {"annual_row_index": 0, "debt_period": 0, "cfads_usd": 100.0},
        {"annual_row_index": 1, "debt_period": 1, "cfads_usd": 100.0},
    ],
    "debt_service_total": [60.0, 60.0],
    "senior_fee_usd": [0.0, 0.0],
    "bridge_debt_period": None,
}


def row(cash: tuple[F, ...]) -> dict[str, Any]:
    return {
        "annual_row_debt_period_map": [
            {"annual_row_index": i, "cfads_usd": float(v)} for i, v in enumerate(cash)
        ]
    }


def test_tax_basis_crosses_covenant() -> None:
    own = synthetic_cfads([F(100), F(100)], [F(30), F(30)], F(3, 10))
    held = synthetic_cfads([F(100), F(100)], [F(10), F(10)], F(3, 10))
    assert own == (F(79), F(79)) and held == (F(73), F(73))
    assert stress(BASE, [row(own)], 1.3) == 0
    assert stress(BASE, [row(held)], 1.3) == 1


def test_loss_carryforward_and_no_tax() -> None:
    cash = [F(-20), F(100), F(100)]
    assert synthetic_cfads(cash, [F(10), F(10), F(10)], F(3, 10)) == (
        F(-20),
        F(82),
        F(73),
    )
    assert synthetic_cfads(cash, [F(10)] * 3, F(0)) == tuple(cash)


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), True])
def test_no_surviving_subset(bad: Any) -> None:
    valid = row((F(100), F(20)))
    incomplete = {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "cfads_usd": 100},
            {"annual_row_index": 1, "cfads_usd": bad},
        ]
    }
    assert stress(BASE, [valid, incomplete], 1.3) is None
    assert stress(BASE, [valid], 1.3) == 1
