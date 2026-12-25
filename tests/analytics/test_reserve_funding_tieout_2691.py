"""#2691: the statements tie to the waterfall for every way of funding the debt reserve.

Four committed scenarios from three projects (two wind sites and one battery) are each run
with every funding form, so the rule cannot hold for one project only.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Mapping, Tuple

import pytest

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from analytics.three_statement import (
    ThreeStatementResult,
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)

SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "scenarios"
SCENARIOS = (
    "dutchbay_lendercase_2025Q4",
    "blue_whale_wind_lot5b_2026",
    "blue_whale_hybrid_lot5b_2026",
    "nso250_ltl_unit_base",
)
# A letter of credit costs a fee; this rate is a test value, not a quotation.
TERMS: Dict[str, Dict[str, Any]] = {
    "build_from_cfads": {},
    "cash_at_close": {},
    "letter_of_credit": {"lc_fee_pct": 0.015},
}


def _run(scenario: str, form: str) -> Tuple[ThreeStatementResult, Mapping[str, Any]]:
    config = copy.deepcopy(
        dict(load_scenario_config(str(SCENARIOS_DIR / f"{scenario}.yaml")))
    )
    terms = config["Financing_Terms"]
    # The cash sweep refuses a letter of credit, so every form uses the same treatment here.
    terms["balloon_treatment"] = "amortize"
    terms["dsra"] = {"funding_form": form, **TERMS[form]}
    result = run_v14_pipeline(copy.deepcopy(config))
    statements = build_three_statement_from_run(
        result, evaluated_scenario_config(config)
    )
    assert statements is not None
    return statements, result


@pytest.mark.parametrize("form", sorted(TERMS))
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_funding_form_ties_out(scenario: str, form: str) -> None:
    statements, result = _run(scenario, form)
    equity = result["equity_distribution"]
    verify_three_statement_waterfall_tieout(statements, equity)

    funding = result["debt_result"]["funding"]
    paid_at_close = float(funding["initial_dsra_usd"])
    first = statements.cash_flow[0]
    opening = first.closing_cash - first.net_change_in_cash
    if form == "cash_at_close":
        assert paid_at_close > 0.0
        assert opening == pytest.approx(paid_at_close, abs=1e-2)
        verify_three_statement_waterfall_tieout(
            statements, equity, opening_cash=paid_at_close
        )
        # An opening that disagrees with the statements is still refused.
        with pytest.raises(ValueError, match="start of year 1"):
            verify_three_statement_waterfall_tieout(
                statements, equity, opening_cash=0.0
            )
    else:
        assert opening == pytest.approx(0.0, abs=1e-2)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_statements_that_leave_out_the_reserve_paid_at_close_still_fail(
    scenario: str,
) -> None:
    """Statements built without the reserve paid at close do not pass on their own word."""
    statements, result = _run(scenario, "cash_at_close")
    paid_at_close = float(result["debt_result"]["funding"]["initial_dsra_usd"])
    first = statements.cash_flow[0]
    without = replace(
        statements,
        cash_flow=[
            replace(
                row,
                closing_cash=row.closing_cash - paid_at_close,
                reserve_movement=row.reserve_movement
                + (paid_at_close if row is first else 0.0),
            )
            for row in statements.cash_flow
        ],
        balance_sheet=[
            replace(row, cash=row.cash - paid_at_close)
            for row in statements.balance_sheet
        ],
    )
    with pytest.raises(ValueError):
        verify_three_statement_waterfall_tieout(without, result["equity_distribution"])
