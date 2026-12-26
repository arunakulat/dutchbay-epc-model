"""Dual historical/forward lock-up tests and a multi-year cure (#1400 Part B slice 2a).

A lender term sheet can lock distributions on the historical DSCR (the year just ended),
on the forward DSCR (the next twelve months, projected), or on both, and can require more
than one passing year before trapped cash is released. Before #1400 the waterfall tested
the historical DSCR only and released on the first passing year.

``equity_distribution.lockup_tests`` and ``equity_distribution.lockup_cure_periods`` are
default-off: when neither is declared the waterfall, its rows and its summary are those
before #1400.

``TEST-01`` oracles that did not originate in this change: hand-computed schedules on
six- and seven-year synthetic rows (service 100 a year, threshold 1.30), and the
committed lender case run with the terms left undeclared.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest
from pydantic_core import ValidationError

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.mc.held_equity_returns import (
    BoundModelEvaluation,
    evaluate_held_equity_trial,
    freeze_held_model_financing,
)
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.equity_distribution_v14_hydra import (
    LOCKUP_TESTS,
    EquityDistributionConfig,
    build_equity_distribution_schedule,
    resolve_equity_lockup_terms,
)

LENDER = (
    Path(__file__).resolve().parents[2]
    / "scenarios"
    / "dutchbay_lendercase_2025Q4.yaml"
)
NEW_ROW_FIELDS = {
    "forward_dscr",
    "lockup_historical_breach",
    "lockup_forward_breach",
    "lockup_cure_pending",
}
NEW_SUMMARY_FIELDS = {
    "lockup_tests",
    "lockup_cure_periods",
    "lockup_cure_pending_years",
}


def _rows(cfads: Sequence[float]) -> List[Dict[str, Any]]:
    return [
        {"year": year, "cf_pre_debt": cash, "debt_service_total": 100.0}
        for year, cash in enumerate(cfads, start=1)
    ]


def _distributions(
    cfads: Sequence[float], tests: Sequence[str], cure: int
) -> List[float]:
    cfg = EquityDistributionConfig(
        min_dscr_threshold=1.30,
        min_reserve_months=0,
        lockup_tests=tuple(tests),
        lockup_cure_periods=cure,
    )
    schedule = build_equity_distribution_schedule(
        annual_rows=_rows(cfads), debt_result={}, distribution_config=cfg
    )
    return [round(row["equity_distribution_usd"], 9) for row in schedule]


# DSCR 1.4, 1.2, 1.4, 1.4, 1.4, 1.4; cash after service 40, 20, 40, 40, 40, 40.
SIX_YEARS = (140.0, 120.0, 140.0, 140.0, 140.0, 140.0)


@pytest.mark.parametrize(
    ("tests", "cure", "expected"),
    [
        # Before #1400: year 2 traps 20, year 3 releases it with its own 40.
        (("historical",), 1, [40, 0, 60, 40, 40, 40]),
        # Forward: year 1 looks ahead to year 2's 1.2 and locks its 40 too.
        (("historical", "forward"), 1, [0, 0, 100, 40, 40, 40]),
        # Two-year cure: year 3 passes but is still locked; year 4 releases 60 + 40.
        (("historical",), 2, [40, 0, 0, 100, 40, 40]),
        # Both: years 1 and 2 breach, year 3 is the first cure year, year 4 releases.
        (("historical", "forward"), 2, [0, 0, 0, 140, 40, 40]),
        # Forward only: year 1 breaches on year 2's coverage; year 2's own 1.2 is not tested.
        (("forward",), 1, [0, 60, 40, 40, 40, 40]),
    ],
)
def test_lockup_oracle_by_hand(
    tests: Sequence[str], cure: int, expected: List[float]
) -> None:
    assert _distributions(SIX_YEARS, tests, cure) == expected
    assert sum(expected) == pytest.approx(sum(c - 100.0 for c in SIX_YEARS))


def test_breach_during_cure_restarts_it() -> None:
    # DSCR 1.4, 1.2, 1.4, 1.2, 1.4, 1.4, 1.4 with a two-year cure: year 4 breaches in
    # the middle of the cure, so the count restarts and only year 6 releases.
    cfads = (140.0, 120.0, 140.0, 120.0, 140.0, 140.0, 140.0)
    assert _distributions(cfads, ("historical",), 2) == [40, 0, 0, 0, 0, 160, 40]


def test_rows_mark_each_test_and_the_cure() -> None:
    cfg = EquityDistributionConfig(
        min_dscr_threshold=1.30,
        min_reserve_months=0,
        lockup_tests=("historical", "forward"),
        lockup_cure_periods=2,
    )
    schedule = build_equity_distribution_schedule(
        annual_rows=_rows(SIX_YEARS), debt_result={}, distribution_config=cfg
    )
    assert [row["lockup_forward_breach"] for row in schedule] == [
        True,
        False,
        False,
        False,
        False,
        False,
    ]
    assert [row["lockup_historical_breach"] for row in schedule] == [
        False,
        True,
        False,
        False,
        False,
        False,
    ]
    assert [row["lockup_cure_pending"] for row in schedule] == [
        False,
        False,
        True,
        False,
        False,
        False,
    ]
    assert schedule[0]["forward_dscr"] == pytest.approx(1.2)
    # The last year has no next serviced year, so it has nothing to test forward.
    assert schedule[-1]["forward_dscr"] is None
    assert [row["covenant_locked"] for row in schedule] == [
        True,
        True,
        True,
        False,
        False,
        False,
    ]


def test_forward_test_skips_a_next_year_without_service() -> None:
    rows = _rows((140.0, 140.0))
    rows.append({"year": 3, "cf_pre_debt": 10.0, "debt_service_total": 0.0})
    cfg = EquityDistributionConfig(
        min_dscr_threshold=1.30,
        min_reserve_months=0,
        lockup_tests=("historical", "forward"),
    )
    schedule = build_equity_distribution_schedule(
        annual_rows=rows, debt_result={}, distribution_config=cfg
    )
    assert schedule[1]["forward_dscr"] is None
    assert not any(row["covenant_locked"] for row in schedule)


def test_default_rows_publish_no_new_fields() -> None:
    cfg = EquityDistributionConfig(min_dscr_threshold=1.30, min_reserve_months=0)
    schedule = build_equity_distribution_schedule(
        annual_rows=_rows(SIX_YEARS), debt_result={}, distribution_config=cfg
    )
    assert not NEW_ROW_FIELDS & set(schedule[0])


# --- resolver -------------------------------------------------------------------------


def test_undeclared_terms_keep_the_behaviour_before_1400() -> None:
    assert resolve_equity_lockup_terms({"equity_distribution": {}}) == (
        ("historical",),
        1,
        "not_declared",
    )


def test_declared_terms_are_read_and_normalised() -> None:
    config = {
        "equity_distribution": {
            "lockup_tests": ["Historical", " forward "],
            "lockup_cure_periods": 2.0,
        }
    }
    assert resolve_equity_lockup_terms(config) == (
        ("historical", "forward"),
        2,
        "declared",
    )
    assert set(LOCKUP_TESTS) == {"historical", "forward"}


@pytest.mark.parametrize(
    ("section", "match"),
    [
        ({"lockup_tests": "historical"}, "must be a list"),
        ({"lockup_tests": []}, "non-empty list"),
        ({"lockup_tests": [1]}, "non-empty list"),
        ({"lockup_tests": ["projected"]}, "not modelled"),
        ({"lockup_tests": ["forward", "forward"]}, "repeats"),
        ({"lockup_tests": None}, "declared but empty"),
        ({"lockup_cure_periods": None}, "declared but empty"),
        ({"lockup_cure_periods": True}, "whole number"),
        ({"lockup_cure_periods": 1.5}, "whole number"),
        ({"lockup_cure_periods": 0}, "whole number"),
        ({"lockup_cure_periods": 11}, "whole number"),
        ({"lockup_cure_periods": "two"}, "whole number"),
        ({"lockup_cure_periods": float("nan")}, "whole number"),
    ],
)
def test_malformed_terms_are_refused_naming_the_path(
    section: Dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match) as excinfo:
        resolve_equity_lockup_terms({"equity_distribution": section})
    assert "equity_distribution.lockup_" in str(excinfo.value)


@pytest.mark.parametrize("tests", [(), ("projected",), ("historical", "historical")])
def test_config_object_refuses_bad_tests(tests: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError, match="lockup_tests"):
        EquityDistributionConfig(
            min_dscr_threshold=1.3, min_reserve_months=6.0, lockup_tests=tests
        )


# --- pipeline -------------------------------------------------------------------------


def _lender(**equity_terms: Any) -> Dict[str, Any]:
    data = load_scenario_config(str(LENDER))
    section = dict(data.get("equity_distribution") or {})
    section.update(equity_terms)
    data["equity_distribution"] = section
    return data


def _equity(config: Dict[str, Any]) -> Dict[str, Any]:
    result = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), return_full_result=True
    )
    equity = result["equity_distribution"]
    assert isinstance(equity, dict)
    return equity


def test_lender_case_default_summary_and_rows_are_unchanged() -> None:
    equity = _equity(_lender())
    assert not NEW_SUMMARY_FIELDS & set(equity["equity_summary"])
    assert not NEW_ROW_FIELDS & set(equity["annual_distributions"][0])


def test_lender_case_with_dual_tests_runs_and_discloses_terms() -> None:
    base = _equity(_lender())
    dual = _equity(
        _lender(lockup_tests=["historical", "forward"], lockup_cure_periods=2)
    )
    summary = dual["equity_summary"]
    assert summary["lockup_tests"] == ["historical", "forward"]
    assert summary["lockup_cure_periods"] == 2
    # Stricter tests can only lock more years, never fewer.
    assert (
        summary["covenant_locked_years"]
        >= base["equity_summary"]["covenant_locked_years"]
    )
    # Locked cash is trapped, not lost: total cash to equity is conserved.
    total = sum(
        row["equity_distribution_usd"] + row["terminal_release_usd"]
        for row in dual["annual_distributions"]
    )
    base_total = sum(
        row["equity_distribution_usd"] + row["terminal_release_usd"]
        for row in base["annual_distributions"]
    )
    assert total == pytest.approx(base_total, rel=1e-9)


def test_held_financing_refuses_terms_it_cannot_replay() -> None:
    config = load_scenario_config(str(LENDER))
    section = dict(config.get("equity_distribution") or {})
    section["lockup_tests"] = ["historical", "forward"]
    config["equity_distribution"] = section
    evaluation = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), return_full_result=True
    )
    with pytest.raises(ValueError, match="lock-up terms"):
        freeze_held_model_financing(base_config=config, base_evaluation=evaluation)


# --- #2309 review findings (F1, F2 / A-1, A-2, A-3) -----------------------------------


def _kpis(config: Dict[str, Any]) -> Dict[str, Any]:
    result = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), return_full_result=True
    )
    kpis = result["kpis"]
    assert isinstance(kpis, dict)
    return kpis


def test_declaring_default_terms_keeps_the_wacc_equity_discount() -> None:
    """F1: the lender case drives the equity discount from WACC (cost of equity 0.12).
    A non-empty equity_distribution block used to shadow it (0.12 -> 0.10), moving
    equity NPV by about USD 2m with no change to any cash flow."""
    base = load_scenario_config(str(LENDER))
    assert base["wacc"]["drives_discount_rate"] is True
    declared = _lender(lockup_tests=["historical"], lockup_cure_periods=1)
    assert _kpis(declared)["equity_npv"] == pytest.approx(
        _kpis(dict(base))["equity_npv"], rel=1e-12
    )


@pytest.mark.parametrize(
    "terms, match",
    [
        ({"lockup_tests": ["bogus"]}, "lockup_tests"),
        ({"lockup_tests": "historical"}, "lockup_tests"),
        ({"lockup_cure_periods": True}, "lockup_cure_periods"),
        ({"lockup_cure_periods": 0}, "lockup_cure_periods"),
    ],
)
def test_strict_preflight_refuses_malformed_terms(
    terms: Dict[str, Any], match: str
) -> None:
    """A-1 / F2(a): pre-flight delegates to resolve_equity_lockup_terms."""
    with pytest.raises(ConfigValidationError, match=match):
        validate_config_for_v14(_lender(**terms), "bad.yaml", ["cashflow", "debt"])


def test_config_object_refuses_a_boolean_cure_period() -> None:
    """A-3 / F2(b): True is not 1 cure period."""
    with pytest.raises(ValidationError, match="lockup_cure_periods"):
        EquityDistributionConfig(
            min_dscr_threshold=1.3, min_reserve_months=6.0, lockup_cure_periods=True
        )


def test_held_trial_with_non_default_terms_is_refused() -> None:
    """A-2 / F2(c): a trial cannot add lock-up terms the held schedule does not model."""
    base = dict(load_scenario_config(str(LENDER)))
    held = freeze_held_model_financing(
        base_config=base,
        base_evaluation=evaluate_with_overrides(
            raw_config=copy.deepcopy(base), return_full_result=True
        ),
    )
    overrides = {
        "equity_distribution": {
            "lockup_tests": ["historical", "forward"],
            "lockup_cure_periods": 2,
        }
    }
    trial_full = evaluate_with_overrides(
        raw_config=copy.deepcopy(base), overrides=overrides, return_full_result=True
    )
    assert isinstance(trial_full, dict)
    with pytest.raises(ValueError, match="trial.*lock-up test"):
        evaluate_held_equity_trial(
            base_config=base,
            held_financing=held,
            trial=BoundModelEvaluation("lockup_trial", overrides, trial_full, index=0),
        )
