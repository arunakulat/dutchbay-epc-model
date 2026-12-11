"""Major-maintenance reserve account as a default-off scenario input (#1400 slice 2b).

``reserves.mmra`` declares major-maintenance events (operating year and USD cost) and
how many years before each event the reserve builds. The reserve ranks after senior
service, the DSRA, the balloon and senior-fee arrears, and ahead of distributions. An
event is paid from the reserve, then from the year's cash, then by a sponsor cash call.
Without ``reserves.mmra`` the waterfall, its rows and its summary are those before #1400.

``TEST-01`` oracles that did not originate in this change: hand-computed schedules on
five-year synthetic rows (service 100 a year, no lock-up, no DSRA), and the committed
lender case run without the block.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.mc.held_equity_returns import (
    BoundModelEvaluation,
    evaluate_held_equity_trial,
    freeze_held_model_financing,
)
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from analytics.three_statement import (
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from finance.equity_distribution_v14_hydra import (
    EquityDistributionConfig,
    build_equity_distribution_schedule,
    resolve_mmra_terms,
)

LENDER = str(
    Path(__file__).resolve().parents[2]
    / "scenarios"
    / "dutchbay_lendercase_2025Q4.yaml"
)
MMRA_ROW_FIELDS = {
    "mmra_spend_usd",
    "mmra_spend_from_reserve_usd",
    "mmra_spend_from_cash_usd",
    "mmra_spend_from_spv_cash_usd",
    "mmra_contribution_usd",
    "mmra_release_usd",
    "mmra_balance_usd",
}
LENDER_MMRA = {
    "mmra": {
        "funding_years": 3,
        "events": [
            {"operating_year": 10, "amount_usd": 6.0e6},
            {"operating_year": 18, "amount_usd": 9.0e6},
        ],
    }
}


def _schedule(
    cfads: Sequence[float],
    events: Tuple[Tuple[int, float], ...],
    funding_years: int,
    debt_result: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    cfg = EquityDistributionConfig(
        min_dscr_threshold=0.0,
        min_reserve_months=0,
        mmra_events=events,
        mmra_funding_years=funding_years,
    )
    rows = [
        {"year": year, "cf_pre_debt": cash, "debt_service_total": 100.0}
        for year, cash in enumerate(cfads, start=1)
    ]
    return build_equity_distribution_schedule(
        annual_rows=rows, debt_result=debt_result or {}, distribution_config=cfg
    )


def _column(schedule: List[Dict[str, Any]], key: str) -> List[float]:
    return [round(row[key], 9) for row in schedule]


def test_reserve_builds_evenly_and_pays_the_event() -> None:
    # 50 a year after service; 60 due in year 4, built over 3 years: 20 a year.
    schedule = _schedule([150.0] * 5, ((4, 60.0),), 3)
    assert _column(schedule, "mmra_contribution_usd") == [20, 20, 20, 0, 0]
    assert _column(schedule, "mmra_balance_usd") == [20, 40, 60, 0, 0]
    assert _column(schedule, "mmra_spend_from_reserve_usd") == [0, 0, 0, 60, 0]
    assert _column(schedule, "equity_distribution_usd") == [30, 30, 30, 50, 50]


def test_underfunded_reserve_leaves_the_rest_to_the_year_of_the_event() -> None:
    # Only 10 a year is left to build it, so 30 is held; the other 30 comes from year 4.
    schedule = _schedule([110.0, 110.0, 110.0, 150.0, 150.0], ((4, 60.0),), 3)
    assert _column(schedule, "mmra_balance_usd") == [10, 20, 30, 0, 0]
    assert _column(schedule, "mmra_spend_from_cash_usd") == [0, 0, 0, 30, 0]
    assert _column(schedule, "equity_distribution_usd") == [0, 0, 0, 20, 50]


def test_event_the_cash_cannot_meet_is_a_sponsor_cash_call() -> None:
    # One build year holds 50 of 100; year 4 has 20, so the sponsor is called for 30.
    schedule = _schedule([150.0, 150.0, 150.0, 120.0, 150.0], ((4, 100.0),), 1)
    assert _column(schedule, "mmra_contribution_usd") == [0, 0, 50, 0, 0]
    assert _column(schedule, "equity_distribution_usd") == [50, 50, 0, -30, 50]
    total = sum(_column(schedule, "equity_distribution_usd"))
    assert total == pytest.approx(sum([50, 50, 50, 20, 50]) - 100)


def test_overlapping_build_ups_add() -> None:
    # Events in years 3 and 4, each 30 over 2 years: targets 15, 45, 30, 0.
    schedule = _schedule([150.0] * 5, ((3, 30.0), (4, 30.0)), 2)
    assert _column(schedule, "mmra_balance_usd") == [15, 45, 30, 0, 0]
    assert _column(schedule, "equity_distribution_usd") == [35, 20, 35, 50, 50]


def test_event_beyond_the_horizon_is_refused() -> None:
    with pytest.raises(ValueError, match="beyond the 5 operating years"):
        _schedule([150.0] * 5, ((6, 60.0),), 3)


def test_cash_sweep_balloon_is_refused() -> None:
    with pytest.raises(ValueError, match="cash_sweep"):
        _schedule([150.0] * 5, ((4, 60.0),), 3, {"balloon_treatment": "cash_sweep"})


def test_no_reserve_publishes_no_fields() -> None:
    schedule = _schedule([150.0] * 5, (), 0)
    assert not MMRA_ROW_FIELDS & set(schedule[0])


# --- resolver -------------------------------------------------------------------------


def test_absent_block_is_not_declared() -> None:
    assert resolve_mmra_terms({}) == ((), 0, "not_declared")
    assert resolve_mmra_terms({"reserves": {}}) == ((), 0, "not_declared")


def test_declared_block_is_read_and_sorted() -> None:
    config = {
        "reserves": {
            "mmra": {
                "funding_years": 2.0,
                "events": [
                    {"operating_year": 18, "amount_usd": "9e6"},
                    {"operating_year": 10, "amount_usd": 6e6},
                ],
            }
        }
    }
    assert resolve_mmra_terms(config) == (
        ((10, 6.0e6), (18, 9.0e6)),
        2,
        "declared",
    )


@pytest.mark.parametrize(
    ("reserves", "match"),
    [
        ("yes", "reserves must be a mapping"),
        ({"mmra": None}, "reserves.mmra must be a mapping"),
        ({"mmra": {"funding_years": 3, "events": [], "fee": 1}}, "not modelled"),
        (
            {"mmra": {"events": [{"operating_year": 1, "amount_usd": 1}]}},
            "funding_years",
        ),
        ({"mmra": {"funding_years": 0, "events": []}}, "funding_years"),
        ({"mmra": {"funding_years": 31, "events": []}}, "funding_years"),
        ({"mmra": {"funding_years": True, "events": []}}, "funding_years"),
        ({"mmra": {"funding_years": 2}}, "non-empty list"),
        ({"mmra": {"funding_years": 2, "events": []}}, "non-empty list"),
        ({"mmra": {"funding_years": 2, "events": "x"}}, "non-empty list"),
        ({"mmra": {"funding_years": 2, "events": [5]}}, r"events\[0\] must be"),
        (
            {"mmra": {"funding_years": 2, "events": [{"operating_year": 1}]}},
            "amount_usd",
        ),
        (
            {
                "mmra": {
                    "funding_years": 2,
                    "events": [{"operating_year": 1, "amount_usd": 0}],
                }
            },
            "amount_usd",
        ),
        (
            {
                "mmra": {
                    "funding_years": 2,
                    "events": [{"operating_year": 1.5, "amount_usd": 1}],
                }
            },
            "operating_year",
        ),
        (
            {
                "mmra": {
                    "funding_years": 2,
                    "events": [{"operating_year": 1, "amount_usd": 1, "x": 1}],
                }
            },
            "not modelled",
        ),
        (
            {
                "mmra": {
                    "funding_years": 2,
                    "events": [
                        {"operating_year": 3, "amount_usd": 1},
                        {"operating_year": 3, "amount_usd": 2},
                    ],
                }
            },
            "repeats",
        ),
    ],
)
def test_malformed_block_is_refused(reserves: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        resolve_mmra_terms({"reserves": reserves})


# --- pipeline -------------------------------------------------------------------------


def _lender(with_mmra: bool) -> Dict[str, Any]:
    config = dict(load_scenario_config(LENDER))
    if with_mmra:
        config["reserves"] = copy.deepcopy(LENDER_MMRA)
    return config


def _evaluate(config: Dict[str, Any]) -> Dict[str, Any]:
    result = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), return_full_result=True
    )
    assert isinstance(result, dict)
    return result


def test_lender_case_without_the_block_is_unchanged() -> None:
    equity = _evaluate(_lender(False))["equity_distribution"]
    assert not MMRA_ROW_FIELDS & set(equity["annual_distributions"][0])
    assert not any("mmra" in key for key in equity["equity_summary"])


def test_lender_case_with_a_reserve_pays_every_event_and_ties_out() -> None:
    config = _lender(True)
    result = _evaluate(config)
    base = _evaluate(_lender(False))["equity_distribution"]
    equity = result["equity_distribution"]
    summary = equity["equity_summary"]
    assert summary["total_mmra_spend_usd"] == pytest.approx(15.0e6)
    assert summary["total_mmra_contribution_usd"] + summary[
        "total_mmra_spend_from_cash_usd"
    ] == pytest.approx(15.0e6)

    def total(rows: List[Dict[str, Any]]) -> float:
        return sum(
            r["equity_distribution_usd"] + r["wht_on_dividends_usd"] for r in rows
        )

    # The maintenance is a real cost: cash to equity before dividend WHT falls by
    # exactly its amount.
    assert total(base["annual_distributions"]) - total(
        equity["annual_distributions"]
    ) == pytest.approx(15.0e6, rel=1e-9)
    statements = build_three_statement_from_run(result, config)
    assert statements is not None and statements.tie_outs is not None
    assert statements.tie_outs.all_pass, statements.tie_outs
    # The #1896 verifier rolls the SPV cash with the reserve's spend and counts its
    # balance as reserve cash, the same way the statements do.
    verify_three_statement_waterfall_tieout(statements, equity)


def test_held_financing_refuses_a_reserve() -> None:
    config = _lender(True)
    evaluation = _evaluate(config)
    with pytest.raises(ValueError, match="major-maintenance reserve"):
        freeze_held_model_financing(base_config=config, base_evaluation=evaluation)


# --- #2312 review findings (F-MMRA-02/03, A-MMRA-01/02/03) ----------------------------


def test_block_under_financing_terms_reserves_is_read() -> None:
    """A-MMRA-02: the scenarios keep reserve terms under Financing_Terms.reserves."""
    nested = {"Financing_Terms": {"reserves": {"dsra_months": 6, **LENDER_MMRA}}}
    assert resolve_mmra_terms(nested) == (((10, 6.0e6), (18, 9.0e6)), 3, "declared")
    both = {**nested, "reserves": copy.deepcopy(LENDER_MMRA)}
    with pytest.raises(ValueError, match="both"):
        resolve_mmra_terms(both)
    bad = {"Financing_Terms": {"reserves": {"mmra": {"funding_years": 0}}}}
    with pytest.raises(ValueError, match="Financing_Terms.reserves.mmra"):
        resolve_mmra_terms(bad)


def test_lender_case_reads_the_nested_block() -> None:
    config = dict(load_scenario_config(LENDER))
    config["Financing_Terms"] = copy.deepcopy(dict(config["Financing_Terms"]))
    config["Financing_Terms"].setdefault("reserves", {})
    config["Financing_Terms"]["reserves"] = {
        **dict(config["Financing_Terms"]["reserves"]),
        **copy.deepcopy(LENDER_MMRA),
    }
    summary = _evaluate(config)["equity_distribution"]["equity_summary"]
    assert summary["total_mmra_spend_usd"] == pytest.approx(15.0e6)


@pytest.mark.parametrize(
    "block",
    [{"funding_years": 0, "events": []}, {"funding_years": 2}, "yes"],
)
def test_strict_preflight_refuses_a_malformed_block(block: Any) -> None:
    """A-MMRA-01: schema_guard delegates to the waterfall's own resolver."""
    config = _lender(False)
    config["reserves"] = {"mmra": block}
    with pytest.raises(ConfigValidationError, match="reserves.mmra"):
        validate_config_for_v14(config, "bad_mmra.yaml", ["cashflow", "debt"])


def test_held_trial_that_adds_a_reserve_is_refused_up_front() -> None:
    """F-MMRA-02 / A-MMRA-03: refused at the held-terms check, not at cash conservation."""
    base = _lender(False)
    held = freeze_held_model_financing(
        base_config=base, base_evaluation=_evaluate(base)
    )
    overrides = {"reserves": copy.deepcopy(LENDER_MMRA)}
    trial_full = evaluate_with_overrides(
        raw_config=copy.deepcopy(base),
        overrides=overrides,
        return_full_result=True,
    )
    assert isinstance(trial_full, dict)
    with pytest.raises(ValueError, match="trial.*major-maintenance reserve"):
        evaluate_held_equity_trial(
            base_config=base,
            held_financing=held,
            trial=BoundModelEvaluation("mmra_trial", overrides, trial_full, index=0),
        )


def test_trapped_cash_funds_the_reserve_before_release() -> None:
    """F-MMRA-03: lock-up at DSCR 1.30, service 100, event of 100 in year 4 built over
    two years (target 50 at the end of year 2, 100 at the end of year 3).

    Year 1: 125 -> DSCR 1.25, locked: 25 trapped (no reserve needed yet).
    Year 2: 140 -> cured. 40 of cash tops up to 40, then 10 from the trapped 25; the
            other 15 is released to equity.
    Year 3: 150 -> 50 tops up to 100; 0 to equity.
    Year 4: 150 -> the reserve pays the event; 50 to equity.
    """
    cfg = EquityDistributionConfig(
        min_dscr_threshold=1.30,
        min_reserve_months=0,
        mmra_events=((4, 100.0),),
        mmra_funding_years=2,
    )
    rows = [
        {"year": y, "cf_pre_debt": c, "debt_service_total": 100.0}
        for y, c in enumerate([125.0, 140.0, 150.0, 150.0], start=1)
    ]
    schedule = build_equity_distribution_schedule(
        annual_rows=rows, debt_result={}, distribution_config=cfg
    )
    assert _column(schedule, "mmra_contribution_usd") == pytest.approx(
        [0.0, 50.0, 50.0, 0.0]
    )
    assert _column(schedule, "mmra_balance_usd") == pytest.approx(
        [0.0, 50.0, 100.0, 0.0]
    )
    assert _column(schedule, "equity_distribution_usd") == pytest.approx(
        [0.0, 15.0, 0.0, 50.0]
    )


def test_trapped_cash_meets_an_event_before_a_cash_call() -> None:
    """F-MMRA-03: an event with no reserve built (funding_years 1, event in year 2 that
    the year-1 lock-up already trapped cash for) is paid from trapped cash first."""
    cfg = EquityDistributionConfig(
        min_dscr_threshold=1.30,
        min_reserve_months=0,
        mmra_events=((3, 60.0),),
        mmra_funding_years=1,
    )
    # Year 1 locked: 20 trapped. Year 2 locked (DSCR 1.0): reserve target 60 for the end
    # of year 2, cash 0, so 20 trapped goes in. Year 3 (cash 0): the reserve pays 20, the
    # remaining 40 is a cash call.
    rows = [
        {"year": y, "cf_pre_debt": c, "debt_service_total": 100.0}
        for y, c in enumerate([120.0, 100.0, 100.0], start=1)
    ]
    schedule = build_equity_distribution_schedule(
        annual_rows=rows, debt_result={}, distribution_config=cfg
    )
    assert _column(schedule, "mmra_contribution_usd") == pytest.approx([0.0, 20.0, 0.0])
    assert _column(schedule, "mmra_spend_from_cash_usd") == pytest.approx(
        [0.0, 0.0, 40.0]
    )
    assert _column(schedule, "equity_distribution_usd") == pytest.approx(
        [0.0, 0.0, -40.0]
    )


def test_declaring_a_reserve_leaves_a_bullet_balloon_cash_call_alone() -> None:
    """D-MMRA-R3C-01: the SPV-cash draw is capped at the MMRA's own shortfall.

    Year 2 has a 50 bullet balloon and only 10 of cash, a 40 sponsor cash call, while 20
    of year-1 cash sits trapped by the lock-up. A 5 event in year 2, fully pre-funded by
    the reserve, must not pay any of that balloon from the trapped cash.
    """

    def run(events: Tuple[Tuple[int, float], ...]) -> List[Dict[str, Any]]:
        cfg = EquityDistributionConfig(
            min_dscr_threshold=1.30,
            min_reserve_months=0,
            mmra_events=events,
            mmra_funding_years=1,
        )
        rows = [
            {"year": 1, "cf_pre_debt": 120.0, "debt_service_total": 100.0},
            {
                "year": 2,
                "cf_pre_debt": 110.0,
                "debt_service_total": 100.0,
                "balloon_resolution": 50.0,
            },
            {"year": 3, "cf_pre_debt": 110.0, "debt_service_total": 100.0},
        ]
        return build_equity_distribution_schedule(
            annual_rows=rows,
            debt_result={"balloon_treatment": "bullet"},
            distribution_config=cfg,
        )

    without = run(())
    with_mmra = run(((2, 5.0),))
    assert _column(without, "equity_distribution_usd") == pytest.approx(
        [0.0, -40.0, 30.0]
    )
    # The same 40 cash call; the reserve's 5 comes out of the trapped cash at the end.
    assert _column(with_mmra, "equity_distribution_usd") == pytest.approx(
        [0.0, -40.0, 25.0]
    )
    assert _column(with_mmra, "mmra_spend_from_reserve_usd") == pytest.approx(
        [0.0, 5.0, 0.0]
    )
    assert _column(with_mmra, "mmra_spend_from_spv_cash_usd") == [0.0, 0.0, 0.0]
