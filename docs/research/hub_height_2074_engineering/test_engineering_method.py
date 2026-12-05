"""Synthetic geometric, evidence and cost controls (not a real design)."""

from dataclasses import replace
from decimal import Decimal

import pytest
from engineering_method import (
    Check,
    CostLine,
    Geometry,
    Status,
    compare_capex,
    evaluate_engineering,
)

G = Geometry("t1", "datum", 120.0, 160.0, 10.0, 5.0, 2.0, 25.0, 202.0, "test")
EXTERNAL = (Check("loads", Status.PASS, "fixture", "fixture"),)
BASE = (
    CostLine("t1", "tower", "USD", "same-date", Decimal("100"), "fixture"),
    CostLine("shared", "crane", "LKR", "same-date", Decimal("40"), "fixture"),
)
NEW = (replace(BASE[0], amount=Decimal("130")), replace(BASE[1], amount=Decimal("35")))
SCOPE = (("t1", "tower"), ("shared", "crane"))


def evaluate(g: Geometry = G, external: tuple[Check, ...] = EXTERNAL) -> Status:
    return evaluate_engineering(
        geometry=(g,),
        expected_turbines=("t1",),
        datum_id="datum",
        required_external=("loads",),
        external=external,
    ).status


def test_exact_clearance_and_tip_boundary() -> None:
    # 120-10-80-5=25; 120+80+2=202.
    assert evaluate() is Status.PASS
    assert evaluate(replace(G, hub_m=119.0)) is Status.FAIL
    assert evaluate(replace(G, hub_m=121.0)) is Status.FAIL


def test_external_blocked_and_fail_precedence() -> None:
    blocked = (replace(EXTERNAL[0], status=Status.BLOCKED),)
    assert evaluate(external=blocked) is Status.BLOCKED
    assert evaluate(replace(G, hub_m=119.0), blocked) is Status.FAIL


def test_external_check_cannot_be_omitted() -> None:
    with pytest.raises(ValueError, match="coverage"):
        evaluate(external=())


def test_datum_and_invalid_geometry() -> None:
    with pytest.raises(ValueError, match="datum"):
        evaluate(replace(G, datum_id="different"))
    with pytest.raises(ValueError, match="invalid geometry"):
        evaluate(replace(G, downward_allowance_m=float("nan")))


def test_currency_specific_cost_deltas() -> None:
    rows = compare_capex(
        baseline=BASE, candidate=NEW, expected_scope=SCOPE, price_basis_id="same-date"
    )
    assert [(x.currency, x.delta) for x in rows] == [
        ("LKR", Decimal("-5")),
        ("USD", Decimal("30")),
    ]
    assert rows[1].baseline == Decimal("100")
    assert rows[1].candidate == Decimal("130")


@pytest.mark.parametrize(
    "new, pattern",
    [
        ((NEW[0], NEW[0]), "duplicate"),
        ((NEW[0],), "scope"),
        ((replace(NEW[0], price_basis_id="old"), NEW[1]), "price basis"),
        ((replace(NEW[0], currency="LKR"), NEW[1]), "currency changed"),
        ((replace(NEW[0], amount=Decimal("NaN")), NEW[1]), "invalid cost"),
        ((replace(NEW[0], amount=Decimal("-1")), NEW[1]), "invalid cost"),
    ],
)
def test_cost_negative_controls(new: tuple[CostLine, ...], pattern: str) -> None:
    with pytest.raises(ValueError, match=pattern):
        compare_capex(
            baseline=BASE,
            candidate=new,
            expected_scope=SCOPE,
            price_basis_id="same-date",
        )
