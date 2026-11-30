from dataclasses import replace
from fractions import Fraction as F

import pytest

from docs.research.r1991_2021.method import Asset, Event, Interval, allocate, check

A = Asset(F(100), F(4, 5), F(1, 10), F(9, 10), F(20), F(9, 10), F(4, 5))
S = Interval(0, F(1), F(40), F(10), F(0), F(1), F(3), F(2), F(4))


def test_multi_interval_exact_energy() -> None:
    t = Interval(1, F(1), F(48), F(0), F(8), F(2), F(3), F(2), F(4))
    a, b = check(A, [S, t])
    assert (a.closing_dc, a.loss, b.closing_dc, b.loss) == (F(48), F(2), F(36), F(4))
    assert S.opening_dc + S.charge_ac == a.closing_dc + a.loss
    assert t.opening_dc == b.closing_dc + t.discharge_ac + b.loss


@pytest.mark.parametrize(
    "step",
    [
        replace(S, firming_dc=F(34), frequency_dc=F(0)),
        replace(S, charge_ac=F(20), absorption_dc=F(10)),
        replace(S, charge_ac=F(60)),
        replace(S, discharge_ac=F(1)),
        replace(S, auxiliary_dc=F(100)),
        replace(S, duration_hours=F(0)),
        replace(S, index=1),
    ],
)
def test_fail_closed(step: Interval) -> None:
    with pytest.raises(ValueError):
        check(A, [step])


def test_discontinuity_and_duplicate() -> None:
    with pytest.raises(ValueError):
        check(A, [S, replace(S, index=1)])
    with pytest.raises(ValueError):
        check(A, [S, S])


def test_allocation_invariance() -> None:
    e = [
        Event("cap", "USD", "capex", 101),
        Event("rev", "LKR", "revenue", 200),
        Event("op", "LKR", "opex", 31),
    ]
    a, b = allocate(e, {"A": 3000, "B": 7000})
    c, d = allocate(e, {"A": 8000, "B": 2000})
    assert a == c and b != d
    for key in a:
        assert b["A"][key] + b["B"][key] == a[key]
        assert d["A"][key] + d["B"][key] == a[key]


def test_duplicate_event_and_shares() -> None:
    e = Event("id", "USD", "capex", 10)
    with pytest.raises(ValueError):
        allocate([e, e], {"A": 5000, "B": 5000})
    with pytest.raises(ValueError):
        allocate([e], {"A": 6000, "B": 6000})
