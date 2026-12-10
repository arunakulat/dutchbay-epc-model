"""DSRA funding form and evidence basis as scenario inputs (#1399 Part B, slice 1).

The funding form is an explicit YAML input (``dsra.funding_form``) that agrees with the older
``dsra.fund_at_close`` flag, and the DSRA basis label comes from the scenario's evidence
register rather than a fixed constant. Labels only: no figure moves unless the form changes
which reserve is funded, exactly as ``fund_at_close`` already did.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from finance.debt.dsra_terms import (
    TERM_SHEET_EVIDENCED_BASIS,
    resolve_dsra_funding_form,
    resolve_dsra_terms_basis,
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
        ({"funding_form": "letter_of_credit"}, "does not model yet"),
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
        (
            _with_register({"debt_terms": {"tier": "assumption"}}),
            "assumption_no_term_sheet",
            "evidence_register.entries.debt_terms",
        ),
        (
            _with_register({"debt_terms": {"tier": "benchmark"}}),
            "benchmark_no_term_sheet",
            "evidence_register.entries.debt_terms",
        ),
        (
            _with_register(
                {
                    "debt_terms": {"tier": "assumption"},
                    "dsra": {"tier": "contracted", "evidence_ref": "TS-2027-01"},
                }
            ),
            TERM_SHEET_EVIDENCED_BASIS,
            "evidence_register.entries.dsra",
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


@pytest.mark.parametrize("ref", [None, "", "   "])
def test_contracted_tier_without_evidence_ref_is_refused(ref: Any) -> None:
    entry: Dict[str, Any] = {"tier": "contracted"}
    if ref is not None:
        entry["evidence_ref"] = ref
    with pytest.raises(ValueError, match="cites no evidence_ref"):
        resolve_dsra_terms_basis(_with_register({"debt_terms": entry}))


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


def test_contracted_dsra_entry_relabels_both_figures_and_moves_no_number() -> None:
    def evidenced(cfg: Dict[str, Any]) -> None:
        cfg["evidence_register"]["entries"]["dsra"] = {
            "source": "Synthetic test term sheet",
            "as_of": "2027",
            "tier": "contracted",
            "evidence_ref": "TEST-ONLY",
        }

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
