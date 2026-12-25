"""DSRA top-up period and release rule as scenario inputs (#1399 Part B)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from analytics.three_statement import (
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import build_report_context
from finance.debt.dsra_terms import resolve_dsra_reserve_terms
from finance.equity_distribution_v14_hydra import (
    _RESERVE_FULL_TOL_USD,
    EquityDistributionConfig,
    build_equity_distribution_schedule,
)

_SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
LENDER = _SCENARIOS / "dutchbay_lendercase_2025Q4.yaml"
#: Different projects: two wind farms and a battery plant.
PROJECTS = (
    "dutchbay_lendercase_2025Q4.yaml",
    "blue_whale_wind_lot5b_2026.yaml",
    "nso250_ltl_unit_base.yaml",
)
_NEW_ROW_FIELDS = {"reserve_released_usd", "reserve_below_requirement_usd"}


def _terms(**dsra: Any) -> dict[str, Any]:
    return {"Financing_Terms": {"reserves": {"dsra_months": 6}, "dsra": dsra}}


def _schedule(
    cash: list[float],
    service: list[float],
    *,
    debt_result: dict[str, Any] | None = None,
    **terms: Any,
) -> list[dict[str, Any]]:
    config = EquityDistributionConfig(
        scenario_name="synthetic",
        min_dscr_threshold=terms.pop("min_dscr_threshold", 0.0),
        min_reserve_months=6.0,
        **terms,
    )
    return build_equity_distribution_schedule(
        annual_rows=[
            {"year": year, "cf_pre_debt": cfads, "debt_service_total": due}
            for year, (cfads, due) in enumerate(zip(cash, service, strict=True), 1)
        ],
        debt_result=debt_result or {},
        distribution_config=config,
    )


def _column(rows: list[dict[str, Any]], name: str) -> list[float]:
    return [row[name] for row in rows]


def test_absent_terms_are_the_defaults() -> None:
    expected = (1, "as_requirement_falls")
    assert resolve_dsra_reserve_terms({}) == (*expected, "not_declared")
    assert resolve_dsra_reserve_terms(_terms()) == (*expected, "not_declared")
    declared = _terms(top_up_years=1, release="as_requirement_falls")
    assert resolve_dsra_reserve_terms(declared) == (*expected, "declared")
    chosen = _terms(top_up_years=3, release=" After_Final_Service ")
    assert resolve_dsra_reserve_terms(chosen) == (3, "after_final_service", "declared")


@pytest.mark.parametrize("years", [0, -1, 1.5, 2.0, True, None, "3"])
def test_top_up_years_must_be_a_whole_number(years: Any) -> None:
    with pytest.raises(ValueError, match="dsra.top_up_years must be a whole number"):
        resolve_dsra_reserve_terms(_terms(top_up_years=years))


@pytest.mark.parametrize("rule", ["never", "", None, True, 1])
def test_unknown_release_rule_is_refused(rule: Any) -> None:
    with pytest.raises(ValueError, match="dsra.release must be one of"):
        resolve_dsra_reserve_terms(_terms(release=rule))


@pytest.mark.parametrize("key", ["Top_Up_Years", " release "])
def test_misspelt_case_is_refused(key: str) -> None:
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_dsra_reserve_terms(_terms(**{key: 2}))


def test_a_letter_of_credit_reserve_refuses_cash_reserve_terms() -> None:
    credit = {"funding_form": "letter_of_credit", "lc_fee_pct": 0.01}
    with pytest.raises(ValueError, match="apply to a cash reserve"):
        resolve_dsra_reserve_terms(_terms(**credit, top_up_years=2))
    with pytest.raises(ValueError, match="apply to a cash reserve"):
        resolve_dsra_reserve_terms(_terms(**credit, release="after_final_service"))
    # The defaults ask for nothing, so a form that fills them in is accepted.
    resolve_dsra_reserve_terms(
        _terms(**credit, top_up_years=1, release="as_requirement_falls")
    )


def test_preflight_refuses_what_the_run_refuses() -> None:
    config = copy.deepcopy(dict(load_scenario_config(str(LENDER))))
    validate_config_for_v14(config, "lender", ["cashflow", "debt"])
    config["Financing_Terms"]["dsra"] = {"top_up_years": 0}
    with pytest.raises(ConfigValidationError, match="dsra.top_up_years"):
        validate_config_for_v14(config, "lender", ["cashflow", "debt"])
    config["Financing_Terms"]["dsra"] = {"top_up_years": 2}
    validate_config_for_v14(config, "lender", ["cashflow", "debt"])
    config["Financing_Terms"].pop("balloon_treatment", None)  # the engine's default
    with pytest.raises(ConfigValidationError, match="cash_sweep, which is the default"):
        validate_config_for_v14(config, "lender", ["cashflow", "debt"])
    config["Financing_Terms"]["dsra"] = {"top_up_years": 1}
    validate_config_for_v14(config, "lender", ["cashflow", "debt"])


def test_default_rows_carry_no_new_field() -> None:
    rows = _schedule([150.0, 150.0], [100.0, 100.0])
    assert not _NEW_ROW_FIELDS & set(rows[0])


def test_top_up_period_by_hand() -> None:
    """Service 100 a year and 6 months give a requirement of 50, so 2 years cap it at 25.

    Year 1: 40 left after service, 25 to the reserve, 15 to equity.
    Year 2: 40 left, 25 completes the reserve, 15 to equity.
    Year 3: 80 - 100 = -20, drawn from the reserve, which falls to 30.
    Year 4: 60 left, the missing 20 is below the cap, 40 to equity.
    Year 5: 10 left, nothing to add. The final 50 is released at the horizon.
    """
    rows = _schedule(
        [140.0, 140.0, 80.0, 160.0, 110.0], [100.0] * 5, dsra_top_up_years=2
    )
    assert _column(rows, "reserve_funded_usd") == [25.0, 25.0, 0.0, 20.0, 0.0]
    assert _column(rows, "reserve_below_requirement_usd") == [25.0, 0.0, 20.0, 0.0, 0.0]
    assert _column(rows, "dsra_draw_usd") == [0.0, 0.0, 20.0, 0.0, 0.0]
    assert _column(rows, "equity_distribution_usd") == [15.0, 15.0, 0.0, 40.0, 60.0]


def test_release_after_final_service_by_hand() -> None:
    """Service 100, 60, 0, 40, 0 needs a reserve of 50, 30, 0, 20, 0.

    The default gives back 20, 30, then rebuilds 20 and gives it back. The later rule holds
    the 50 through the gap year, and releases it once, in year 5.
    """
    cash, service = [200.0] * 5, [100.0, 60.0, 0.0, 40.0, 0.0]
    default = _schedule(cash, service)
    assert _column(default, "reserve_balance_usd") == [50.0, 30.0, 0.0, 20.0, 0.0]
    held = _schedule(cash, service, dsra_release="after_final_service")
    assert _column(held, "reserve_balance_usd") == [50.0, 50.0, 50.0, 50.0, 0.0]
    assert _column(held, "reserve_released_usd") == [0.0, 0.0, 0.0, 0.0, 50.0]
    assert _column(held, "equity_distribution_usd") == [
        50.0,
        140.0,
        200.0,
        160.0,
        250.0,
    ]
    # The terms move the timing of the sponsor's cash, never the amount.
    assert sum(_column(held, "equity_distribution_usd")) == sum(
        _column(default, "equity_distribution_usd")
    )


def test_debt_that_runs_to_the_horizon_releases_the_reserve_once() -> None:
    rows = _schedule([200.0] * 2, [100.0, 60.0], dsra_release="after_final_service")
    assert _column(rows, "reserve_released_usd") == [0.0, 0.0]
    assert rows[-1]["terminal_release_usd"] == 50.0
    assert rows[-1]["reserve_balance_usd"] == 0.0
    assert _column(rows, "equity_distribution_usd") == [50.0, 190.0]


def test_a_lock_up_traps_the_cash_a_slow_top_up_leaves() -> None:
    """At a 1.5 lock-up, year 1 (DSCR 1.4) traps the 15 that the cap leaves over."""
    rows = _schedule(
        [140.0, 200.0], [100.0] * 2, dsra_top_up_years=2, min_dscr_threshold=1.5
    )
    assert _column(rows, "covenant_locked") == [True, False]
    assert _column(rows, "retained_cash_usd")[0] == 15.0
    assert rows[0]["equity_distribution_usd"] == 0.0
    assert rows[1]["equity_distribution_usd"] == 75.0 + 15.0 + 50.0


@pytest.mark.parametrize(
    "terms", [{"dsra_top_up_years": 2}, {"dsra_release": "after_final_service"}]
)
def test_unsupported_combinations_are_refused(terms: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="cash_sweep"):
        _schedule(
            [150.0], [100.0], debt_result={"balloon_treatment": "cash_sweep"}, **terms
        )
    with pytest.raises(ValueError, match="apply to a cash reserve"):
        _schedule([150.0], [100.0], dsra_funding_form="letter_of_credit", **terms)
    with pytest.raises(ValueError, match="dsra_release"):
        EquityDistributionConfig(
            min_dscr_threshold=0.0, min_reserve_months=6.0, dsra_release="never"
        )


def _run(scenario: str, **dsra: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    config = copy.deepcopy(dict(load_scenario_config(str(_SCENARIOS / scenario))))
    terms = config["Financing_Terms"]
    if str(terms.get("balloon_treatment", "cash_sweep")) == "cash_sweep":
        terms["balloon_treatment"] = "amortize"  # the terms refuse a cash sweep
    if dsra:
        terms["dsra"] = {**terms.get("dsra", {}), **dsra}
    run = run_v14_pipeline(copy.deepcopy(config), validation_mode="strict")
    return evaluated_scenario_config(config), run


@pytest.mark.parametrize("scenario", PROJECTS)
def test_the_terms_reconcile_and_move_only_equity(scenario: str) -> None:
    _, base = _run(scenario)
    summary = base["equity_distribution"]["equity_summary"]
    assert not any(key.startswith("dsra_") for key in summary)

    _, explicit = _run(scenario, top_up_years=1, release="as_requirement_falls")
    assert explicit["equity_distribution"] == base["equity_distribution"]

    config, run = _run(scenario, top_up_years=3, release="after_final_service")
    summary = run["equity_distribution"]["equity_summary"]
    assert summary["dsra_top_up_years"] == 3
    assert summary["dsra_release"] == "after_final_service"
    assert summary["dsra_below_requirement_years"] >= 2
    for kpi in ("project_irr", "project_npv", "min_dscr", "llcr"):
        assert run["kpis"][kpi] == base["kpis"][kpi]
    rows = run["equity_distribution"]["annual_distributions"]
    assert rows != base["equity_distribution"]["annual_distributions"]
    statement = build_three_statement_from_run(run, config)
    assert statement is not None and statement.tie_outs is not None
    assert statement.tie_outs.all_pass, statement.tie_outs
    verify_three_statement_waterfall_tieout(statement, run["equity_distribution"])


@pytest.mark.parametrize("years", range(2, 11))
@pytest.mark.parametrize("service", [70.0, 100.0, 333.3, 1234567.89])
def test_a_rounding_remainder_is_not_a_year_below_the_requirement(
    years: int, service: float
) -> None:
    rows = _schedule([3 * service] * 15, [service] * 15, dsra_top_up_years=years)
    short = _column(rows, "reserve_below_requirement_usd")
    assert sum(1 for gap in short if gap > _RESERVE_FULL_TOL_USD) == years - 1


@pytest.mark.parametrize("scenario", PROJECTS)
@pytest.mark.parametrize("form", ["build_from_cfads", "cash_at_close"])
def test_the_rendered_report_states_the_terms(scenario: str, form: str) -> None:
    def page(**dsra: Any) -> str:
        config, run = _run(scenario, funding_form=form, **dsra)
        context = build_report_context(
            CaseResult.from_pipeline_result(run, scenario_variant="test"),
            generated_at="2026-12-24T00:00:00Z",
            scenario_config=config,
            debt_result=run["debt_result"],
            annual_rows=run["annual_rows"],
            run_result=run,
        )
        return " ".join(render_report_html(context).split())

    assert "Terms of the debt service reserve" not in page()
    late = page(release="after_final_service")
    assert "all cash after debt service tops it up until it is full" in late
    assert "released only after the last scheduled debt service." in late
    slow = page(top_up_years=4)
    assert "at most 1/4 of the requirement" in slow
    assert "released each year as the requirement falls." in slow


def test_held_financing_refuses_the_terms_at_base_and_trial() -> None:
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.mc.held_equity_returns import (
        BoundModelEvaluation,
        evaluate_held_equity_trial,
        freeze_held_model_financing,
    )

    base = copy.deepcopy(dict(load_scenario_config(str(LENDER))))
    overrides = {"Financing_Terms": {"dsra": {"top_up_years": 2}}}
    trial = evaluate_with_overrides(
        raw_config=copy.deepcopy(base), overrides=overrides, return_full_result=True
    )
    assert isinstance(trial, dict)
    held = freeze_held_model_financing(
        base_config=base,
        base_evaluation=evaluate_with_overrides(
            raw_config=copy.deepcopy(base), return_full_result=True
        ),
    )
    with pytest.raises(ValueError, match="dsra.top_up_years"):
        evaluate_held_equity_trial(
            base_config=base,
            held_financing=held,
            trial=BoundModelEvaluation("reserve_trial", overrides, trial, index=0),
        )
    with_terms = copy.deepcopy(base)
    with_terms["Financing_Terms"]["dsra"] = {"top_up_years": 2}
    with pytest.raises(ValueError, match="dsra.top_up_years"):
        freeze_held_model_financing(
            base_config=with_terms,
            base_evaluation=evaluate_with_overrides(
                raw_config=copy.deepcopy(with_terms), return_full_result=True
            ),
        )
