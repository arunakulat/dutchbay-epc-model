"""DSRA funding form and evidence basis as scenario inputs (#1399 Part B, slice 1).

The funding form is an explicit YAML input (``dsra.funding_form``) that agrees with the older
``dsra.fund_at_close`` flag, and the DSRA basis label comes from the scenario's evidence
register rather than a fixed constant. Labels only: no figure moves unless the form changes
which reserve is funded, exactly as ``fund_at_close`` already did.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from analytics.three_statement import (
    ThreeStatementResult,
    build_three_statement,
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from finance.debt.dsra_terms import (
    TERM_SHEET_EVIDENCED_BASIS,
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_terms_basis,
)
from finance.equity_distribution_v14_hydra import (
    EquityDistributionConfig,
    build_equity_distribution_schedule,
)

LENDER = str(
    Path(__file__).resolve().parents[2]
    / "scenarios"
    / "dutchbay_lendercase_2025Q4.yaml"
)


def _terms(dsra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {"Financing_Terms": {"reserves": {"dsra_months": 6}}}
    if dsra is not None:
        cfg["Financing_Terms"]["dsra"] = dsra
    return cfg


@pytest.mark.parametrize(
    ("dsra", "form", "source"),
    [
        (None, "build_from_cfads", "not_declared"),
        (
            {"fund_at_close": False},
            "build_from_cfads",
            "Financing_Terms.dsra.fund_at_close",
        ),
        (
            {"fund_at_close": True},
            "cash_at_close",
            "Financing_Terms.dsra.fund_at_close",
        ),
        (
            {"funding_form": "cash_at_close"},
            "cash_at_close",
            "Financing_Terms.dsra.funding_form",
        ),
        (
            {"funding_form": "Build_From_CFADS", "fund_at_close": False},
            "build_from_cfads",
            "Financing_Terms.dsra.funding_form",
        ),
    ],
)
def test_funding_form_resolves_with_its_source(
    dsra: Optional[Dict[str, Any]], form: str, source: str
) -> None:
    assert resolve_dsra_funding_form(_terms(dsra)) == (form, source)


def test_funding_form_is_read_from_the_simple_financing_schema() -> None:
    cfg = {"financing": {"dsra_months": 6, "dsra": {"funding_form": "cash_at_close"}}}
    assert resolve_dsra_funding_form(cfg) == (
        "cash_at_close",
        "financing.dsra.funding_form",
    )


@pytest.mark.parametrize(
    ("dsra", "match"),
    [
        ({"funding_form": "escrow"}, "must be one of"),
        ({"funding_form": None}, "must be one of"),
        ({"funding_form": "cash_at_close", "fund_at_close": False}, "make them agree"),
        (
            {"funding_form": "build_from_cfads", "fund_at_close": True},
            "make them agree",
        ),
    ],
)
def test_funding_form_refuses_unmodelled_unknown_and_contradictory(
    dsra: Dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        resolve_dsra_funding_form(_terms(dsra))


def _with_register(entries: Any) -> Dict[str, Any]:
    cfg = _terms()
    cfg["evidence_register"] = {"entries": entries}
    return cfg


@pytest.mark.parametrize(
    ("cfg", "basis", "source"),
    [
        (_terms(), "assumption_no_term_sheet", "not_declared"),
        (_with_register(None), "assumption_no_term_sheet", "not_declared"),
        (
            _with_register({"tariff": {"tier": "assumption"}}),
            "assumption_no_term_sheet",
            "not_declared",
        ),
        (
            _with_register({"debt_terms": {"tier": "assumption"}}),
            "assumption_no_term_sheet",
            "evidence_register.entries.debt_terms",
        ),
        (
            _with_register({"debt_terms": {"tier": " Benchmark "}}),
            "benchmark_no_term_sheet",
            "evidence_register.entries.debt_terms",
        ),
        (
            _with_register(
                {"debt_terms": {"tier": "contracted", "evidence_ref": "TS-2027-01"}}
            ),
            TERM_SHEET_EVIDENCED_BASIS,
            "evidence_register.entries.debt_terms",
        ),
        (
            _with_register([{"assumption": "debt_terms", "tier": "placeholder"}]),
            "placeholder_no_term_sheet",
            "evidence_register.entries.debt_terms",
        ),
    ],
)
def test_basis_comes_from_the_evidence_register(
    cfg: Dict[str, Any], basis: str, source: str
) -> None:
    assert resolve_dsra_terms_basis(cfg) == (basis, source)


@pytest.mark.parametrize("ref", [None, "", "   ", 123, True])
def test_contracted_tier_without_evidence_ref_is_refused(ref: Any) -> None:
    entry: Dict[str, Any] = {"tier": "contracted"}
    if ref is not None:
        entry["evidence_ref"] = ref
    with pytest.raises(ValueError, match="cites no evidence_ref"):
        resolve_dsra_terms_basis(_with_register({"debt_terms": entry}))


@pytest.mark.parametrize(
    ("cfg", "match"),
    [
        ({"evidence_register": "contracted"}, "evidence_register must be a mapping"),
        (_with_register("contracted"), "entries must be a mapping or a list"),
        (_with_register(["debt_terms"]), r"entries\[0\] must be a mapping"),
        (_with_register([{"tier": "assumption"}]), r"entries\[0\] must be a mapping"),
        (_with_register({"debt_terms": "contracted"}), "debt_terms must be a mapping"),
        (_with_register({"debt_terms": None}), "debt_terms must be a mapping"),
        (_with_register({"debt_terms": {}}), "tier must be one of"),
        (_with_register({"debt_terms": {"tier": 123}}), "tier must be one of"),
        (_with_register({"debt_terms": {"tier": True}}), "tier must be one of"),
        (_with_register({"debt_terms": {"tier": "   "}}), "tier must be one of"),
        (
            _with_register({"debt_terms": {"tier": "gold_plated"}}),
            "tier must be one of",
        ),
        (_with_register({"debt_terms": {"tier": "measured"}}), "cannot carry"),
    ],
)
def test_malformed_register_or_tier_is_refused(cfg: Dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        resolve_dsra_terms_basis(cfg)


@pytest.mark.parametrize(
    ("dsra", "match"),
    [
        ({"fund_at_close": None}, "must be true or false"),
        ({"fund_at_close": "maybe"}, "must be true or false"),
        ({"fund_at_close": 2}, "must be true or false"),
    ],
)
def test_legacy_flag_refuses_values_that_are_not_yes_or_no(
    dsra: Dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        resolve_dsra_funding_form(_terms(dsra))


def test_dsra_block_that_is_not_a_mapping_is_refused() -> None:
    cfg = {"Financing_Terms": {"reserves": {"dsra_months": 6}, "dsra": "cash"}}
    with pytest.raises(ValueError, match="dsra must be a mapping"):
        resolve_dsra_funding_form(cfg)


def test_authored_yaml_with_a_contracted_entry_loads_under_enforcement(
    tmp_path: Path,
) -> None:
    """The evidence lives on ``debt_terms``, a canonical material assumption, so a
    scenario authored in YAML loads with the register enforced (ASSUR-3 on #2300)."""
    import yaml

    cfg = yaml.safe_load(Path(LENDER).read_text())
    cfg["evidence_register"]["entries"]["debt_terms"].update(
        {"tier": "contracted", "evidence_ref": "TEST-ONLY"}
    )
    cfg["evidence_register"]["enforce"] = True
    path = tmp_path / "lender_contracted.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    loaded = load_scenario_config(str(path))
    assert resolve_dsra_terms_basis(loaded) == (
        TERM_SHEET_EVIDENCED_BASIS,
        "evidence_register.entries.debt_terms",
    )


def _run(mutate: Any = None) -> Dict[str, Any]:
    cfg = copy.deepcopy(dict(load_scenario_config(LENDER)))
    if mutate is not None:
        mutate(cfg)
    return dict(run_v14_pipeline(config=cfg))


def test_lender_case_publishes_its_form_and_register_basis() -> None:
    result = _run()
    funding = result["debt_result"]["funding"]
    assert funding["dsra_funding_form"] == "build_from_cfads"
    assert funding["dsra_funding_form_source"] == "not_declared"
    assert funding["dsra_target_basis"] == "assumption_no_term_sheet"
    assert funding["dsra_target_basis_source"] == "evidence_register.entries.debt_terms"
    summary = result["equity_distribution"]["equity_summary"]
    assert summary["min_reserve_months_basis"] == "assumption_no_term_sheet"


def test_explicit_form_matches_the_flag_it_replaces() -> None:
    """``funding_form: cash_at_close`` funds exactly what ``fund_at_close: true`` funds."""

    def with_form(cfg: Dict[str, Any]) -> None:
        cfg["Financing_Terms"]["dsra"] = {"funding_form": "cash_at_close"}

    def with_flag(cfg: Dict[str, Any]) -> None:
        cfg["Financing_Terms"]["dsra"] = {"fund_at_close": True}

    by_form = _run(with_form)
    by_flag = _run(with_flag)
    f_form = by_form["debt_result"]["funding"]
    f_flag = by_flag["debt_result"]["funding"]
    assert f_form["initial_dsra_usd"] > 0.0
    assert f_form["initial_dsra_usd"] == f_flag["initial_dsra_usd"]
    assert f_form["sources_and_uses"] == f_flag["sources_and_uses"]
    eq_form = by_form["equity_distribution"]["equity_summary"]
    eq_flag = by_flag["equity_distribution"]["equity_summary"]
    assert eq_form["equity_irr"] == eq_flag["equity_irr"]


def test_contracted_debt_terms_entry_relabels_both_figures_and_moves_no_number() -> (
    None
):
    def evidenced(cfg: Dict[str, Any]) -> None:
        cfg["evidence_register"]["entries"]["debt_terms"].update(
            {"tier": "contracted", "evidence_ref": "TEST-ONLY"}
        )

    base = _run()
    labelled = _run(evidenced)
    assert (
        labelled["debt_result"]["funding"]["dsra_target_basis"]
        == TERM_SHEET_EVIDENCED_BASIS
    )
    summary = labelled["equity_distribution"]["equity_summary"]
    assert summary["min_reserve_months_basis"] == TERM_SHEET_EVIDENCED_BASIS
    for key in ("equity_irr", "min_reserve_months"):
        assert summary[key] == base["equity_distribution"]["equity_summary"][key]
    assert (
        labelled["debt_result"]["funding"]["sources_and_uses"]
        == base["debt_result"]["funding"]["sources_and_uses"]
    )


# --- Slice 1b: letter-of-credit DSRA -------------------------------------------------


def test_letter_of_credit_needs_its_fee() -> None:
    lc = {"funding_form": "letter_of_credit", "lc_fee_pct": 0.015}
    assert resolve_dsra_funding_form(_terms(lc))[0] == "letter_of_credit"
    assert resolve_dsra_lc_fee_rate(_terms(lc)) == (
        0.015,
        "Financing_Terms.dsra.lc_fee_pct",
    )
    assert resolve_dsra_lc_fee_rate(_terms()) == (0.0, "not_applicable")


@pytest.mark.parametrize(
    ("dsra", "match"),
    [
        ({"funding_form": "letter_of_credit"}, "is required"),
        ({"funding_form": "letter_of_credit", "lc_fee_pct": None}, "is required"),
        ({"funding_form": "letter_of_credit", "lc_fee_pct": True}, "is required"),
        ({"funding_form": "letter_of_credit", "lc_fee_pct": "x"}, "decimal number"),
        ({"funding_form": "letter_of_credit", "lc_fee_pct": 1.5}, "must be a decimal"),
        (
            {"funding_form": "letter_of_credit", "lc_fee_pct": -0.01},
            "must be a decimal",
        ),
        ({"funding_form": "cash_at_close", "lc_fee_pct": 0.01}, "applies only"),
        ({"lc_fee_pct": 0.01}, "applies only"),
    ],
)
def test_letter_of_credit_fee_refusals(dsra: Dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        resolve_dsra_lc_fee_rate(_terms(dsra))


def _lc_schedule(form: str) -> List[Dict[str, Any]]:
    cfg = EquityDistributionConfig(
        scenario_name="synthetic",
        min_dscr_threshold=0.0,
        min_reserve_months=6.0,
        dsra_funding_form=form,
        dsra_lc_fee_rate=0.02,
    )
    rows = [
        {"year": 1, "cf_pre_debt": 130.0, "debt_service_total": 100.0},
        {"year": 2, "cf_pre_debt": 80.0, "debt_service_total": 100.0},
        {"year": 3, "cf_pre_debt": 150.0, "debt_service_total": 100.0},
    ]
    return build_equity_distribution_schedule(
        annual_rows=rows, debt_result={}, distribution_config=cfg
    )


def test_letter_of_credit_oracle_by_hand() -> None:
    """Service 100 a year, 6 months reserve -> LC amount 50, fee 2% -> 1 a year.

    Year 1: 130 - 100 = 30, less fee 1 -> 29 to equity.
    Year 2: 80 - 100 = -20, drawn on the LC; fee 1 is a sponsor cash call -> -1.
    Year 3: 150 - 100 = 50, less fee 1 and the 20 reimbursed -> 29.
    """
    rows = _lc_schedule("letter_of_credit")
    assert [r["dsra_lc_amount_usd"] for r in rows] == [50.0, 50.0, 50.0]
    assert [r["dsra_lc_fee_usd"] for r in rows] == [1.0, 1.0, 1.0]
    assert [r["dsra_lc_draw_usd"] for r in rows] == [0.0, 20.0, 0.0]
    assert [r["dsra_lc_reimbursed_usd"] for r in rows] == [0.0, 0.0, 20.0]
    assert [r["dsra_lc_drawn_balance_usd"] for r in rows] == [0.0, 20.0, 0.0]
    assert [r["reserve_balance_usd"] for r in rows] == [0.0, 0.0, 0.0]
    assert [r["sponsor_cure_usd"] for r in rows] == [0.0, 0.0, 0.0]
    assert [r["equity_distribution_usd"] for r in rows] == pytest.approx(
        [29.0, -1.0, 29.0]
    )


def test_cash_reserve_rows_carry_no_letter_of_credit_fields() -> None:
    rows = _lc_schedule("build_from_cfads")
    assert not any(key.startswith("dsra_lc_") for row in rows for key in row)
    # The same years with a cash reserve: build 30 of the 50 in year 1, draw 20 in year 2.
    assert rows[0]["reserve_funded_usd"] == 30.0
    assert rows[1]["dsra_draw_usd"] == 20.0


def test_unreimbursed_draw_at_the_horizon_is_a_final_cash_call() -> None:
    cfg = EquityDistributionConfig(
        scenario_name="synthetic",
        min_dscr_threshold=0.0,
        min_reserve_months=6.0,
        dsra_funding_form="letter_of_credit",
        dsra_lc_fee_rate=0.0,
    )
    rows = build_equity_distribution_schedule(
        annual_rows=[
            {"year": 1, "cf_pre_debt": 100.0, "debt_service_total": 100.0},
            {"year": 2, "cf_pre_debt": 70.0, "debt_service_total": 100.0},
        ],
        debt_result={},
        distribution_config=cfg,
    )
    assert rows[1]["dsra_lc_draw_usd"] == 30.0
    assert rows[1]["dsra_lc_reimbursed_usd"] == 30.0
    assert rows[1]["dsra_lc_drawn_balance_usd"] == 0.0
    assert rows[1]["equity_distribution_usd"] == pytest.approx(-30.0)


def test_lender_case_on_a_letter_of_credit_reconciles() -> None:
    def lc(cfg: Dict[str, Any]) -> None:
        cfg["Financing_Terms"]["dsra"] = {
            "funding_form": "letter_of_credit",
            "lc_fee_pct": 0.015,
        }

    result = _run(lc)
    funding = result["debt_result"]["funding"]
    assert funding["dsra_funding_form"] == "letter_of_credit"
    assert funding["dsra_at_close_basis"] == "none_letter_of_credit"
    assert funding["initial_dsra_usd"] == 0.0
    assert funding["dsra_lc_fee_rate"] == 0.015
    dist = result["equity_distribution"]
    rows = dist["annual_distributions"]
    assert all(r["reserve_balance_usd"] == 0.0 for r in rows)
    assert dist["equity_summary"]["total_dsra_lc_fee_usd"] == pytest.approx(
        sum(0.015 * r["dsra_lc_amount_usd"] for r in rows)
    )
    assert dist["equity_summary"]["total_dsra_lc_fee_usd"] > 0.0
    cfg = copy.deepcopy(dict(load_scenario_config(LENDER)))
    lc(cfg)
    statements = build_three_statement_from_run(result, cfg)
    assert statements is not None and statements.tie_outs is not None
    assert statements.tie_outs.all_pass, statements.tie_outs


def test_default_cash_reserve_publishes_no_letter_of_credit_terms() -> None:
    result = _run()
    funding = result["debt_result"]["funding"]
    assert funding["dsra_lc_fee_rate"] == 0.0
    assert funding["dsra_lc_fee_rate_source"] == "not_applicable"
    summary = result["equity_distribution"]["equity_summary"]
    assert "total_dsra_lc_fee_usd" not in summary


# --- #2308 Domain review DOM-1..DOM-4 -------------------------------------------------


def _lc_statements(
    cfads: List[float], lockup_dscr: float
) -> tuple[ThreeStatementResult, List[Dict[str, Any]]]:
    """Synthetic LC run: service 100 a year, no interest or tax, P&L EBITDA = CFADS."""
    cfg = EquityDistributionConfig(
        scenario_name="synthetic",
        min_dscr_threshold=lockup_dscr,
        min_reserve_months=6.0,
        dsra_funding_form="letter_of_credit",
        dsra_lc_fee_rate=0.02,
    )
    schedule = build_equity_distribution_schedule(
        annual_rows=[
            {"year": i + 1, "cf_pre_debt": c, "debt_service_total": 100.0}
            for i, c in enumerate(cfads)
        ],
        debt_result={},
        distribution_config=cfg,
    )
    rows = [
        {
            "year": i + 1,
            "interest_usd": 0.0,
            "debt_service_total": 100.0,
            "revenue_lkr": c,
            "opex_lkr": 0.0,
            "ebitda_lkr": c,
            "total_depreciation_lkr": 0.0,
            "tax_lkr": 0.0,
        }
        for i, c in enumerate(cfads)
    ]
    n = 100.0 * len(cfads)
    statements = build_three_statement(
        rows,
        debt_drawn=n,
        gross_capitalised_cost=n,
        fx_rates=[1.0] * len(rows),
        equity_schedule=schedule,
    )
    return statements, schedule


def test_drawn_letter_of_credit_is_a_balance_sheet_liability() -> None:
    """DOM-1: year 2 ends with 20 drawn; it is owed to the LC bank, so the sheet balances."""
    statements, schedule = _lc_statements([130.0, 80.0, 150.0], lockup_dscr=0.0)
    assert [r["dsra_lc_drawn_balance_usd"] for r in schedule] == [0.0, 20.0, 0.0]
    assert statements.tie_outs is not None and statements.tie_outs.all_pass
    # Senior debt 100 left after two years, plus the 20 drawn on the LC.
    assert statements.balance_sheet[1].debt == pytest.approx(120.0)
    assert statements.balance_sheet[1].total_assets == pytest.approx(
        statements.balance_sheet[1].debt + statements.balance_sheet[1].total_equity
    )


def test_waterfall_verifier_carries_letter_of_credit_flows() -> None:
    """DOM-2: the #1896 verifier's SPV-cash roll includes the LC fee, draw and repayment."""
    statements, schedule = _lc_statements([130.0, 80.0, 150.0], lockup_dscr=0.0)
    verify_three_statement_waterfall_tieout(
        statements, {"annual_distributions": schedule}
    )


def test_letter_of_credit_is_refused_with_a_cash_sweep_balloon() -> None:
    """DOM-3: the sweep is sized on a cash basis that does not carry the LC yet."""
    cfg = EquityDistributionConfig(
        scenario_name="synthetic",
        min_dscr_threshold=0.0,
        min_reserve_months=6.0,
        dsra_funding_form="letter_of_credit",
        dsra_lc_fee_rate=0.02,
    )
    with pytest.raises(ValueError, match="cash_sweep"):
        build_equity_distribution_schedule(
            annual_rows=[
                {"year": 1, "cf_pre_debt": 130.0, "debt_service_total": 100.0}
            ],
            debt_result={"balloon_treatment": "cash_sweep"},
            distribution_config=cfg,
        )


def test_trapped_cash_reimburses_the_letter_of_credit_before_release() -> None:
    """DOM-4: lock-up at DSCR 1.2. Year 1 traps 15 - fee 1 = 14. Year 2 draws 20; the 14
    trapped reimburses it at once, leaving 6. Year 3 (still locked) repays 5 - 1 = 4,
    leaving 2. Year 4 cures: 150 - 100 - 1 - 2 = 47 to equity, and nothing trapped was
    ever released while the LC was drawn."""
    statements, schedule = _lc_statements([115.0, 80.0, 105.0, 150.0], lockup_dscr=1.2)
    assert [r["covenant_locked"] for r in schedule] == [True, True, True, False]
    assert [r["dsra_lc_draw_usd"] for r in schedule] == [0.0, 20.0, 0.0, 0.0]
    assert [r["dsra_lc_reimbursed_usd"] for r in schedule] == pytest.approx(
        [0.0, 14.0, 4.0, 2.0]
    )
    assert [r["dsra_lc_drawn_balance_usd"] for r in schedule] == pytest.approx(
        [0.0, 6.0, 2.0, 0.0]
    )
    assert [r["equity_distribution_usd"] for r in schedule] == pytest.approx(
        [0.0, -1.0, 0.0, 47.0]
    )
    assert statements.tie_outs is not None and statements.tie_outs.all_pass
    verify_three_statement_waterfall_tieout(
        statements, {"annual_distributions": schedule}
    )


# --- ASSUR-2308-04: held-financing Monte Carlo refuses an LC DSRA at base and trial ---


def _lc_dsra(fee: float) -> Dict[str, Any]:
    return {"funding_form": "letter_of_credit", "lc_fee_pct": fee}


def test_held_financing_refuses_a_letter_of_credit_base() -> None:
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.mc.held_equity_returns import freeze_held_model_financing

    base = copy.deepcopy(dict(load_scenario_config(LENDER)))
    base["Financing_Terms"]["dsra"] = _lc_dsra(0.015)
    evaluation = evaluate_with_overrides(
        raw_config=copy.deepcopy(base), return_full_result=True
    )
    with pytest.raises(ValueError, match="letter-of-credit DSRA"):
        freeze_held_model_financing(base_config=base, base_evaluation=evaluation)


@pytest.mark.parametrize("fee", [0.0, 0.015])
def test_held_trial_switching_to_a_letter_of_credit_is_refused(fee: float) -> None:
    """A trial that swaps the held cash DSRA for an LC, even at a 0% fee, is refused."""
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.mc.held_equity_returns import (
        BoundModelEvaluation,
        evaluate_held_equity_trial,
        freeze_held_model_financing,
    )

    base = copy.deepcopy(dict(load_scenario_config(LENDER)))
    held = freeze_held_model_financing(
        base_config=base,
        base_evaluation=evaluate_with_overrides(
            raw_config=copy.deepcopy(base), return_full_result=True
        ),
    )
    overrides = {"Financing_Terms": {"dsra": _lc_dsra(fee)}}
    trial_full = evaluate_with_overrides(
        raw_config=copy.deepcopy(base), overrides=overrides, return_full_result=True
    )
    assert isinstance(trial_full, dict)
    with pytest.raises(ValueError, match="trial declares dsra.funding_form"):
        evaluate_held_equity_trial(
            base_config=base,
            held_financing=held,
            trial=BoundModelEvaluation("lc_trial", overrides, trial_full, index=0),
        )
