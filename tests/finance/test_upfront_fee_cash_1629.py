"""The loan's upfront fee paid in cash at financial close (#1629)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides, evaluated_scenario_config
from analytics.lender_terms import lender_term_rows
from analytics.mc.held_equity_returns import (
    BoundModelEvaluation,
    evaluate_held_equity_cohort,
)
from analytics.run_intake import (
    RunIntakeError,
    apply_intake_to_scenario,
    build_intake_record,
    load_intake_catalog,
    synthetic_submission,
)
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from analytics.three_statement import (
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from api.pipeline_api import _extract_funding
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import build_report_context
from finance.debt.upfront_fee import (
    equity_paid_upfront_fee_usd,
    resolve_upfront_fee_payment,
    upfront_fee_cash,
)
from finance.equity_distribution_v14_hydra import (
    _build_distribution_config,
    _derive_equity_investment_usd,
)

ROOT = Path(__file__).resolve().parents[2]
BLUE_WHALE = "blue_whale_wind_lot5b_2026.yaml"
PATH = "Financing_Terms.fees.upfront_paid_from"


def _load(name: str = BLUE_WHALE) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _with(paid_from: Any, *, pct: Any = 0.01, name: str = BLUE_WHALE) -> dict[str, Any]:
    config = _load(name)
    config["Financing_Terms"].setdefault("fees", {}).update(
        upfront_pct=pct, upfront_paid_from=paid_from
    )
    return config


def _run(config: dict[str, Any]) -> dict[str, Any]:
    out = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), return_full_result=True
    )
    assert isinstance(out, dict)
    return out


@pytest.fixture(scope="module")
def silent() -> dict[str, Any]:
    return _run(_load())


@pytest.fixture(scope="module")
def paid() -> dict[str, Any]:
    return _run(_with("equity"))


def _independent_npv(rate: float, flows: list[float]) -> float:
    return sum(flow / (1.0 + rate) ** t for t, flow in enumerate(flows))


def _independent_bisect_irr(flows: list[float]) -> float:
    """Bisection, written here so that it shares no code with the engine."""
    low, high = -0.5, 1.0
    assert _independent_npv(low, flows) > 0.0 > _independent_npv(high, flows)
    for _ in range(200):
        mid = (low + high) / 2.0
        if _independent_npv(mid, flows) > 0.0:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0


# --- effect on the results, against a calculation made here --------------------------


def test_the_effect_matches_an_independent_calculation(silent, paid):
    before, after = silent["equity_distribution"], paid["equity_distribution"]
    debt = silent["debt_result"]
    loan = float(debt["debt_total"]) + float(debt["total_idc"])
    flows = [float(x) for x in before["equity_cashflows_usd"]]
    flows[0] -= 0.01 * loan
    assert after["equity_cashflows_usd"] == pytest.approx(flows, abs=0.01)
    rate = float(before["metadata"]["discount_rate"])
    summary = after["equity_summary"]
    assert summary["equity_npv"] == pytest.approx(
        _independent_npv(rate, flows), abs=0.05
    )
    assert summary["equity_irr"] == pytest.approx(
        _independent_bisect_irr(flows), abs=1e-8
    )
    assert summary["equity_irr"] < before["equity_summary"]["equity_irr"]
    assert summary["equity_investment_source"] == "capex_less_debt_plus_upfront_fee"


@pytest.mark.parametrize(
    "name",
    [
        "ceb_solar_bess_nightpeak_10mw.yaml",
        "dutchbay_consolidated_130mw_2032.yaml",
        "example_a.yaml",
        "nso250_ltl_portfolio_base.yaml",
    ],
)
def test_every_project_pays_its_own_fee(name):
    before, after = _run(_load(name)), _run(_with("equity", name=name))
    debt = before["debt_result"]
    flows = [float(x) for x in before["equity_distribution"]["equity_cashflows_usd"]]
    flows[0] -= 0.01 * (float(debt["debt_total"]) + float(debt["total_idc"]))
    paid_flows = after["equity_distribution"]["equity_cashflows_usd"]
    assert paid_flows == pytest.approx(flows, abs=0.02)
    assert after["debt_result"]["funding"]["sources_and_uses"]["balanced"] is True
    for key in ("project_irr", "min_dscr", "max_debt_usd"):
        assert after["kpis"][key] == before["kpis"][key], key


def test_project_and_lender_figures_do_not_move(silent, paid):
    same = ("project_irr", "project_npv", "min_dscr", "llcr", "max_debt_usd")
    for key in same:
        assert paid["kpis"][key] == silent["kpis"][key], key
    assert paid["debt_result"]["dscr_by_year"] == silent["debt_result"]["dscr_by_year"]
    moved = {k for k, v in silent["kpis"].items() if paid["kpis"][k] != v}
    assert moved and all("equity" in key for key in moved), moved


def test_sources_and_uses_balance_with_one_more_use(silent, paid):
    old = silent["debt_result"]["funding"]
    new = paid["debt_result"]["funding"]
    assert "upfront_fee" not in old
    assert "upfront_fee_usd" not in old["sources_and_uses"]["uses"]
    fee = new["upfront_fee"]["fee_usd"]
    table, was = new["sources_and_uses"], old["sources_and_uses"]
    assert table["balanced"] is True
    assert table["uses"]["upfront_fee_usd"] == fee > 0.0
    for name in ("uses_total_usd", "sources_total_usd"):
        assert table[name] - was[name] == pytest.approx(fee, abs=0.02)
    assert table["sources"]["senior_debt_usd"] == was["sources"]["senior_debt_usd"]
    assert table["sources"]["equity_usd"] == pytest.approx(
        paid["equity_distribution"]["equity_summary"]["equity_investment_usd"], abs=0.02
    )


def test_the_api_and_report_block_show_the_fee_only_when_paid(silent, paid):
    shown = _extract_funding(paid["debt_result"]).model_dump()
    assert (
        shown["upfront_fee_usd"]
        == paid["debt_result"]["funding"]["upfront_fee"]["fee_usd"]
    )
    assert "upfront_fee_usd" not in _extract_funding(silent["debt_result"]).model_dump()


def test_the_three_statements_still_tie(paid, silent):
    statements = build_three_statement_from_run(
        paid, evaluated_scenario_config(_with("equity"))
    )
    plain = build_three_statement_from_run(silent, evaluated_scenario_config(_load()))
    assert statements is not None and plain is not None
    verify_three_statement_waterfall_tieout(statements, paid["equity_distribution"])
    fee = equity_paid_upfront_fee_usd(paid["debt_result"])
    first, was = statements.balance_sheet[0], plain.balance_sheet[0]
    assert first.paid_in_equity - was.paid_in_equity == pytest.approx(fee, abs=0.01)
    assert first.retained_earnings - was.retained_earnings == pytest.approx(
        -fee, abs=0.01
    )
    assert first.total_assets == pytest.approx(was.total_assets, abs=0.01)


def test_the_fee_adds_to_a_cash_reserve_and_to_stated_equity():
    config = _with("equity")
    config["Financing_Terms"]["dsra"] = {"funding_form": "cash_at_close"}
    out = _run(config)
    funding, summary = (
        out["debt_result"]["funding"],
        out["equity_distribution"]["equity_summary"],
    )
    assert funding["sources_and_uses"]["balanced"] is True
    assert summary["equity_investment_source"] == (
        "capex_less_debt_plus_dsra_plus_upfront_fee"
    )
    config["equity"] = {"equity_investment_usd": 1000.0}
    equity, source = _derive_equity_investment_usd(
        config=config,
        debt_result={"funding": {"upfront_fee": {"added_equity_usd": 50.0}}},
        distribution_config=_build_distribution_config(config),
    )
    assert (equity, source) == (1050.0, "explicit_plus_upfront_fee")


# --- a fee is never counted twice, dropped or ignored ---------------------------------


def _capex_line(config: dict[str, Any], amount: Any) -> dict[str, Any]:
    config["capex"].setdefault("breakdown", {})["financing_fees_usd"] = amount
    return config


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (_capex_line(_with("equity"), 3_000_000), "counted twice"),
        (_capex_line(_with("equity"), "3m"), "must be a number"),
        (_with("capex_line"), "nobody would pay it"),
        (_with("loan"), "sized before the fee"),
        (_with("sponsor"), "must be one of equity, capex_line"),
        (_with(None), "must be one of"),
        (_with("equity", pct=0.0), "between 0 and 1"),
        (_with("equity", pct=1), "between 0 and 1"),
        (_with("equity", pct=-0.01), "not negative"),
        (_with("equity", pct=float("nan")), "must be finite"),
        (_with("equity", pct="1%"), "must be a number"),
        (_with("equity", pct=True), "must be a number"),
    ],
)
def test_pre_flight_refuses(config, message):
    with pytest.raises(ValueError, match=message):
        resolve_upfront_fee_payment(config)
    with pytest.raises(ConfigValidationError, match=message):
        validate_config_for_v14(
            raw_config=config, config_path=None, modules=["cashflow", "debt"]
        )


def test_a_source_without_a_fee_or_misspelled_is_refused():
    config = _with("equity")
    del config["Financing_Terms"]["fees"]["upfront_pct"]
    with pytest.raises(ValueError, match="states no fee"):
        resolve_upfront_fee_payment(config)
    config["Financing_Terms"]["fees"] = {"upfront_pct": 0.01, "Upfront_Paid_From": 1}
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_upfront_fee_payment(config)


def test_a_fee_inside_the_capital_cost_adds_nothing_and_must_fit():
    stated = _capex_line(_with("capex_line"), 70_000.0)
    with pytest.raises(ValueError, match="price_basis has not been applied"):
        upfront_fee_cash(stated, 6_000_000.0)
    config = evaluated_scenario_config(stated)
    line = config["capex"]["breakdown"]["financing_fees_usd"]
    assert line > 70_000.0  # escalated with the rest of the capital cost
    extra, shown = upfront_fee_cash(config, 6_000_000.0)
    assert extra == 0.0 and shown is not None
    assert (shown["fee_usd"], shown["added_equity_usd"]) == (60_000.0, 0.0)
    with pytest.raises(ValueError, match="USD and the fee is 90,000.00"):
        upfront_fee_cash(config, 9_000_000.0)


def test_the_dutch_bay_lender_case_already_holds_its_fees():
    name = "dutchbay_lendercase_2025Q4.yaml"
    with pytest.raises(ValueError, match="counted twice"):
        resolve_upfront_fee_payment(_with("equity", name=name))
    inside, silent = _run(_with("capex_line", name=name)), _run(_load(name))
    assert inside["kpis"] == silent["kpis"]
    funding = inside["debt_result"]["funding"]
    assert funding["upfront_fee"]["paid_from"] == "capex_line"
    assert "upfront_fee_usd" not in funding["sources_and_uses"]["uses"]


def test_no_committed_scenario_declares_a_payment():
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        for config in yaml.safe_load_all(path.read_text("utf-8")):
            if isinstance(config, dict):
                assert resolve_upfront_fee_payment(config) is None, path.name


def test_a_damaged_disclosure_is_refused():
    assert equity_paid_upfront_fee_usd({}) == 0.0
    with pytest.raises(ValueError, match="must state added_equity_usd"):
        equity_paid_upfront_fee_usd({"funding": {"upfront_fee": {}}})


# --- the questionnaire ----------------------------------------------------------------


def _answer(scenario: dict[str, Any], **answers: Any) -> dict[str, Any]:
    catalog = load_intake_catalog()
    submission = synthetic_submission(catalog, BLUE_WHALE)
    submission["site_coordinates"] = {"latitude": 7.5, "longitude": 80.2}
    for name, value in answers.items():
        submission["answers"][f"lender_terms.{name}"] = {
            "status": "provided",
            "value": value,
        }
    record = build_intake_record(submission, catalog=catalog, scenario_config=scenario)
    return apply_intake_to_scenario(scenario, record)[0]


def test_the_answer_turns_the_payment_on(paid):
    patched = _answer(_load(), fee_source="equity")
    assert patched["Financing_Terms"]["fees"]["upfront_paid_from"] == "equity"
    assert _run(patched)["kpis"]["equity_npv"] == paid["kpis"]["equity_npv"]
    row = next(r for r in lender_term_rows(patched) if r.name == "fee_source")
    assert row.used and row.evidence.startswith("Entered in the questionnaire")
    open_row = next(r for r in lender_term_rows(_load()) if r.name == "fee_source")
    assert not open_row.used and open_row.evidence == "Open: not stated"


def test_a_cash_fee_counts_when_the_discount_rate_ignores_it():
    scenario = _load()
    scenario["wacc"]["mode"] = "declared"
    patched = _answer(scenario, fee_source="equity", upfront_fee=0.02)
    row = next(r for r in lender_term_rows(patched) if r.name == "upfront_fee")
    assert row.used


def test_an_answer_that_would_double_count_is_refused():
    with pytest.raises(RunIntakeError, match="counted twice"):
        _answer(_capex_line(_load(), 5_000.0), fee_source="equity")


# --- other readers of the equity paid at close ----------------------------------------


def test_the_held_loan_simulation_carries_the_fee():
    # Blue Whale starts in April, which this simulation does not support.
    config = _capex_line(_with("equity", name="dutchbay_lendercase_2025Q4.yaml"), 0)
    base = _run(config)
    assert equity_paid_upfront_fee_usd(base["debt_result"]) > 0.0
    cohort = evaluate_held_equity_cohort(
        base_config=config,
        base_evaluation=base,
        evaluations=[
            BoundModelEvaluation(
                trial_identity="base", overrides=None, full_result=base
            )
        ],
        expected_trial_identities=["base"],
    )
    summary = base["equity_distribution"]["equity_summary"]
    held = cohort.trials[0].held_equity_investment_usd
    assert held == pytest.approx(summary["equity_investment_usd"], abs=1e-6)


def test_the_report_row_appears_only_when_the_fee_is_paid(paid, silent):
    pages = []
    for result, config in ((paid, _with("equity")), (silent, _load())):
        kpis = {
            k: float(v)
            for k, v in result["kpis"].items()
            if isinstance(v, (int, float))
        }
        context = build_report_context(
            CaseResult(
                status="success",
                scenario_variant="lendercase",
                kpis=kpis,
                run_manifest=None,
            ),
            generated_at="2027-03-01T00:00:00+00:00",
            scenario_config=evaluated_scenario_config(config),
            debt_result=result["debt_result"],
        )
        pages.append(render_report_html(context))
    row = "Loan upfront fee, paid by shareholders at close"
    assert row in pages[0] and "$67,183" in pages[0]
    assert row not in pages[1]
