"""Per-tranche currency of denomination and repayment (#2295 T7, slice 3).

Before T7 every tranche shared the USD model numeraire: the "LKR" tranche was a USD amount
carrying the LKR interest rate. ``Financing_Terms.tranche_currency`` now lets a scenario
denominate and repay the LKR tranche in LKR. The tranche is converted to LKR at the first
operating year's ``fx_rate``, keeps the repayment profile the engine builds, accrues its LKR
rate on its LKR balance, and has each period's service converted to USD at that period's
rate. The balance's USD value moves with the rate, which the three statements book as a
non-cash translation gain or loss. Default-off: undeclared, nothing changes.

``TEST-01`` oracles that did not originate in this change: a hand-computed two-period LKR
facility (rates 100 then 110 LKR/USD), the three-statement tie-outs (balance sheet, cash
flow, retained earnings, debt retirement), and the committed lender case run without the
key.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.three_statement import build_three_statement_from_run
from finance.debt_v14 import (
    fx_by_debt_period,
    native_lkr_schedule,
    resolve_tranche_currency,
)

LENDER = str(
    Path(__file__).resolve().parents[2]
    / "scenarios"
    / "dutchbay_lendercase_2025Q4.yaml"
)
NATIVE_LKR = {"LKR": {"denomination": "LKR", "repayment_currency": "LKR"}}


# --- resolver -------------------------------------------------------------------------


def test_undeclared_tranches_stay_on_the_usd_numeraire() -> None:
    resolved = resolve_tranche_currency({"Financing_Terms": {}})
    assert {
        name: (tc.denomination, tc.repayment_currency, tc.source)
        for name, tc in resolved.items()
    } == {
        "LKR": ("USD", "USD", "not_declared"),
        "USD": ("USD", "USD", "not_declared"),
        "DFI": ("USD", "USD", "not_declared"),
    }
    assert not resolved["LKR"].native_lkr


def test_declared_lkr_tranche_is_native() -> None:
    resolved = resolve_tranche_currency(
        {
            "Financing_Terms": {
                "tranche_currency": {
                    "lkr": {"denomination": "lkr", "repayment_currency": " LKR "}
                }
            }
        }
    )
    assert resolved["LKR"].native_lkr
    assert resolved["LKR"].source == "Financing_Terms.tranche_currency.lkr"
    assert resolved["USD"].source == "not_declared"


@pytest.mark.parametrize(
    ("block", "match"),
    [
        (None, "non-empty mapping"),
        ({}, "non-empty mapping"),
        ("LKR", "non-empty mapping"),
        (
            {"EUR": {"denomination": "USD", "repayment_currency": "USD"}},
            "unknown tranche",
        ),
        ({"LKR": "LKR"}, "must be a mapping"),
        ({"LKR": {"denomination": "LKR"}}, "repayment_currency must be one of"),
        (
            {"LKR": {"denomination": "EUR", "repayment_currency": "EUR"}},
            "denomination must be one of",
        ),
        ({"LKR": {"denomination": "LKR", "repayment_currency": "USD"}}, "not modelled"),
        ({"USD": {"denomination": "LKR", "repayment_currency": "LKR"}}, "not modelled"),
        ({"DFI": {"denomination": "USD", "repayment_currency": "LKR"}}, "not modelled"),
        (
            {
                "LKR": {
                    "denomination": "LKR",
                    "repayment_currency": "LKR",
                    "hedge": True,
                }
            },
            "not modelled",
        ),
        (
            {
                "LKR": {"denomination": "LKR", "repayment_currency": "LKR"},
                "lkr": {"denomination": "USD", "repayment_currency": "USD"},
            },
            "declared twice",
        ),
    ],
)
def test_malformed_or_unmodelled_terms_are_refused(block: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match) as excinfo:
        resolve_tranche_currency({"Financing_Terms": {"tranche_currency": block}})
    assert "Financing_Terms.tranche_currency" in str(excinfo.value)


# --- the conversion, by hand ----------------------------------------------------------


def test_native_schedule_oracle_by_hand() -> None:
    # USD 100 principal, LKR rate 10%. One construction period, then two operating
    # periods at 100 and 110 LKR/USD, repaying half the principal each, and one later
    # period at 121 with nothing left to pay.
    schedule = [(0.0, 0.0, 0.0), (10.0, 50.0, 60.0), (5.0, 50.0, 55.0)]
    fx = [None, 100.0, 110.0, 121.0]
    out, opening, closing, detail = native_lkr_schedule(schedule, 100.0, 0.10, fx)
    # LKR 10,000. Period 1: interest 1,000 and principal 5,000 LKR at 100 -> 10 and 50.
    # Period 2: interest 500 and principal 5,000 LKR at 110 -> 4.5454.. and 45.4545..
    assert out[0] == (0.0, 0.0, 0.0)
    assert out[1] == pytest.approx((10.0, 50.0, 60.0))
    assert out[2] == pytest.approx((500 / 110, 5000 / 110, 5500 / 110))
    assert out[3] == (0.0, 0.0, 0.0)
    assert opening == pytest.approx([100.0, 100.0, 5000 / 110, 0.0])
    assert closing == pytest.approx([100.0, 50.0, 0.0, 0.0])
    # The LKR balance worth 50 at 100 is worth 45.4545.. at 110: a 4.5454.. gain.
    assert detail["fx_translation_usd_by_period"] == pytest.approx(
        [0.0, 0.0, 50.0 - 5000 / 110, 0.0]
    )
    assert detail["principal_lkr"] == pytest.approx(10_000.0)
    assert detail["interest_lkr_total"] == pytest.approx(1_500.0)
    assert detail["conversion_fx_lkr_per_usd"] == 100.0
    # USD repaid plus translation retires the whole USD principal.
    repaid = sum(row[1] for row in out)
    assert repaid + detail["fx_translation_total_usd"] == pytest.approx(100.0)


def test_fx_by_period_uses_rows_bridge_and_tail() -> None:
    rows = [{"fx_rate": 300.0}, {"fx_rate": 330.0}]
    row_map = [
        {"annual_row_index": 0, "debt_period": 3},
        {"annual_row_index": 1, "debt_period": 4},
    ]
    # Periods 0-1 construction, 2 the bridge, 3-4 rows, 5 after the last row.
    assert fx_by_debt_period(rows, row_map, 6, bridge_debt_period=2) == [
        None,
        None,
        300.0,
        300.0,
        330.0,
        330.0,
    ]
    assert fx_by_debt_period(rows, row_map, 6)[2] is None


@pytest.mark.parametrize("bad", [None, 0.0, -1.0, float("nan"), "x", True])
def test_fx_by_period_refuses_a_bad_rate(bad: Any) -> None:
    with pytest.raises(ValueError, match="fx_rate"):
        fx_by_debt_period(
            [{"fx_rate": bad}], [{"annual_row_index": 0, "debt_period": 1}], 2
        )


# --- pipeline -------------------------------------------------------------------------


def _lender(*, native: bool, treatment: str = "amortize") -> Dict[str, Any]:
    config = copy.deepcopy(dict(load_scenario_config(LENDER)))
    config["Financing_Terms"]["balloon_treatment"] = treatment
    if native:
        config["Financing_Terms"]["tranche_currency"] = copy.deepcopy(NATIVE_LKR)
    return config


def _run(config: Dict[str, Any]) -> Dict[str, Any]:
    result = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), return_full_result=True
    )
    assert isinstance(result, dict)
    return result


def test_default_run_publishes_no_currency_terms() -> None:
    debt = _run(_lender(native=False, treatment="refinance"))["debt_result"]
    assert "tranche_currency" not in debt


def test_lender_case_with_an_lkr_tranche_ties_out() -> None:
    config = _lender(native=True)
    result = _run(config)
    debt = result["debt_result"]
    lkr = debt["tranche_currency"]["LKR"]
    assert lkr["denomination"] == "LKR" and lkr["repayment_currency"] == "LKR"
    rows = result["annual_rows"]
    assert lkr["conversion_fx_lkr_per_usd"] == pytest.approx(rows[0]["fx_rate"])
    assert lkr["principal_lkr"] == pytest.approx(
        lkr["principal_usd_at_conversion"] * lkr["conversion_fx_lkr_per_usd"]
    )
    # The scenario's LKR weakens every year, so the LKR balance loses USD value.
    assert rows[-1]["fx_rate"] > rows[0]["fx_rate"]
    assert lkr["fx_translation_total_usd"] > 0.0
    assert debt["tranche_currency"]["USD"]["source"] == "not_declared"
    statements = build_three_statement_from_run(result, config)
    assert statements is not None and statements.tie_outs is not None
    assert statements.tie_outs.all_pass, statements.tie_outs


def test_lkr_tranche_costs_less_usd_service_when_the_lkr_weakens() -> None:
    base = _run(_lender(native=False))["debt_result"]
    native = _run(_lender(native=True))["debt_result"]
    assert sum(native["debt_service_total"]) < sum(base["debt_service_total"])
    assert native["min_dscr"] >= base["min_dscr"] - 1e-9


def test_lkr_balloon_is_refused() -> None:
    with pytest.raises(Exception, match="amortise fully"):
        _run(_lender(native=True, treatment="refinance"))
