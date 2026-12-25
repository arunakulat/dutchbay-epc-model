"""ARCH-01 (#2697): the equity share of the capital structure is derived, not a literal."""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.contracts_v14 import WaccComponents
from analytics.pipeline_v14_enhanced import _build_wacc_contract, run_v14_pipeline
from finance.wacc_v14 import compute_wacc_from_config

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("debt", [0.0, 0.6, 0.75, 1.0])
def test_equity_is_the_rest_of_the_capital_structure(debt: float) -> None:
    made = WaccComponents(mode="capm", wacc_nominal=0.1, target_debt_to_value=debt)
    assert made.target_equity_to_value == pytest.approx(1 - debt)
    contract = _build_wacc_contract({"wacc_nominal": 0.1, "target_debt_to_value": debt})
    assert contract is not None
    assert contract.base.target_equity_to_value == pytest.approx(1 - debt)


def test_shares_that_do_not_sum_to_one_are_refused() -> None:
    """The former literal gave a 70% debt project a 100% equity share."""
    with pytest.raises(ValueError, match="must sum to 1, got 0.7 and 1.0"):
        WaccComponents(
            mode="capm",
            wacc_nominal=0.1,
            target_debt_to_value=0.7,
            target_equity_to_value=1.0,
        )


def test_a_stated_discount_rate_has_no_debt_share() -> None:
    out = compute_wacc_from_config(
        {"wacc": {"mode": "fixed", "discount_rate": 0.1, "prudential_spread_bps": 0}}
    )
    assert out["target_debt_to_value"] == 0
    assert out["target_equity_to_value"] == 1


@pytest.mark.parametrize(
    "name",
    [
        "dutchbay_lendercase_2025Q4",
        "blue_whale_wind_lot5b_2026",
        "nso250_ltl_unit_base",
    ],
)
def test_a_project_with_debt_shows_the_rest_as_equity(name: str) -> None:
    result = run_v14_pipeline(str(ROOT / "scenarios" / f"{name}.yaml"))
    base = result["scenario_result"]["wacc"]["base"]
    assert 0 < base["target_debt_to_value"] < 1
    assert base["target_debt_to_value"] + base[
        "target_equity_to_value"
    ] == pytest.approx(1)
